"""
youtube_comments.py
-------------------
YouTube kanali komentlariga avtomatik javob (T-0021).

Instagram tizimi (auto_reply.py) qayta yozilmaydi, uning tayyor qismlari ishlatiladi:
  - miya:        brain.lessons_block()  (egasining darslari)
  - humanizer:   auto_reply.safe_reply -> humanizer_uz.humanize
  - OMBOR:       catalog.post_facts()   (video id = "post" id; egasi kiritgan ma'lumot/narx/zaxira)
  - baholash:    auto_reply.assess()    (raqobatchi/so'kinish/salbiy -> ruxsat kutish navbati)
  - holat:       auto_reply.State       (rejim, navbat, kunlik hisob, takrorlanmaslik)
  - o'z-o'zini tuzatish: audit.record("comment", ...) -> selfheal soatlik tekshiruvi shu yozuvlarni ham o'qiydi

Yangi faqat YouTube'ga xos narsalar: kommentlarni o'qish/yuborish (youtube_api), kvota hisobi va chegarada
to'xtash, "komentda narx yo'q" qattiq tekshiruvi, direktsiz javoblar, navbatni faqat Founder "ha"si
(founder_ok) bilan yuborish.

Rejimlar (Instagram'dagidek): test - hech narsa yozmaydi; on - oddiy komentlarga javob yozadi; off - ishlamaydi.
Standart rejim OFF: deploydan keyin Founder o'zi yoqmaguncha hech narsa o'qilmaydi ham, yozilmaydi ham.
"""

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
import humanizer_uz
import youtube_api as yt

log = logging.getLogger("youtube_comments")

MODES = ar.MODES                       # ("on", "off", "test")
POLL_MIN, POLL_MAX = 180, 300          # tekshirish oralig'i: 3-5 daqiqa (soniya)
REPLY_COST = yt.COST["comments.insert"]   # 50 birlik
LIST_COST = yt.COST["commentThreads.list"]  # 1 birlik


def _env_int(name, default):
    return ar._env_int(name, default)


# ---------- YouTube'ga xos matn qoidalari ----------

SYSTEM_PROMPT = (
    ar.SYSTEM_PROMPT.replace("Instagram sahifasi", "YouTube kanali")
    + """

YOUTUBE QOIDALARI (shu platforma uchun, yuqoridagilardan ustun)
- Bu YouTube: direkt (shaxsiy xabar) YO'Q. "Direktga yozdik", "direktga yozing", "direktingizga yuboramiz" DEMA.
  dm maydoni doim bo'sh satr, dm_answered false.
- Narx, chegirma, so'm, foiz yoki biror raqamli narx haqida komentda HECH QACHON yozma, FAKTLARda bo'lsa ham.
  Narx yoki "qancha" so'ralsa: narxni bu yerda yozmasligimizni iliq ayt va do'konimizga qo'ng'iroq qilishni
  yoki Instagram sahifamizga yozishni taklif qil (telefon raqamini yozma).
- Zaxira, muddat, kafolat FAKTLARda bo'lmasa to'qima: "do'konimizga qo'ng'iroq qilib aniqlang" de.
- Javob 1-2 jumla, 200 belgidan oshmasin. Havola, hashtag, @ belgisi yo'q."""
).strip()

# Instagram'dagi "direktga yozdik" zaxira javoblari YouTube'da yolg'on bo'ladi: YouTube uchun alohida
YT_FALLBACK = {
    "price": ["Narxni bu yerda yozmaymiz 😊 Do'konimizga qo'ng'iroq qiling, shaxsan aytib beramiz",
              "Narx haqida do'konimizga qo'ng'iroq qilib so'rang, hammasini aytib beramiz 😊",
              "Narxini qo'ng'iroq orqali aytamiz, do'konimizga bir qo'ng'iroq qiling 😊",
              "Narx uchun Instagram sahifamizga yozing yoki qo'ng'iroq qiling, aytib beramiz"],
    "question": ["Aniqlab aytishimiz uchun do'konimizga qo'ng'iroq qiling 😊",
                 "Batafsil bilish uchun do'konimizga qo'ng'iroq qiling yoki Instagram sahifamizga yozing 😊"],
    "positive": ar.SAFE_FALLBACK["positive"],
    "complaint": ["Bunday bo'lgani uchun afsusdamiz. Do'konimizga qo'ng'iroq qiling, hal qilamiz",
                  "Noqulaylik uchun uzr. Qo'ng'iroq qilsangiz, shaxsan yordam beramiz"],
}
YT_FALLBACK["tag"] = YT_FALLBACK["positive"]

