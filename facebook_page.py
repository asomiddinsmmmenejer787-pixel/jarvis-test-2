"""
facebook_page.py
----------------
Facebook sahifa: komentlarga javob (FacebookComments) va Messenger yozishmalari (MessengerChat).

Instagram tizimining miyasi qayta ishlatiladi (yangi AI mantiq yozilmaydi):
  auto_reply: SYSTEM_PROMPT, assess (so'kinish/raqobatchi/shubha -> egasiga), safe_reply (narx, havola,
              @ yo'q), too_similar, State; humanizer_uz; brain (egasining ko'rsatmalari); catalog (ombor,
              post ma'lumoti, raqam tekshiruvi); dm_chat.DirectChat (Messenger javob tayyorlash va tasdiq);
              audit/selfheal (jurnal va o'z-o'zini tekshirish).

Qoidalar:
  - Komentda narx YO'Q: narx so'ralsa "Messenger'ga yozing" deb yo'naltiriladi.
  - Raqobatchi, so'kinish/haqorat, salbiy, ishonchi past komment va ruxsat kutayotgan Messenger xabari
    egasiga qoladi; ularni yuborish faqat approve() orqali (HUD'da Founder "ha"si talab qilinadi).
  - Messenger: faqat mijoz oxirgi 24 soat ichida yozgan bo'lsa javob beriladi (RESPONSE).
  - Rejim: on | test | off. test: hech narsa yuborilmaydi, faqat "shunday javob berardim" ko'rsatiladi.
Bu modul Telegram'ni bilmaydi: run_once() voqealar qaytaradi.
"""

import json
import logging
import os
import random
import re
import threading
import time
from collections import deque
from datetime import datetime

import accounts
import audit
import auto_reply as ar
import brain
import catalog
import dm_chat
import facebook_api as fb
import humanizer_uz
from facebook_api import FacebookError

log = logging.getLogger("facebook_page")

COMMENT_MODES = ("on", "off", "test")
CHAT_MODES = ("auto", "approve", "off", "test")
WINDOW_SECONDS = 24 * 3600           # Messenger standart oynasi
SAFE_WINDOW = 23 * 3600              # zaxira bilan
PAGE_ME = "fb-page"                  # DialogMemory uchun (bo'sh username tasodifan "bizniki" bo'lmasin)

# webhook voqeasi kelganda fon sikli darrov ishlashi uchun
wake = threading.Event()

FB_BLOCK = """
FACEBOOK SAHIFASI (Instagram emas)
- Bu Facebook sahifa komenti. "Direkt" so'zi Facebook'da yo'q: mijozga "Messenger'ga yozing" de.
  "Direktga yozdik/yubordik" DEMA: biz komentdan keyin hech kimga xabar yubormaymiz. dm bo'sh satr.
- Narx, chegirma, raqam komentda hech qachon yozilmaydi, FAKTLARda bo'lsa ham. Narx so'ralsa:
  "narxini Messenger'da aytamiz, sahifaga yozing" mazmunida iliq, qisqa javob.
- "tag" (do'st belgilash) kategoriyasini ishlatma: bunday komentni positive deb ol. @ belgisi yo'q.
""".strip()