DIRECT_RE = re.compile(r"direkt|директ|shaxsiy\s+xabar|lichk|\bdm\b", re.I)
# Komentda narx yo'q: Instagram'dagi PRICE_RE (raqam + valyuta) ustiga har qanday 3+ xonali raqam, valyuta so'zi
NUMBER_RE = re.compile(r"\d{3,}|\d{1,3}(?:[ .,]\d{3})+")
CURRENCY_RE = re.compile(r"so['’`ʻ]?m\b|сум|сўм|\bsum\b|usd|\$|€|dollar|доллар|\bmln\b|million|ming\s*so", re.I)
PRICE_WORD_NUM_RE = re.compile(r"(narx|цен|нарх)\w*\s*[:\-]?\s*\d", re.I)


def has_price(text):
    """Matnda narx/raqamli summa bormi (yuborishdan oldingi oxirgi qattiq tekshiruv)."""
    t = text or ""
    return bool(ar.PRICE_RE.search(t) or ar.has_public_price(t) or NUMBER_RE.search(t) or CURRENCY_RE.search(t)
                or PRICE_WORD_NUM_RE.search(t) or "%" in t)


def fix_reply(verdict, recent=()):
    """YouTube uchun javobni tuzatadi: direkt da'vosi yoki narx bo'lsa, xavfsiz javobga almashtiradi.
    Qaytaradi (yangi verdict, o'zgartirildimi)."""
    reply = verdict.get("reply") or ""
    if not reply or verdict.get("action") != "auto":
        return verdict, False
    if DIRECT_RE.search(reply) or has_price(reply):
        pool = YT_FALLBACK.get(verdict.get("category")) or YT_FALLBACK["positive"]
        alts = [x for x in pool if not ar.too_similar(x, recent)] or pool
        return {**verdict, "reply": random.choice(alts)}, True
    return verdict, False


def pacific_day():
    return yt._pacific_day()


# ---------- asosiy klass ----------