# Facebook uchun xavfsiz javoblar ("direkt" so'zisiz, yolg'on va'dasiz)
FB_SAFE = {
    "price": ["Narxini Messenger'da aytamiz, sahifaga yozing 😊", "Narxi haqida Messenger'ga yozing, javob beramiz 😊",
              "Batafsil va narxi uchun Messenger'ga yozing 😊", "Sahifaga Messenger'da yozing, narxini aytib beramiz 😊"],
    "question": ["Messenger'ga yozing, aniqlab aytamiz 😊", "Batafsil javob uchun Messenger'ga yozing 😊",
                 "Savolingizga Messenger'da javob beramiz, yozing 😊"],
    "complaint": ["Bunday bo'lgani uchun afsusdamiz. Messenger'ga yozing, hal qilishga harakat qilamiz.",
                  "Eshitganimizga afsus. Messenger'ga batafsil yozing, ko'rib chiqamiz."],
    "positive": ["Rahmat, bizga ham yoqdi 😊", "Iliq so'zlaringiz uchun rahmat 😊", "Kayfiyatimizni ko'tardingiz, rahmat 😊",
                 "Rahmat 🤍", "Xursand bo'ldik, rahmat 🙌"],
}
FB_SAFE["tag"] = FB_SAFE["positive"]
DIRECT_WORD_RE = re.compile(r"direkt|директ|direct|\blichka|\bDM\b", re.I)
SEND_REASON_PRICE = "Komentda narx yozilmaydi: matn Messenger'ga yo'naltirildi"


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def facebook_comment_prompt():
    base = ar.SYSTEM_PROMPT.replace("Instagram sahifasi", "Facebook sahifasi")
    return base + "\n\n" + FB_BLOCK + "\n\n" + humanizer_uz.TELLS_BLOCK


def fb_adjust(verdict, comment_text, recent=()):
    """assess() natijasini Facebook qoidalariga moslaydi: 'direkt' so'zi yoki Instagram direkt zaxira javobi
    bo'lsa Messenger javobiga almashtiriladi; narx/komment tekshiruvi yana bir bor."""
    reply = verdict.get("reply") or ""
    cat = verdict.get("category")
    if reply and (DIRECT_WORD_RE.search(reply) or ar.DM_CLAIM_RE.search(reply)):
        pool = FB_SAFE.get(cat if cat in FB_SAFE else "question")
        alts = [x for x in pool if not ar.too_similar(x, recent)] or pool
        verdict = {**verdict, "reply": random.choice(alts)}
    if verdict.get("reply") and ar.PRICE_RE.search(verdict["reply"]):
        verdict = {**verdict, "reply": random.choice(FB_SAFE["price"])}
    return verdict


# ---------- Facebook komentlari ----------

class FacebookComments:
    def __init__(self, ai, state_path=None, default_mode=None):
        self.ai = ai
        self.state = ar.State(state_path or fb.path("comments_state.json"))
        self.lock = threading.RLock()
        self._run_lock = threading.Lock()
        self.last_run = None
        self._recent = deque(maxlen=20)
        self._counts = {}
        self._paused_until = 0
        if self.state.mode not in COMMENT_MODES:
            env = (default_mode or os.environ.get("FACEBOOK_COMMENT_MODE", "test")).strip().lower()
            self.state.mode = env if env in COMMENT_MODES else "test"
            self.state.save()

    # ----- rejim -----

    @property
    def mode(self):
        return self.state.mode

    def set_mode(self, mode):
        if mode not in COMMENT_MODES:
            raise ValueError(mode)
        with self.lock:
            if mode == "on" and self.state.mode == "test":
                self.state.test_seen.clear()      # testda ko'rilganlarga endi haqiqiy javob yoziladi
                self._counts.clear()
            self.state.mode = mode
            self.state.save()

    def day_limit(self):
        return self.state.day_limit or _env_int("FB_MAX_PER_DAY", 200)

    def set_day_limit(self, n):
        with self.lock:
            self.state.day_limit = max(10, min(1000, int(n)))
            self.state.save()
        return self.state.day_limit

    def status(self):
        with self.lock:
            return {"channel": "facebook", "mode": self.state.mode, "sent_today": self.state.today_count(),
                    "limit_day": self.day_limit(), "pending": len(self.state.pending),
                    "last_run": self.last_run, "today_cats": dict(self.state.daily.get("cats", {})),
                    "configured": fb.is_configured(),
                    "paused": time.time() < self._paused_until}

    # ----- AI -----

    def _ask(self, text, post, author=""):
        facts = catalog.post_facts(post)
        message = catalog.facts_block(facts)
        lessons = brain.lessons_block()
        if lessons:
            message += "\n\n" + lessons
        if facts["task"]:
            message += f"\n\nEGASINING VAZIFASI:\n{facts['task']}"
        same = list(self._recent)[-8:]
        if same:
            message += ("\n\nOXIRGI JAVOBLARIMIZ (takrorlama, boshqacha yoz):\n" + "\n".join(f"- {r}" for r in same))
        message += ("\n\nMUHIM: javob FAQAT shu postning FAKTLARI va mavzusiga tayanadi. "
                    "Boshqa post mavzusini bu yerga olib kelma.")
        message += f"\n\n<komment>{text[:500]}</komment>"
        return ar._customer_json(self.ai, facebook_comment_prompt(), message, 0.9)

    # ----- tekshiruv -----

    def run_once(self, **kw):
        with self._run_lock:
            return self._run_once(**kw)

    def _run_once(self, force=False, per_run=None, max_age=None):
        if self.mode == "off" or not fb.is_configured() or time.time() < self._paused_until:
            return []
        per_run = per_run or _env_int("FB_MAX_PER_RUN", 12)
        max_age = max_age or _env_int("FB_MAX_AGE_HOURS", 24)
        n_posts = _env_int("FB_RECENT_POSTS", 10)
        delay_min = _env_int("REPLY_DELAY_MIN", 4)
        delay_max = max(delay_min, _env_int("REPLY_DELAY_MAX", 10))
        stats = {"time": datetime.now(ar.TASHKENT).strftime("%H:%M"), "posts": 0, "comments": 0, "new": 0,
                 "known": 0, "old": 0, "mine": 0, "already": 0, "sent": 0, "approval": 0, "test": 0,
                 "skipped": 0, "ai_errors": 0, "send_errors": 0}
        self.last_run = stats
        events, processed = [], 0
        try:
            me = fb.page_id()
            posts = fb.get_recent_posts(n_posts)
            for post in posts:
                if not post.get("comments_count") or catalog.is_reply_off(post["id"]):
                    continue
                stats["posts"] += 1
                pid, count = post["id"], post["comments_count"]
                if self._counts.get(pid) == count and not force:
                    continue
                comments = fb.get_comments(pid, 100)
                stats["comments"] += len(comments)
                # bizning (yoki egasining qo'lda yozgan) javoblari bor komentlar: qayta javob yozilmaydi
                answered = {((c.get("parent") or {}).get("id")) for c in comments
                            if str((c.get("from") or {}).get("id")) == me and c.get("parent")}
                clean = True
                for c in comments:
                    r = self._one(post, c, me, answered, stats, force, max_age, events)
                    if r == "stop":
                        return events
                    if r == "dirty":
                        clean = False
                    if r == "done":
                        processed += 1
                        if processed >= per_run:
                            return events
                        if self.mode == "on":
                            time.sleep(random.randint(delay_min, delay_max))
                if clean:
                    self._counts[pid] = count
        except FacebookError as e:
            if e.fatal:
                raise
            if e.rate_limited:
                self._paused_until = time.time() + 15 * 60
                audit.record("selfheal", chan="facebook", action="slowdown", minutes=15)
            log.warning("Facebook komentlarini o'qib bo'lmadi: %s", e)
        if stats["comments"]:
            audit.record("run", chan="facebook", **stats)
        return events

    def _one(self, post, c, me, answered, stats, force, max_age, events):
        cid = c.get("id")
        text = (c.get("message") or "").strip()
        author_id = str((c.get("from") or {}).get("id") or "")
        author = (c.get("from") or {}).get("name") or ""
        with self.lock:
            if force and self.state.done.get(cid) in ("skipped", "gave_up"):
                self.state.done.pop(cid, None)
                self.state.attempts.pop(cid, None)
            known = cid in self.state.done or cid in self.state.pending or cid in self.state.test_seen
        if not cid or known:
            stats["known"] += 1
            return "skip"
        if author_id == me:
            stats["mine"] += 1
            return "skip"
        if not ar.is_fresh(c.get("created_time", ""), max_age):
            stats["old"] += 1
            return "skip"
        parent = c.get("parent") or {}
        if parent and str((parent.get("from") or {}).get("id")) != me:
            # odamlar o'zaro suhbati (boshqa odamning komenti ostidagi javob): aralashmaymiz
            self._mark(cid, "thread")
            return "skip"
        if cid in answered:
            stats["already"] += 1
            self._mark(cid, "already")
            return "skip"
        if not text:
            self._mark(cid, "skipped")        # faqat rasm/stiker
            return "skip"
        if c.get("can_comment") is False:
            self._mark(cid, "skipped")
            return "skip"
        stats["new"] += 1
        with self.lock:
            if self.state.attempts.get(cid, 0) >= ar.MAX_ATTEMPTS:
                self._mark(cid, "gave_up")
                return "skip"

        def A(action, **kw):
            audit.record("comment", chan="facebook", action=action, cid=cid, post=post["id"],
                         link=post.get("permalink") or "", user=author, text=text,
                         cap=" ".join((post.get("caption") or "").split())[:160], **kw)

        try:
            result = self._ask(text, post, author)
        except Exception as e:  # noqa: BLE001 - GeminiError va boshqalar
            if getattr(e, "fatal", False):
                raise
            A("ai_error", error=str(e)[:300])
            if getattr(e, "waiting", False):
                return "dirty"                # AI qaytishini kutamiz, urinish hisoblanmaydi
            stats["ai_errors"] += 1
            with self.lock:
                self.state.attempts[cid] = self.state.attempts.get(cid, 0) + 1
                self.state.save()
            return "dirty"

        verdict = fb_adjust(ar.assess(result, text), text, self._recent)
        if verdict["action"] == "auto" and ar.too_similar(verdict["reply"], self._recent):
            pool = FB_SAFE.get(verdict["category"]) or FB_SAFE["positive"]
            alts = [x for x in pool if not ar.too_similar(x, self._recent)]
            if alts:
                verdict["reply"] = random.choice(alts)
        info = {"cid": cid, "post": post["id"], "username": author, "text": text[:500],
                "permalink": post.get("permalink") or "", "category": verdict["category"],
                "reply": verdict["reply"], "reason": verdict["reason"], "channel": "facebook"}
        ai_raw = result if isinstance(result, dict) else str(result)[:300]

        if verdict["action"] == "skip":
            A("skip", category=verdict["category"], reason=verdict["reason"], ai=ai_raw)
            stats["skipped"] += 1
            self._mark(cid, "skipped")
            return "skip"
        if verdict["action"] == "approve":
            A("approval", category=verdict["category"], reason=verdict["reason"], reply=verdict["reply"], ai=ai_raw)
            with self.lock:
                self.state.pending[cid] = {**info, "created": int(time.time()), "msg_id": None}
                self.state.save()
            stats["approval"] += 1
            events.append({"type": "approval", **info})
            return "done"
        if self.mode == "test":
            with self.lock:
                self.state.test_seen[cid] = int(time.time())
                self.state.save()
            stats["test"] += 1
            A("test", category=verdict["category"], reply=verdict["reply"])
            events.append({"type": "test", **info})
            return "done"

        with self.lock:
            if self.state.today_count() >= self.day_limit():
                log.warning("Facebook kunlik limiti to'ldi")
                return "stop"
            self.state.attempts[cid] = self.state.attempts.get(cid, 0) + 1
            self.state.save()
        try:
            fb.reply_to_comment(cid, verdict["reply"])
        except FacebookError as e:
            if e.fatal or e.rate_limited:
                raise
            stats["send_errors"] += 1
            A("send_error", category=verdict["category"], reply=verdict["reply"], error=str(e)[:300])
            return "dirty"
        with self.lock:
            self.state.mark(cid, "sent")
            self.state.add_sent(verdict["category"], author, post["id"])
            self.state.save()
        stats["sent"] += 1
        A("sent", category=verdict["category"], reply=verdict["reply"])
        events.append({"type": "sent", **info})
        self._recent.append(verdict["reply"])
        return "done"

    def _mark(self, cid, status):
        with self.lock:
            self.state.mark(cid, status)
            self.state.save()

    # ----- egasining qarorlari -----

    def get_pending(self):
        with self.lock:
            return [{"cid": cid, **item} for cid, item in self.state.pending.items()]

    def get_dm_pending(self):
        return []

    def set_message_id(self, cid, msg_id):
        with self.lock:
            if cid in self.state.pending:
                self.state.pending[cid]["msg_id"] = msg_id
                self.state.save()

    def approve(self, cid, text=None):
        with self.lock:
            item = self.state.pending.get(cid)
        if item is None:
            return "Bu komment allaqachon ko'rib chiqilgan."
        reply = (text or "").strip()[:ar.MAX_MANUAL_REPLY_LEN] if text else item.get("reply", "")
        if not reply:
            return "Jarvisda tayyor javob yo'q. O'zingiz yozing."
        if ar.PRICE_RE.search(reply) or "%" in reply:
            return "Komentda narx yozilmaydi: narxni Messenger'da ayting, matnni narxsiz yozing."
        fb.reply_to_comment(cid, reply)
        if text and reply != item.get("reply"):
            audit.record("owner_edit", chan="facebook", where="comment", customer=item.get("text", ""),
                         draft=item.get("reply", ""), owner=reply, category=item.get("category", ""))
        self._mark(cid, "sent_manual")
        return f"✅ Javob yuborildi: {reply}"

    def hide(self, cid):
        with self.lock:
            if cid not in self.state.pending:
                return "Bu komment allaqachon ko'rib chiqilgan."
        fb.hide_comment(cid, True)
        self._mark(cid, "hidden")
        return "🙈 Komment yashirildi."

    def reject(self, cid):
        with self.lock:
            if cid not in self.state.pending:
                return "Bu komment allaqachon ko'rib chiqilgan."
        self._mark(cid, "rejected")
        return "❌ Javobsiz qoldirildi."