class YouTubeCommentResponder:
    """ai: generate_json(system, message) bor provider. state_path: holat fayli."""

    def __init__(self, ai, state_path=None, default_mode=None):
        self.ai = ai
        self.state = ar.State(state_path or accounts.path("youtube_comments_state.json"))
        self.lock = threading.RLock()
        self._run_lock = threading.Lock()
        self.last_run = None
        self._last_poll = 0.0
        self._channel = ""
        self._inflight = set()                 # approve() paytida komment bo'yicha qulf
        self._videos = {}                      # video id -> post-shaklidagi dict (kesh)
        self._recent = deque(maxlen=20)
        if self.state.mode is None:
            env_mode = (default_mode or os.environ.get("YT_COMMENT_MODE", "off")).strip().lower()
            self.state.mode = env_mode if env_mode in MODES else "off"
            self.state.save()

    # ----- rejim va sozlamalar -----

    @property
    def mode(self):
        return self.state.mode

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError(mode)
        with self.lock:
            if mode == "on" and self.state.mode == "test":
                self.state.test_seen.clear()      # testda ko'rilgan yangi komentlarga endi haqiqiy javob
            self.state.mode = mode
            self.state.save()

    def day_limit(self):
        return self.state.day_limit or _env_int("YT_MAX_PER_DAY", 150)

    def set_day_limit(self, n):
        with self.lock:
            self.state.day_limit = max(10, min(1000, int(n)))
            self.state.save()
        return self.state.day_limit

    @staticmethod
    def quota_reserve():
        """Javob yozish bu chegaradan pastga tushmaydi: SEO (videos.update) va tekshiruvlar uchun zaxira."""
        return max(0, _env_int("YT_QUOTA_RESERVE", 1000))

    def quota_blocked(self):
        return self.state.flags.get("quota_stop") == pacific_day()

    def status(self):
        with self.lock:
            return {
                "mode": self.state.mode,
                "sent_today": self.state.today_count(),
                "limit_day": self.day_limit(),
                "pending": len(self.state.pending),
                "last_run": self.last_run,
                "today_cats": dict(self.state.daily.get("cats", {})),
                "quota_used": yt.quota_used(),
                "quota_limit": yt.DAILY_QUOTA,
                "quota_reserve": self.quota_reserve(),
                "quota_stopped": self.quota_blocked(),
                "reply_cost": REPLY_COST,
                "replies_left_by_quota": max(0, (yt.DAILY_QUOTA - self.quota_reserve() - yt.quota_used()) // REPLY_COST),
            }

    # ----- video ma'lumoti (OMBOR bilan bir xil "post" shakli) -----

    def _post(self, video_id):
        if video_id in self._videos:
            return self._videos[video_id]
        post = {"id": video_id, "caption": "", "permalink": f"https://www.youtube.com/watch?v={video_id}",
                "timestamp": ""}
        if yt.can_spend("videos.list", 0):
            try:
                v = yt.get_video(video_id)
                sn = v.get("snippet") or {}
                post["caption"] = (sn.get("title") or "") + "\n" + (sn.get("description") or "")[:1500]
                post["timestamp"] = sn.get("publishedAt") or ""
            except yt.YouTubeError as e:
                if e.fatal or e.quota:
                    raise
                log.warning("Video ma'lumotini olib bo'lmadi (%s): %s", video_id, e)
        self._videos[video_id] = post
        return post

    # ----- AI -----

    def _ask(self, text, post, author=""):
        facts = catalog.post_facts(post)
        message = catalog.facts_block(facts)
        lessons = brain.lessons_block()
        if lessons:
            message += "\n\n" + lessons
        if facts["task"]:
            message += f"\n\nEGASINING VAZIFASI:\n{facts['task']}"
        message += ("\n\nMUHIM: javob FAQAT shu videoning FAKTLARI va mavzusiga tayanadi. "
                    "BU YOUTUBE: direkt yo'q, narx komentda yozilmaydi.")
        message += f"\n\n<komment>{text[:500]}</komment>"
        system = SYSTEM_PROMPT + "\n\n" + humanizer_uz.TELLS_BLOCK
        return ar._customer_json(self.ai, system, message, 0.9)

    def judge(self, text, post, author=""):
        """Bitta komment uchun qaror (yuborilmaydi). verdict: category, reply, action(auto|approve|skip), reason."""
        result = self._ask(text, post, author)
        verdict = ar.assess(result, text)
        if verdict["action"] == "auto":
            verdict["reply"] = ar.drop_repeated_tail(verdict["reply"], self._recent)
            if ar.too_similar(verdict["reply"], self._recent):
                pool = YT_FALLBACK.get(verdict["category"]) or YT_FALLBACK["positive"]
                alts = [x for x in pool if not ar.too_similar(x, self._recent)]
                if alts:
                    verdict["reply"] = random.choice(alts)
        verdict, _ = fix_reply(verdict, self._recent)
        if verdict["action"] == "auto" and (not verdict["reply"] or has_price(verdict["reply"])
                                            or DIRECT_RE.search(verdict["reply"])):
            verdict = {**verdict, "action": "approve", "reply": "",
                       "reason": "Tayyor javob YouTube qoidalaridan o'tmadi"}
        return verdict

    # ----- bitta tekshiruv sikli -----

    def run_once(self, force=False):
        with self._run_lock:
            return self._run_once(force)

    def _run_once(self, force=False):
        """Voqealar: {"type": "sent"|"approval"|"test", ...}. Kvota tugasa yoki tez-tez chaqirilsa hech narsa qilmaydi."""
        if self.mode == "off":
            return []
        now = time.time()
        if not force and now - self._last_poll < POLL_MIN - 30:
            return []                       # himoya: 3 daqiqadan tez-tez o'qilmaydi
        stats = {"time": datetime.now(ar.TASHKENT).strftime("%H:%M"), "threads": 0, "new": 0, "sent": 0,
                 "approval": 0, "test": 0, "skipped": 0, "ai_errors": 0, "send_errors": 0, "known": 0,
                 "old": 0, "mine": 0, "quota_stop": False}
        self.last_run = stats
        events = []
        if self.quota_blocked():
            stats["quota_stop"] = True
            return events
        if not yt.is_connected():
            stats["error"] = "kanal ulanmagan"
            return events
        if not yt.can_spend("commentThreads.list", 0):
            self._stop_for_quota(stats)
            return events
        self._last_poll = now
        if not self._channel:
            self._channel = yt.channel_id()
        self._resolve_unknown(stats)
        try:
            threads = yt.list_comment_threads(self._channel, _env_int("YT_THREADS_PER_POLL", 50))
        except yt.YouTubeError as e:
            if e.quota:
                self._stop_for_quota(stats)
                return events
            raise
        stats["threads"] = len(threads)
        per_run = _env_int("YT_MAX_PER_RUN", 5)
        max_age = _env_int("YT_MAX_AGE_HOURS", 48)
        delay_min = _env_int("REPLY_DELAY_MIN", 4)
        delay_max = max(delay_min, _env_int("REPLY_DELAY_MAX", 10))
        processed = 0
        for c in reversed(threads):          # eskisidan yangisiga
            cid, text = c.get("id"), (c.get("text") or "").strip()
            with self.lock:
                known = cid in self.state.done or cid in self.state.pending or cid in self.state.test_seen
            if not cid or not text or known:
                stats["known"] += 1
                continue
            if c["author_channel"] == self._channel or c["replied_by_us"]:
                stats["mine"] += 1
                with self.lock:
                    self.state.mark(cid, "already")
                    self.state.save()
                continue
            if not ar.is_fresh(c.get("timestamp", ""), max_age):
                stats["old"] += 1
                continue
            if processed >= per_run:
                break
            stats["new"] += 1
            with self.lock:
                if self.state.attempts.get(cid, 0) >= ar.MAX_ATTEMPTS:
                    self.state.mark(cid, "gave_up")
                    self.state.save()
                    continue
            author = c.get("username") or ""
            try:
                post = self._post(c.get("video_id") or "")
                verdict = self.judge(text, post, author)
            except yt.YouTubeError as e:
                if e.quota:
                    self._stop_for_quota(stats)
                    return events
                if e.fatal:
                    raise
                stats["ai_errors"] += 1
                continue
            except Exception as e:  # noqa: BLE001 - AI xatosi: komment yo'qolmaydi, keyingi safar qayta
                if getattr(e, "fatal", False):
                    raise
                stats["ai_errors"] += 1
                if getattr(e, "waiting", False):
                    stats["ai_errors"] -= 1
                    continue
                with self.lock:
                    self.state.attempts[cid] = self.state.attempts.get(cid, 0) + 1
                    self.state.save()
                log.warning("AI xatosi (%s), comment=%s", type(e).__name__, cid)
                continue
            info = {"cid": cid, "post": c.get("video_id") or "", "username": author, "text": text[:500],
                    "permalink": post.get("permalink", ""), "category": verdict["category"],
                    "reply": verdict["reply"], "reason": verdict["reason"], "platform": "youtube"}

            def A(action, **kw):
                audit.record("comment", platform="youtube", action=action, cid=cid, post=info["post"],
                             link=info["permalink"], user=author, text=text,
                             cap=" ".join((post.get("caption") or "").split())[:160], **kw)

            if verdict["action"] == "skip":
                A("skip", category=verdict["category"], reason=verdict["reason"])
                stats["skipped"] += 1
                with self.lock:
                    self.state.mark(cid, "skipped")
                    self.state.save()
                continue
            if verdict["action"] == "approve":
                # raqobatchi / so'kinish / salbiy / ishonch past: faqat Founder "ha"si bilan yuboriladi
                A("approval", category=verdict["category"], reason=verdict["reason"], reply=verdict["reply"])
                with self.lock:
                    self.state.pending[cid] = {**info, "created": int(time.time()), "msg_id": None}
                    self.state.save()
                stats["approval"] += 1
                events.append({"type": "approval", **info})
                processed += 1
                continue
            if self.mode == "test":
                with self.lock:
                    self.state.test_seen[cid] = int(time.time())
                    self.state.save()
                stats["test"] += 1
                A("test", category=verdict["category"], reply=verdict["reply"])
                events.append({"type": "test", **info})
                processed += 1
                continue
            # --- haqiqiy yuborish: kunlik limit va YouTube kvotasi ---
            with self.lock:
                if self.state.today_count() >= self.day_limit():
                    log.warning("YouTube kunlik javob limiti (%s) to'ldi", self.day_limit())
                    stats["day_limit"] = True
                    break
            if not yt.can_spend("comments.insert", self.quota_reserve()):
                self._stop_for_quota(stats)
                break
            outcome = self._send(cid, verdict["reply"], author, info, verdict["category"], stats)
            if outcome == "quota":
                self._stop_for_quota(stats)
                break
            if outcome == "unclear":
                stats["unclear"] = stats.get("unclear", 0) + 1
                A("send_unclear", category=verdict["category"], reply=verdict["reply"])
                continue
            if outcome == "already":
                stats["mine"] += 1
                continue
            if outcome == "failed":
                stats["send_errors"] += 1
                A("send_error", category=verdict["category"], reply=verdict["reply"])
                continue
            stats["sent"] += 1
            A("sent", category=verdict["category"], reply=verdict["reply"])
            events.append({"type": "sent", **info})
            processed += 1
            self._recent.append(ar.strip_mentions(verdict["reply"]))
            if not _env_int("YT_NO_DELAY", 0):
                time.sleep(random.randint(delay_min, delay_max))
        audit.record("run", platform="youtube", **{k: v for k, v in stats.items() if k != "time"})
        return events

    # ----- bir martalik yuborish va noaniq natija -----

    def _our_reply_exists(self, cid):
        """True/False; tekshirib bo'lmasa None (u holda yuborilmaydi). 1 birlik."""
        if not yt.can_spend("comments.list", 0):
            return None
        try:
            return bool(yt.has_our_reply(cid, self._channel or yt.channel_id()))
        except yt.YouTubeError as e:
            if e.fatal:
                raise
            return None

    def _mark_unknown(self, cid, reply):
        with self.lock:
            self.state.flags.setdefault("unknown", {})[cid] = {"reply": reply, "t": int(time.time())}
            self.state.done[cid] = "unknown"
            self.state.pending.pop(cid, None)
            self.state.save()

    def _send(self, cid, reply, author, info, category, stats):
        """comments.insert BIR marta. Qaytaradi: sent | failed | unclear | quota.
        Oldin urinish bo'lgan (yoki natijasi noaniq) komentga yuborishdan oldin comments.list bilan tekshiriladi."""
        with self.lock:
            prior = self.state.attempts.get(cid, 0) > 0 or cid in self.state.flags.get("unknown", {})
        if prior:
            exists = self._our_reply_exists(cid)
            if exists is None:
                self._mark_unknown(cid, reply)
                return "unclear"            # tekshirib bo'lmadi: yubormaymiz
            if exists:
                self._finish_sent(cid, author, info, category, "sent")
                return "already"
        with self.lock:
            self.state.attempts[cid] = self.state.attempts.get(cid, 0) + 1
            self.state.save()
        try:
            yt.reply_to_comment(cid, reply)
        except yt.YouTubeError as e:
            if e.quota:
                return "quota"
            if e.unclear:
                self._mark_unknown(cid, reply)
                return "unclear"
            if e.fatal:
                raise
            return "failed"
        self._finish_sent(cid, author, info, category, "sent")
        return "sent"

    def _finish_sent(self, cid, author, info, category, status):
        with self.lock:
            self.state.flags.get("unknown", {}).pop(cid, None)
            self.state.mark(cid, status)
            self.state.add_sent(category, author, info.get("post", ""))
            self.state.save()

    def _resolve_unknown(self, stats, limit=5):
        """Noaniq natijali komentlar: javobimiz bor bo'lsa 'sent', yo'q bo'lsa qayta ko'rib chiqishga qaytariladi
        (keyingi yuborishdan oldin yana comments.list tekshiruvi bo'ladi)."""
        with self.lock:
            items = list(self.state.flags.get("unknown", {}).items())[:limit]
        for cid, rec in items:
            exists = self._our_reply_exists(cid)
            if exists is None:
                continue
            with self.lock:
                self.state.flags.get("unknown", {}).pop(cid, None)
                if exists:
                    self.state.mark(cid, "sent")
                    self.state.add_sent("", "", "")
                    stats["resolved_sent"] = stats.get("resolved_sent", 0) + 1
                elif self.state.attempts.get(cid, 0) >= ar.MAX_ATTEMPTS:
                    self.state.mark(cid, "gave_up")
                else:
                    self.state.done.pop(cid, None)      # javob yo'q: keyingi o'qishda qayta ko'riladi
                self.state.save()

    def _stop_for_quota(self, stats):
        """Kunlik kvota chegarasi: YouTube kuni (Tinch okeani) tugaguncha tekshirish ham, yuborish ham to'xtaydi."""
        stats["quota_stop"] = True
        with self.lock:
            self.state.flags["quota_stop"] = pacific_day()
            self.state.save()
        log.warning("YouTube kvotasi chegarasi: %s/%s, javoblar to'xtatildi", yt.quota_used(), yt.DAILY_QUOTA)
        audit.record("selfheal", action="yt_quota_stop", used=yt.quota_used(), limit=yt.DAILY_QUOTA)

    # ----- ruxsat kutish navbati (faqat founder_ok bilan) -----

    def get_pending(self):
        with self.lock:
            return [{"cid": cid, **item} for cid, item in self.state.pending.items()]

    def approve(self, cid, text=None, founder_ok=False):
        """Navbatdagi javobni YUBORADI. Faqat founder_ok=True bo'lsa (Founder'ning o'z "ha"si).
        Qaytaradi: (ok, xabar)."""
        if founder_ok is not True:
            return False, "Yuborish uchun Founder'ning o'z tasdig'i (founder_ok) kerak"
        with self.lock:
            item = self.state.pending.get(cid)
        if item is None:
            return False, "Bu komment allaqachon ko'rib chiqilgan."
        reply = (text or "").strip()[:ar.MAX_REPLY_LEN] if text else item.get("reply", "")
        if not reply:
            return False, "Tayyor javob yo'q: text bilan o'zingiz yozing."
        if has_price(reply) or DIRECT_RE.search(reply):
            return False, "Komentda narx, raqam yoki direkt haqida gap bo'lmaydi: matnni o'zgartiring."
        if not yt.can_spend("comments.insert", 0):
            return False, "Bugungi YouTube kvotasi tugadi, ertaga tiklanadi."
        with self.lock:
            if cid in self._inflight:
                return False, "Bu komment hozir yuborilmoqda, kuting."
            self._inflight.add(cid)
        sent = False
        try:
            with self.lock:
                if cid not in self.state.pending:
                    return False, "Bu komment allaqachon ko'rib chiqilgan."
            exists = self._our_reply_exists(cid)     # ikki marta bosish / noaniq oldingi urinish
            if exists is None:
                return False, "Javob yozilganmi-yo'qmi tekshirib bo'lmadi, takror yuborilmadi. Birozdan keyin qayta urinib ko'ring."
            if exists:
                with self.lock:
                    self.state.mark(cid, "sent_manual")
                    self.state.save()
                return False, "Bu komentga javob allaqachon yozilgan, takror yuborilmadi."
            try:
                yt.reply_to_comment(cid, reply)
            except yt.YouTubeError as e:
                if e.unclear:
                    # holat _inflight bo'shatilishidan OLDIN yoziladi: pending'dan chiqadi, keyingi so'rov yubormaydi
                    self._mark_unknown(cid, reply)
                    return False, "Yuborish natijasi noaniq (timeout/xato). Komment 'noaniq' deb belgilandi: avto-tekshiruv comments.list bilan hal qiladi, takror yuborilmaydi."
                return False, f"Yuborilmadi: {e}"
            # muvaffaqiyat: holat _inflight bo'shatilishidan OLDIN, lock ostida yoziladi
            with self.lock:
                self.state.flags.get("unknown", {}).pop(cid, None)
                self.state.mark(cid, "sent_manual")
                self.state.save()
            sent = True
        finally:
            with self.lock:
                self._inflight.discard(cid)
        if not sent:
            return False, "Yuborilmadi."
        if text and reply != item.get("reply"):
            audit.record("owner_edit", where="comment", platform="youtube", customer=item.get("text", ""),
                         draft=item.get("reply", ""), owner=reply, category=item.get("category", ""))
        audit.record("comment", platform="youtube", action="sent_manual", cid=cid, post=item.get("post", ""),
                     user=item.get("username", ""), text=item.get("text", ""), reply=reply,
                     category=item.get("category", ""))
        return True, f"Javob yuborildi: {reply}"

    def reject(self, cid):
        with self.lock:
            if cid not in self.state.pending:
                return False, "Bu komment allaqachon ko'rib chiqilgan."
            self.state.mark(cid, "rejected")
            self.state.save()
        return True, "Javobsiz qoldirildi."