# ---------- Messenger ----------

class MessengerChat(dm_chat.DirectChat):
    """Messenger yozishmalari. Javob tayyorlash, tasdiq va rad etish DirectChat'dan olinadi
    (miya, humanizer, ombor bir xil); Facebook'ga xos: 24 soatlik oyna, test rejimi."""

    prompt_text = dm_chat.PROMPT.replace("Instagram direktda", "Facebook Messenger'da")

    def __init__(self, ai, state_path=None):
        # DirectChat.__init__ chaqirilmaydi: u "test" rejimini tanimaydi va env'dan "auto" qo'yib yuborardi
        self.ai = ai
        self.path = state_path or fb.path("messenger_state.json")
        self.lock = threading.RLock()
        self.last_run = None
        self.s = {"mode": None, "since": 0, "seen": {}, "test_seen": {}, "pending": {}, "counts": {},
                  "human_since": 0, "price_only": True}
        self.memory = dm_chat.DialogMemory(os.path.join(os.path.dirname(self.path), "dm_memory.json"),
                                           is_jarvis=fb.is_jarvis_message)
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                self.s.update({k: raw[k] for k in self.s if k in raw})
        except (OSError, ValueError):
            pass
        if self.s["mode"] not in CHAT_MODES:
            env = os.environ.get("FACEBOOK_CHAT_MODE", "test").strip().lower()
            env = "auto" if env == "on" else env
            self.s["mode"] = env if env in CHAT_MODES else "test"
        now = time.time()
        # faqat tizim yoqilgandan keyin kelgan xabarlarga javob beriladi
        self.s["since"] = self.s["since"] or now
        self.s["human_since"] = self.s["human_since"] or now
        self._save()

    def set_mode(self, mode):
        mode = "auto" if mode == "on" else mode
        if mode not in CHAT_MODES:
            raise ValueError(mode)
        with self.lock:
            old = self.s["mode"]
            if old == "off" and mode != "off":
                self.s["since"] = time.time()    # o'chiq paytda kelgan xabarlarga javob berilmaydi
            if old == "test" and mode in ("auto", "approve"):
                self.s["test_seen"] = {}          # testda ko'rilganlarga endi haqiqiy ish
            self.s["mode"] = mode
            self._save()

    def _save(self):
        with self.lock:
            self.s["test_seen"] = dict(list(self.s.get("test_seen", {}).items())[-1000:])
        super()._save()

    def _send(self, psid, text):
        try:
            fb.send_message(psid, text)
            log.info("[MESSENGER] javob yuborildi")
            return True, None
        except FacebookError as e:
            if e.fatal or e.rate_limited:
                raise
            if e.window_closed:
                return False, "Messenger 24 soatlik oynasi yopilgan: mijoz yana yozmaguncha javob berib bo'lmaydi."
            if e.permission:
                return False, "Messenger'ga yozishga ruxsat yo'q (pages_messaging) yoki sahifa tokeni mos emas."
            log.warning("Messenger javobi yuborilmadi: %s", e)
            return False, str(e)

    def approve(self, key, text=None):
        with self.lock:
            item = self.s["pending"].get(key)
        if item is not None and time.time() - (item.get("created") or time.time()) > WINDOW_SECONDS:
            with self.lock:
                self.s["pending"].pop(key, None)
                self.s["seen"][key] = int(time.time())
                self._save()
            return "❌ 24 soatlik Messenger oynasi yopilgan: javob yuborib bo'lmaydi."
        msg = super().approve(key, text)
        return msg.replace("direktga", "Messenger'ga").replace("Instagram'da", "Facebook'da")

    def reject(self, key):
        return super().reject(key).replace("Instagram'da", "Facebook'da")

    def status(self):
        st = super().status()
        st.update(channel="facebook", configured=fb.is_configured())
        return st

    @staticmethod
    def _norm_msg(m, page):
        frm = dict(m.get("from") or {})
        frm["username"] = frm.get("name") or ""
        return {**m, "from": frm}

    def run_once(self):
        """Voqealar: chat_approval, chat_sent, chat_error, chat_test."""
        with self.lock:
            now_ = time.time()
            for k, v in list(self.s["pending"].items()):
                if now_ - (v.get("created") or now_) > WINDOW_SECONDS:
                    self.s["pending"].pop(k, None)
        if self.mode == "off" or not fb.is_configured():
            return []
        me = fb.page_id()
        now = time.time()
        events, handled = [], 0
        replied = set()
        stats = {"time": datetime.now(catalog.TASHKENT).strftime("%H:%M"), "convs": 0, "new": 0, "sent": 0,
                 "approval": 0, "test": 0}
        self.last_run = stats
        try:
            convs = fb.get_conversations(_env_int("FB_CONVERSATIONS", 25))
        except FacebookError as e:
            if e.fatal:
                raise
            log.warning("Messenger yozishmalarini o'qib bo'lmadi: %s", e)
            return []
        for conv in convs:
            stats["convs"] += 1
            msgs = sorted((self._norm_msg(m, me) for m in (conv.get("messages") or {}).get("data", [])),
                          key=lambda m: dm_chat._ts(m.get("created_time")))
            if not msgs:
                continue
            self.memory.remember(msgs[-30:], me, PAGE_ME)
            last = msgs[-1]
            sender = last.get("from") or {}
            mid, created = str(last.get("id") or ""), dm_chat._ts(last.get("created_time"))
            if not mid or str(sender.get("id")) == me:
                continue
            key = dm_chat._key(mid)
            with self.lock:
                if key in self.s["seen"] or key in self.s["pending"] or key in self.s["test_seen"]:
                    continue
            psid = str(sender.get("id") or "")
            if psid in replied:
                continue
            lines, focus, human_at = [], None, 0
            asked_text, jarvis_asked = [], False
            for m in msgs[-12:]:
                line, post = dm_chat.describe(m)
                if post is not None:
                    focus = post
                ours = str((m.get("from") or {}).get("id")) == me
                if ours:
                    asked_text = []
                    body = (m.get("message") or "").lower()
                    jarvis_asked = fb.is_jarvis_message(m) and ("?" in body or "qaysi mahsulot" in body)
                else:
                    asked_text.append(m.get("message") or "")
                    if post is not None and not (m.get("message") or "").strip():
                        asked_text.append("narxi")
                if ours:
                    t = dm_chat._ts(m.get("created_time"))
                    if t >= self.s["human_since"] and not fb.is_jarvis_message(m):
                        human_at = max(human_at, t)
                        line = line or "[egasi fayl yubordi]"
                if line:
                    lines.append(("Biz: " if ours else "Mijoz: ") + line)
            text = dm_chat.describe(last)[0].strip()
            if human_at and now - human_at < dm_chat.HUMAN_PAUSE:
                self._seen(key)
                stats["human"] = stats.get("human", 0) + 1
                continue
            # 24 soatlik oyna: mijozning oxirgi xabaridan 23 soat o'tgan bo'lsa javob yozilmaydi
            if created < self.s["since"] or now - created > SAFE_WINDOW or not text:
                self._seen(key)
                continue
            price_only = bool(self.s.get("price_only"))
            history = "\n".join(lines)
            if price_only and not (dm_chat.is_price_question(" ".join(asked_text))
                                   or (jarvis_asked and dm_chat.is_price_question(history))):
                self._seen(key)
                stats["skip"] = stats.get("skip", 0) + 1
                audit.record("dm", chan="facebook", type="chat_skip", username=sender.get("name") or "",
                             message=text[:300], reason="narx so'ralmagan: javob yozilmadi")
                continue
            if handled >= dm_chat.MAX_PER_RUN:
                break
            stats["new"] += 1
            ours_before = [ln[5:] for ln in lines[:-1] if ln.startswith("Biz: ")]
            try:
                res = self._compose(history, focus, greeted=bool(ours_before), price_only=price_only)
                if ar.PROFANITY_RE.search(last.get("message") or ""):
                    res.update(safe=False, kind="human", reason="Mijoz qo'pol so'z yozdi: o'zingiz javob bering")
                elif (any(dm_chat._similar(res["text"], o) >= dm_chat.SIMILAR for o in ours_before[-3:])
                      or dm_chat.repeats_stock_out(res["text"], ours_before)):
                    res.update(safe=False, kind="human",
                               reason="Jarvis oldingi javobini takrorlamoqchi edi: o'zingiz javob bering")
                elif dm_chat.is_bargain(last.get("message")) and dm_chat.bargain_agreed(res["text"]):
                    res.update(safe=False, kind="human",
                               reason="Mijoz narxda kelishmoqchi: chegirma qilasizmi, o'zingiz javob bering")
            except FacebookError:
                raise
            except Exception as e:  # noqa: BLE001
                if getattr(e, "fatal", False):
                    raise
                log.warning("Messenger javobini tayyorlab bo'lmadi: %s", e)
                continue
            info = {"key": key, "igsid": psid, "psid": psid, "channel": "facebook",
                    "username": sender.get("name") or "", "message": text[:400], "history": history[-900:],
                    "text": res["text"], "topic": res["topic"], "kind": res["kind"], "reason": res["reason"],
                    "created": int(created)}
            handled += 1
            replied.add(psid)
            if self.mode == "test":
                with self.lock:
                    self.s["test_seen"][key] = int(now)
                    self._save()
                stats["test"] += 1
                audit.record("dm", chan="facebook", type="chat_test", username=info["username"],
                             message=text[:300], text=res["text"])
                events.append({"type": "chat_test", **info})
                continue
            with self.lock:
                auto = self.mode == "auto" and res["safe"] and self._auto_allowed(psid)
            if auto:
                ok, err = self._send(psid, res["text"])
                with self.lock:
                    self.s["seen"][key] = int(now)
                    if ok:
                        self.s["counts"][psid]["count"] += 1
                    self._save()
                stats["sent"] += ok
                events.append({"type": "chat_sent" if ok else "chat_error", **info, "error": err})
                continue
            with self.lock:
                for k in [k for k, v in self.s["pending"].items() if v.get("igsid") == psid]:
                    self.s["seen"][k] = int(now)
                    del self.s["pending"][k]
                self.s["pending"][key] = {**info, "msg_id": None}
                self._save()
            stats["approval"] += 1
            events.append({"type": "chat_approval", **info})
        return events

    def _seen(self, key):
        with self.lock:
            self.s["seen"][key] = int(time.time())
            self._save()
