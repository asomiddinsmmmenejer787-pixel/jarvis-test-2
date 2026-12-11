"""
webapp.py
---------
Telegram Mini App (Jarvis HUD) uchun backend.

- Har bir so'rov Telegram initData imzosi bilan tekshiriladi (HMAC, bot tokeni bilan).
  Faqat bot egasi kira oladi.
- Uzoq ishlar (Instagram tahlili, Jarvis javobi) "job" sifatida fon threadida bajariladi,
  interfeys esa ularning bosqichlarini jonli ko'rsatadi.
- Bosqichlar faqat umumiy nomlar (So'rov qabul qilindi, Tahlil qilinmoqda...),
  AI'ning ichki fikrlash jarayoni ko'rsatilmaydi.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import contextvars
import threading
import time

import requests
import uuid
from datetime import datetime
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, Body, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

import accounts
import ads_api
import analytics
import audit
import brain
import followers_live
import youtube_api
import youtube_stats
import selfheal
import reel_sources
import catalog
from ai.base import is_error_text
import config
import instagram_api as ig
from instagram_api import InstagramError

log = logging.getLogger("webapp")

async def _account_dep(request: Request, x_account: str = Header(default=""), x_init_data: str = Header(default="")):
    """HUD tepasida tanlangan profil (X-Account: main | toy). Shu so'rovdagi Instagram, do'kon,
    xotira va komentlar shu akkauntga tegishli bo'ladi."""
    accounts.set_current(x_account)
    # Agentlik (Nexora) o'zgartirgan har bir narsa jurnalda ko'rinsin
    if request.method != "GET" and str(x_init_data).startswith("agent:") and agent_from_init_data(x_init_data):
        try:
            audit.record("agency", action="hud", method=request.method, path=request.url.path,
                         account=accounts.current())
        except Exception as e:  # noqa: BLE001
            log.warning("Agentlik amali jurnalga yozilmadi: %s", e)


router = APIRouter(dependencies=[Depends(_account_dep)])
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webapp")
INIT_DATA_MAX_AGE = 24 * 3600

_ctx = {"jarvis": None, "responder": None, "get_owner_id": None, "bot_token": "", "started": time.time()}
_acc_objs = {}   # akkaunt -> {"responder": ..., "chat": ...} (asosiy akkaunt _ctx'da)
_jobs = {}
_jobs_lock = threading.Lock()
_cache = {}


def init(jarvis, responder, get_owner_id, bot_token, chat=None):
    _ctx.update(jarvis=jarvis, responder=responder, get_owner_id=get_owner_id, bot_token=bot_token, chat=chat)


def set_youtube(responder):
    """YouTube komentlariga javob tizimini ulaydi (T-0021)."""
    _ctx["youtube_comments"] = responder


def _ytc():
    return _ctx.get("youtube_comments")


def set_account(acc, responder, chat=None):
    """Qo'shimcha akkaunt (o'yinchoq profili) javob tizimlarini ulaydi."""
    _acc_objs[accounts.normalize(acc)] = {"responder": responder, "chat": chat}


def _resp():
    acc = accounts.current()
    if acc == accounts.MAIN:
        return _ctx.get("responder")
    return (_acc_objs.get(acc) or {}).get("responder")


_fb = {"comments": None, "chat": None}


def set_facebook(comments, chat=None):
    """Facebook sahifa komentlari va Messenger tizimlarini ulaydi (facebook_page.py)."""
    _fb.update(comments=comments, chat=chat)


def _fb_gate(body):
    """Ruxsat kutayotgan komment/xabarni yuborish: agentlik (Nexora) uchun Founder 'ha'si (founder_ok) shart.
    require_founder_ok agentlik boshqaruvi branch'ida (agency/pm-full-control) bor; bo'lmasa egasi kirishi yetarli."""
    gate = globals().get("require_founder_ok")
    if gate:
        gate(body)


def _chat():
    acc = accounts.current()
    if acc == accounts.MAIN:
        return _ctx.get("chat")
    return (_acc_objs.get(acc) or {}).get("chat")


def webapp_url():
    url = (os.environ.get("WEBAPP_URL") or "").strip()
    if url:
        return url
    domain = (os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip()
    return f"https://{domain}/app" if domain else ""


# ---------- Telegram initData tekshiruvi ----------

def verify_init_data(init_data, bot_token, max_age=INIT_DATA_MAX_AGE):
    """To'g'ri bo'lsa Telegram user dict'ini, aks holda None qaytaradi."""
    if not init_data or not bot_token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        return None
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        return None
    try:
        if time.time() - int(pairs.get("auth_date", "0")) > max_age:
            return None
        user = json.loads(pairs.get("user", "{}"))
    except (ValueError, TypeError):
        return None
    return user if isinstance(user, dict) and user.get("id") else None


# 10.12 (Founder): Jarvis'ni Nexora PM to'liq boshqaradi. Agentlik HUD'dagi har bir /api amalini egasi kabi
# chaqira oladi: X-Init-Data = "agent:<kuzatuv kaliti>". Har bir o'zgartiruvchi so'rov audit jurnaliga yoziladi.
# Ikki chegara egasida qoladi: (1) egasining o'z qoidalari (faqat /agent/... orqali, himoyalangan);
# (2) ruxsat kutayotgan koment/direktni yuborish faqat Founder "ha" deganda: body.founder_ok = true.
AGENT_AUTH_PREFIX = "agent:"
_is_agent = contextvars.ContextVar("jarvis_is_agent", default=False)


def agent_from_init_data(init_data):
    """'agent:<kalit>' bo'lsa va kalit to'g'ri bo'lsa True."""
    raw = str(init_data or "")
    return raw.startswith(AGENT_AUTH_PREFIX) and audit.key_ok(raw[len(AGENT_AUTH_PREFIX):])


def is_agent():
    return _is_agent.get()


def require_founder_ok(body):
    """Agentlik ruxsat kutayotgan narsani yuborishi uchun Founder'ning o'z "ha"si kerak."""
    if is_agent() and body.get("founder_ok") is not True:
        raise HTTPException(status_code=403, detail="Founder 'ha' demaguncha agentlik yubora olmaydi (founder_ok)")


def require_owner(init_data):
    if agent_from_init_data(init_data):
        _is_agent.set(True)
        owner = _ctx["get_owner_id"]() if _ctx["get_owner_id"] else None
        return {"id": owner or 0, "agent": True}
    _is_agent.set(False)
    user = verify_init_data(init_data, _ctx["bot_token"])
    if user is None:
        raise HTTPException(status_code=401, detail="Telegram orqali oching")
    owner = _ctx["get_owner_id"]() if _ctx["get_owner_id"] else None
    if owner is None or int(user["id"]) != int(owner):
        raise HTTPException(status_code=403, detail="Bu shaxsiy panel")
    return user


# ---------- yordamchilar ----------

def _cached(key, ttl, fn):
    key = f"{accounts.current()}:{key}"
    item = _cache.get(key)
    if item and time.time() - item[0] < ttl:
        return item[1]
    value = fn()
    _cache[key] = (time.time(), value)
    return value


def _jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, datetime):
        return obj.isoformat()
    return obj


def _report_path():
    return accounts.path("last_report.json")


def _save_report(report):
    try:
        os.makedirs(os.path.dirname(_report_path()), exist_ok=True)
        with open(_report_path() + ".tmp", "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False)
        os.replace(_report_path() + ".tmp", _report_path())
    except OSError:
        log.exception("Hisobotni saqlab bo'lmadi")


def _load_report():
    try:
        with open(_report_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def build_report(data, analysis=None):
    """analytics.collect() natijasini interfeys uchun ixcham JSON'ga aylantiradi."""
    posts = []
    for m in data["posts"]:
        posts.append({
            "kind": m["kind"], "date": m["dt"].strftime("%d.%m %H:%M") if m["dt"] else "",
            "views": m["views"], "reach": m["reach"], "likes": m["likes"], "comments": m["comments"],
            "shares": m["shares"], "saved": m["saved"], "er": m["er"], "save_rate": m["save_rate"],
            "share_rate": m["share_rate"], "avg_watch_s": m["avg_watch_s"], "hook": m["hook"],
            "permalink": m["permalink"],
        })
    audience = {}
    for key, rows in (data.get("audience") or {}).items():
        total = sum(v or 0 for _, v in rows) or 1
        audience[key] = [[analytics.GENDERS.get(lbl, lbl) if key == "gender" else lbl,
                          round((v or 0) * 100 / total)] for lbl, v in rows[:5]]
    p = data["profile"]
    return _jsonable({
        "created": datetime.now(analytics.TASHKENT).strftime("%d.%m.%Y %H:%M"),
        "profile": {"username": p.get("username"), "followers": p.get("followers_count"),
                    "media_count": p.get("media_count")},
        "followers_change": data.get("followers_change") or {},
        "account": data.get("account") or {},
        "formats": data.get("formats") or {},
        "slots": {k: {"count": c, "avg": v} for k, (c, v) in (data.get("slots") or {}).items()},
        "frequency": data.get("frequency") or {},
        "posts": posts,
        "stories": len(data.get("stories") or []),
        "audience": audience,
        "missing": data.get("missing") or [],
        "analysis": analysis,
    })


# ---------- jarayonlar (job) ----------

class JobError(Exception):
    """Foydalanuvchiga ko'rsatiladigan tushunarli xato."""


class Job:
    def __init__(self, kind, steps):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.steps = [{"key": k, "name": n, "state": "wait", "t": None} for k, n in steps]
        self.status = "running"
        self.result = None
        self.error = None
        self.started = time.time()
        self.finished = None

    def step(self, key):
        now = time.time()
        found = False
        for s in self.steps:
            if s["key"] == key:
                s["state"], s["t"], found = "active", now, True
                break
            if s["state"] in ("wait", "active"):
                if s["state"] == "active":
                    s["dur"] = round(now - (s["t"] or now), 1)
                s["state"] = "done"
        if not found:
            log.debug("Noma'lum bosqich: %s", key)

    def finish(self, result=None, error=None):
        now = time.time()
        for s in self.steps:
            if s["state"] == "active":
                s["dur"] = round(now - (s["t"] or now), 1)
                s["state"] = "error" if error else "done"
            elif s["state"] == "wait" and not error:
                s["state"] = "done"
        self.result, self.error = result, error
        self.status = "error" if error else "done"
        self.finished = now

    def view(self):
        return {"id": self.id, "kind": self.kind, "status": self.status, "steps": self.steps,
                "elapsed": round((self.finished or time.time()) - self.started, 1),
                "result": self.result, "error": self.error}


def start_job(kind, steps, fn):
    job = Job(kind, steps)
    with _jobs_lock:
        old = [k for k, j in _jobs.items() if j.finished and time.time() - j.finished > 3600]
        for k in old:
            _jobs.pop(k, None)
        _jobs[job.id] = job

    def run():
        try:
            job.step(steps[0][0])
            job.finish(result=fn(job))
        except InstagramError as e:
            job.finish(error=_ig_error(e))
        except JobError as e:
            job.finish(error=str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("Mini ilova jarayonida xato (%s)", kind)
            job.finish(error=f"Kutilmagan xato: {type(e).__name__}")

    ctx = contextvars.copy_context()   # job ham shu profil uchun ishlaydi
    threading.Thread(target=ctx.run, args=(run,), daemon=True, name=f"job-{kind}").start()
    return job


def _ig_error(e):
    if getattr(e, "code", None) == "no_token":
        return "Instagram ulanmagan. Botga /igtoken bilan token yuboring."
    if getattr(e, "fatal", False):
        return "Instagram token yaroqsiz. Botga yangi token yuboring: /igtoken IGAA..."
    if getattr(e, "rate_limited", False):
        return "Instagram limiti to'ldi, 30-60 daqiqadan keyin urinib ko'ring."
    return f"Instagram xatosi: {e}"


def _ai_text(text):
    """AI xatosini oddiy matndan ajratadi."""
    if is_error_text(text):
        return None, text.split("]", 1)[1].strip()
    return text, None


# ---------- sahifa ----------

@router.get("/app")
async def app_page():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-cache"})


PRIVACY_HTML = """<!DOCTYPE html><html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Maxfiylik siyosati — Jarvis</title>
<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 18px;line-height:1.6;color:#1b2430}
h1{font-size:24px}h2{font-size:18px;margin-top:28px}</style></head><body>
<h1>Maxfiylik siyosati / Privacy Policy</h1>
<p>Jarvis — @bolalar_dunyosi.uzb Instagram akkauntining egasi uchun ichki SMM yordamchisi.
Ilovadan faqat akkaunt egasi foydalanadi.</p>
<h2>Qanday ma'lumotlar ishlatiladi</h2>
<p>Akkauntning o'z postlari statistikasi, postlarga yozilgan komentlar va ularga javob berish uchun zarur
ma'lumotlar (komment matni va foydalanuvchi nomi). Ma'lumotlar faqat statistika tahlili va komentlarga javob
berish uchun ishlatiladi, uchinchi shaxslarga sotilmaydi va berilmaydi.</p>
<h2>Saqlash</h2>
<p>Javob berilgan komentlarning identifikatorlari takror javob bermaslik uchun saqlanadi. Komment matnlari
ruxsat kutayotgan holatda vaqtincha saqlanadi va ko'rib chiqilgandan keyin o'chiriladi.</p>
<h2>Ma'lumotni o'chirish / Data deletion</h2>
<p>Ma'lumotlaringizni o'chirishni so'rash uchun @bolalar_dunyosi.uzb Instagram sahifasiga direkt orqali yozing.
So'rov 30 kun ichida bajariladi.</p>
<h2>English summary</h2>
<p>Jarvis is an internal assistant used only by the owner of the @bolalar_dunyosi.uzb Instagram account to view
the account's own insights and reply to comments on its posts. Data is not sold or shared with third parties.
To request deletion of your data, send a direct message to @bolalar_dunyosi.uzb on Instagram.</p>
</body></html>"""


@router.get("/audit/{key}")
def audit_page(key: str, since: int = 0, limit: int = 300, kinds: str = ""):
    """Ishlab chiquvchi uchun maxfiy kuzatuv sahifasi (kalit /kuzatuv buyrug'ida)."""
    from fastapi.responses import PlainTextResponse
    if not audit.key_ok(key):
        raise HTTPException(status_code=404, detail="Not Found")
    status = None
    responder = _ctx.get("responder")
    if responder is not None:
        status = responder.status()
        status["lessons"] = brain.get_lessons()
        chat = _chat()
        status["chat_mode"] = chat.mode if chat is not None else None
    ks = tuple(k for k in kinds.split(",") if k) or None
    text = audit.text_dump(since, max(1, min(1000, limit)), ks, status)
    if responder is not None and since == 0:
        def row(it, keys):
            return json.dumps({k: (it.get(k)[:300] if isinstance(it.get(k), str) else it.get(k)) for k in keys},
                              ensure_ascii=False, default=str)
        parts = ["\n\nRUXSAT KUTAYOTGAN KOMENTLAR:"]
        parts += [row(i, ("cid", "created", "username", "text", "category", "reason", "reply", "permalink"))
                  for i in responder.get_pending()]
        parts.append("\nRUXSAT KUTAYOTGAN DIREKT (komentdan keyin):")
        parts += [row(i, ("cid", "created", "username", "comment", "topic", "reason", "text"))
                  for i in responder.get_dm_pending()]
        chat = _chat()
        if chat is not None:
            parts.append("\nRUXSAT KUTAYOTGAN DIREKT SUHBATLAR:")
            parts += [row(i, ("key", "created", "username", "history", "text", "kind", "reason"))
                      for i in chat.get_pending()]
        text += "\n".join(parts)
    return PlainTextResponse(text)


@router.get("/privacy")
async def privacy_page():
    return HTMLResponse(PRIVACY_HTML)


# ---------- API ----------

def _card_profile():
    """Profil kartasi uchun: username, obunachilar, rasm (rasm maydoni bo'lmasa oddiy profil)."""
    try:
        return ig._request("GET", "me", {"fields": "username,name,followers_count,media_count,profile_picture_url"})
    except InstagramError as e:
        if e.fatal or e.rate_limited:
            raise
        return ig.get_profile()


def account_card(acc):
    """HUD tepasidagi profil kartasi ma'lumoti (bitta akkaunt)."""
    with accounts.use(acc):
        r, c = _resp(), _chat()
        out = {"acc": acc, "title": accounts.TITLES[acc], "icon": accounts.ICONS[acc],
               "username": accounts.DEFAULT_USERNAMES[acc], "connected": ig.is_configured(),
               "enabled": r is not None}
        if r is not None:
            st = r.status()
            cst = c.status() if c is not None else {}
            out.update(mode=st["mode"], dm_mode=st["dm_mode"], chat_mode=cst.get("mode"),
                       sent_today=st["sent_today"], limit_day=st["limit_day"],
                       pending=st["pending"] + st["dm_pending"] + int(cst.get("pending") or 0),
                       last_run=(st.get("last_run") or {}).get("time"))
        if out["connected"]:
            try:
                p = _cached("card", 300, _card_profile)
                out.update(username=p.get("username") or out["username"], name=p.get("name"),
                           followers=p.get("followers_count"), media_count=p.get("media_count"),
                           picture=p.get("profile_picture_url"))
            except InstagramError as e:
                out["error"] = _ig_error(e)
            try:
                v = followers_live.view()
                out["followers_today"] = (v.get("today") or {}).get("net")
                if out.get("followers") is None:
                    out["followers"] = v.get("count")
            except Exception:  # noqa: BLE001
                pass
        return out


NEXORA_URL = os.environ.get("NEXORA_URL", "http://marketing-agency.railway.internal:8080/status").strip()
_nexora = {"t": 0.0, "v": None}


def _nexora_fetch():
    """Nexora agentligi holati (Railway ichki tarmog'i orqali). 2 soniya kesh."""
    now = time.time()
    if _nexora["v"] is not None and now - _nexora["t"] < 2:
        return _nexora["v"]
    try:
        r = requests.get(NEXORA_URL, timeout=4)
        r.raise_for_status()
        data = r.json()
        data["connected"] = True
    except (requests.RequestException, ValueError) as e:
        data = {"connected": False, "error": f"Agentlik serveriga ulanib bo'lmadi ({type(e).__name__})"}
    _nexora.update(t=now, v=data)
    return data


@router.get("/api/nexora")
def api_nexora(x_init_data: str = Header(default="")):
    """Nexora ofisi: har bir agent nima qilyapti (jonli)."""
    require_owner(x_init_data)
    return JSONResponse(_jsonable(_nexora_fetch()))


# ---------- Agentlik (Railway'dagi Claude) uchun boshqaruv kirishi ----------
# Founder qarori (29.11): agentlik Jarvis'ni 24/7 kuzatadi va qoidalarini o'zi tuzatadi. Kalit: /kuzatuv kaliti.
# Profil: X-Account sarlavhasi (main | toy). Agentlik faqat "🤖" (Jarvis o'zi topgan) va "🏢" (agentlik
# qo'shgan) qoidalarni o'chira oladi; egasining o'z ko'rsatmalari va kod o'zgarmaydi.
AGENCY_PREFIX = "🏢 "
MAX_AGENCY_RULES = 15


def _agent_key(key):
    if not audit.key_ok(key):
        raise HTTPException(status_code=404, detail="Not Found")


def _rules():
    return [{"n": i, "text": x, "by": "agency" if x.startswith(AGENCY_PREFIX) else
             "jarvis" if x.startswith(selfheal.AUTO_PREFIX) else "owner"} for i, x in enumerate(brain.get_lessons())]


@router.get("/agent/{key}/status")
def agent_status(key: str):
    _agent_key(key)
    r = _resp()
    st = r.status() if r is not None else None
    return JSONResponse(_jsonable({"account": accounts.current(), "accounts": accounts.ALL, "status": st,
                                   "rules": _rules(), "selfheal": selfheal.view()}))


def _agency_add_rule(text, via):
    """Agentlik qoidasini qo'shadi (🏢 belgisi bilan). /agent/{key}/rule va agent /api/chat uchun YAGONA yo'l.
    Tekshiruvlar: uzunlik, komentda narx yo'q, o'xshashi yo'q, 15 ta chegarasi, egasining qoidasi o'chmaydi.
    Qaytaradi (ok, sabab, matn). Jurnalga qoida matni bilan yoziladi."""
    text = " ".join(str(text or "").split())[:220]
    if len(text) < 12:
        raise HTTPException(status_code=400, detail="Qoida juda qisqa")
    if selfheal.bad_rule(text):
        raise HTTPException(status_code=400, detail="Egasining qaroriga zid: komentda narx yozilmaydi")
    if any(selfheal._similar(text, x) for x in brain.get_lessons()):
        return False, "o'xshash qoida bor", text
    try:
        brain.add_lesson(AGENCY_PREFIX + text)
    except ValueError:
        raise HTTPException(status_code=409, detail="Qoidalar chegarasi: egasining qoidalari o'chirilmaydi")
    mine = [x for x in _rules() if x["by"] == "agency"]
    while len(mine) > MAX_AGENCY_RULES:
        brain.delete_lesson(mine[0]["n"])
        mine = [x for x in _rules() if x["by"] == "agency"]
    brain.log_entry(f"Agentlik qoida qo'shdi: {text[:120]}")
    audit.record("agency", action="rule_add", rule=text, via=via)
    return True, "", text


@router.post("/agent/{key}/rule")
def agent_rule_add(key: str, body: dict = Body(default={})):
    _agent_key(key)
    ok, reason, _ = _agency_add_rule(body.get("text"), "agent_rule")
    if not ok:
        return JSONResponse({"ok": False, "reason": reason, "rules": _rules()})
    return JSONResponse({"ok": True, "rules": _rules()})


@router.delete("/agent/{key}/rule/{n}")
def agent_rule_delete(key: str, n: int):
    _agent_key(key)
    rules = _rules()
    if not 0 <= n < len(rules):
        raise HTTPException(status_code=404, detail="Bunday qoida yo'q")
    if rules[n]["by"] == "owner":
        raise HTTPException(status_code=403, detail="Egasining ko'rsatmasini faqat egasi o'chiradi")
    removed = brain.delete_lesson(n)
    brain.log_entry(f"Agentlik qoidani o'chirdi: {str(removed)[:120]}")
    audit.record("agency", action="rule_delete", rule=str(removed))
    return JSONResponse({"ok": True, "rules": _rules()})


@router.get("/api/selfheal")
def api_selfheal(x_init_data: str = Header(default="")):
    """O'z-o'zini tuzatish: topilgan xatolar, Jarvis o'zi chiqargan qoidalar, kunlik hisobot."""
    require_owner(x_init_data)
    return JSONResponse(_jsonable(selfheal.view()))


@router.delete("/api/selfheal/rule/{n}")
def api_selfheal_rule_delete(n: int, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    try:
        removed = selfheal.delete_auto(n)
    except IndexError:
        raise HTTPException(status_code=404, detail="Bunday qoida yo'q")
    brain.log_entry(f"Egasi Jarvis qoidasini o'chirdi: {removed[:120]}")
    return JSONResponse(_jsonable(selfheal.view()))


SELFHEAL_STEPS = [
    ("received", "So'rov qabul qilindi"),
    ("collect", "Oxirgi javoblar yig'ilmoqda"),
    ("analyze", "Javoblar tekshirilmoqda"),
    ("prepare", "Xulosa tayyorlanmoqda"),
]


@router.post("/api/selfheal/run")
def api_selfheal_run(x_init_data: str = Header(default="")):
    require_owner(x_init_data)

    def work(job):
        job.step("collect")
        job.step("analyze")
        res = selfheal.review(_ctx["jarvis"].ai_provider, force=True)
        job.step("prepare")
        return {"result": res, "view": selfheal.view()}

    return start_job("selfheal", SELFHEAL_STEPS, work).view()


@router.get("/api/accounts")
def api_accounts(x_init_data: str = Header(default="")):
    """Ikkala profil: HUD tepasida doim ko'rinib turadi."""
    require_owner(x_init_data)
    return JSONResponse(_jsonable({"current": accounts.current(),
                                   "accounts": [account_card(a) for a in accounts.ALL]}))


@router.get("/api/status")
def api_status(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    ai = _ctx["jarvis"].ai_provider
    responder = _resp()
    out = {
        "uptime": int(time.time() - _ctx["started"]),
        "ai": {"provider": type(ai).__name__.replace("Provider", ""),
               "model": getattr(ai, "_resolved_model", None) or getattr(ai, "model", "")},
        "autoreply": responder.status() if responder else None,
        "instagram": {"connected": ig.is_configured()},
        "report": _load_report(),
    }
    if ig.is_configured():
        try:
            profile = _cached("profile", 300, ig.get_profile)
            out["instagram"].update(
                username=profile.get("username"), followers=profile.get("followers_count"),
                media_count=profile.get("media_count"),
                change=analytics.followers_change(profile.get("followers_count")),
            )
            out["instagram"]["account"] = _cached("account7", 1800, lambda: ig.get_account_insights(7))
        except InstagramError as e:
            out["instagram"]["error"] = _ig_error(e)
    return JSONResponse(_jsonable(out))


INSTA_STEPS = [
    ("received", "So'rov qabul qilindi"),
    ("connect", "Instagram'ga ulanish"),
    ("collect", "Postlar, statistika va komentlar yig'ilmoqda"),
    ("metrics", "Ko'rsatkichlar hisoblanmoqda"),
    ("analyze", "Jarvis ma'lumotlarni tahlil qilmoqda"),
    ("prepare", "Hisobot tayyorlanmoqda"),
]


@router.post("/api/insta")
async def api_insta(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    body = await request.json() if await request.body() else {}
    limit = max(3, min(30, int(body.get("limit") or 12)))

    def work(job):
        job.step("connect")
        ig.get_profile()
        job.step("collect")
        data = analytics.collect(limit)
        job.step("metrics")
        if not data["posts"]:
            raise JobError("Akkauntda post topilmadi")
        job.step("analyze")
        text, err = _ai_text(analytics.ai_account_analysis(_ctx["jarvis"].ai_provider, data))
        job.step("prepare")
        report = build_report(data, text)
        report["analysis_error"] = err
        _save_report(report)
        return report

    return start_job("insta", INSTA_STEPS, work).view()


POST_STEPS = [
    ("received", "So'rov qabul qilindi"),
    ("find", "Post qidirilmoqda"),
    ("collect", "Statistika va komentlar yig'ilmoqda"),
    ("compare", "Akkaunt o'rtachasi bilan solishtirilmoqda"),
    ("analyze", "Jarvis postni tahlil qilmoqda"),
    ("prepare", "Xulosa tayyorlanmoqda"),
]


@router.post("/api/post")
async def api_post(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    ref = str((await request.json()).get("ref", "1")).strip() or "1"

    def work(job):
        job.step("find")
        post = analytics.find_post(ref)
        if post is None:
            raise JobError("Post topilmadi: raqam (1 = eng oxirgisi) yoki oxirgi 50 postdan birining havolasini yuboring")
        job.step("collect")
        d = analytics.collect_post(post)
        job.step("compare")
        summary = analytics.post_summary_text(d)
        job.step("analyze")
        text, err = _ai_text(analytics.ai_post_analysis(_ctx["jarvis"].ai_provider, d))
        job.step("prepare")
        m = d["post"]
        return _jsonable({
            "summary": summary, "analysis": text, "analysis_error": err,
            "post": {"kind": m["kind"], "permalink": m["permalink"], "views": m["views"], "er": m["er"],
                     "likes": m["likes"], "comments": m["comments"], "shares": m["shares"],
                     "saved": m["saved"], "hook": m["hook"]},
            "baseline": d["baseline_all"],
        })

    return start_job("post", POST_STEPS, work).view()


CHAT_STEPS = [
    ("received", "So'rov qabul qilindi"),
    ("understand", "So'rov tushunilmoqda"),
    ("context", "Oldingi suhbat konteksti olinmoqda"),
    ("generate", "Javob yaratilmoqda"),
    ("prepare", "Javob tayyorlanmoqda"),
]


@router.post("/api/chat")
async def api_chat(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    text = str((await request.json()).get("text", "")).strip()[:4000]
    if not text:
        raise HTTPException(status_code=400, detail="Bo'sh xabar")
    if ig_token_like(text):
        raise HTTPException(status_code=400, detail="Tokenni bu yerga emas, botga /igtoken bilan yuboring")

    agent = is_agent()   # job oqimida contextvar ko'rinmaydi: oldindan olamiz

    def agency_lesson(rule_text):
        try:
            ok, reason, saved = _agency_add_rule(rule_text, "chat")
        except HTTPException as e:
            ok, reason, saved = False, e.detail, rule_text
        return (f"\n📌 Agentlik qoidasi saqlandi: {saved}" if ok else f"\n📌 Qoida saqlanmadi: {reason}")

    def work(job):
        responder, chat = _resp(), _chat()
        if responder is not None and not text.startswith("/") and ig.is_configured():
            try:
                status, last_post, hist = brain.build_context(responder, chat, _ctx["jarvis"].memory)
                res = brain.think(_ctx["jarvis"].ai_provider, text, status, last_post, hist)
            except Exception as e:  # noqa: BLE001
                log.warning("Xabarni tahlil qilib bo'lmadi: %s", e)
                res = {"kind": "chat"}
            if res.get("kind") == "work":
                lines, recheck = brain.apply(res, responder, chat, lesson_fn=agency_lesson if agent else None)
                reply = "\n".join(lines)
                memory = _ctx["jarvis"].memory
                memory.add("user", text)
                memory.add("jarvis", reply)
                brain.log_entry(f"{'Agentlik' if agent else 'Egasi'} (mini ilova): «{text[:100]}»")
                if recheck:
                    def bg():
                        try:
                            for ev in responder.recheck(recheck)[0]:
                                brain.log_event(ev)
                        except Exception:  # noqa: BLE001
                            log.exception("Qayta tekshiruv xatosi")
                    threading.Thread(target=contextvars.copy_context().run, args=(bg,), daemon=True).start()
                return {"reply": reply}
        reply = _ctx["jarvis"].handle(text, progress=job.step)
        answer, err = _ai_text(reply)
        if err:
            raise JobError(f"Gemini javob bermadi: {err} (/diag bilan tekshiring)")
        return {"reply": answer}

    job = start_job("chat", CHAT_STEPS, work)
    return job.view()


def ig_token_like(text):
    return bool(re.search(r"IG[A-Za-z0-9_\-]{40,}", text))


@router.get("/api/job/{job_id}")
def api_job(job_id: str, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    with _jobs_lock:
        job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Jarayon topilmadi")
    return JSONResponse(_jsonable(job.view()))


@router.get("/api/stories")
def api_stories(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    try:
        followers = _cached("profile", 300, ig.get_profile).get("followers_count")
        out = []
        for s in ig.get_stories():
            try:
                s["insights"] = ig.get_media_insights(s)
            except InstagramError as e:
                if e.fatal or e.rate_limited:
                    raise
                s["insights"] = {}
            m = analytics.post_metrics(s, followers)
            out.append({"time": m["dt"].strftime("%H:%M") if m["dt"] else "", "views": m["views"],
                        "reach": m["reach"], "replies": m["replies"], "shares": m["shares"],
                        "profile_visits": m["profile_visits"], "follows": m["follows"],
                        "permalink": m["permalink"]})
        return {"stories": out}
    except InstagramError as e:
        raise HTTPException(status_code=502, detail=_ig_error(e))


# ---------- komentlar ----------

@router.get("/api/comments")
def api_comments(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    responder = _resp()
    if responder is None:
        return {"enabled": False}
    from auto_reply import CATEGORY_NAMES
    items = [{**p, "category_name": CATEGORY_NAMES.get(p.get("category"), p.get("category"))}
             for p in responder.get_pending()]
    chat = _chat()
    return {"enabled": True, "status": responder.status(), "pending": items,
            "dm_pending": responder.get_dm_pending(),
            "chat": {"status": chat.status(), "pending": chat.get_pending()} if chat else None}


@router.post("/api/comments/mode")
async def api_comments_mode(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    responder = _resp()
    mode = str((await request.json()).get("mode", ""))
    if responder is None or mode not in ("on", "off", "test"):
        raise HTTPException(status_code=400, detail="Noto'g'ri rejim")
    responder.set_mode(mode)
    return {"status": responder.status()}


@router.post("/api/comments/limit")
async def api_comments_limit(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    responder = _resp()
    if responder is None:
        raise HTTPException(status_code=400, detail="Komentga javob tizimi o'chiq")
    try:
        n = int((await request.json()).get("limit"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Limit raqam bo'lsin")
    n = responder.set_day_limit(n)
    brain.log_entry(f"Kunlik komment limiti {n} ga o'zgartirildi (mini ilova)")
    return {"status": responder.status()}


@router.post("/api/comments/saving")
async def api_comments_saving(request: Request, x_init_data: str = Header(default="")):
    """Limitni tejashni yoqish/o'chirish (maqtov va belgilashlarga javobni cheklash)."""
    require_owner(x_init_data)
    responder = _resp()
    if responder is None:
        raise HTTPException(status_code=400, detail="Komentga javob tizimi o'chiq")
    on = (await request.json()).get("on")
    if not isinstance(on, bool):
        raise HTTPException(status_code=400, detail="on true yoki false bo'lsin")
    responder.set_policy(saving=on)
    brain.log_entry(f"Limit tejash {'yoqildi' if on else 'o‘chirildi'} (mini ilova)")
    return {"status": responder.status()}


# ---------- YouTube komentlari (T-0021) ----------

def _ytc_required():
    r = _ytc()
    if r is None:
        raise HTTPException(status_code=400, detail="YouTube komentga javob tizimi o'chiq")
    return r


@router.get("/api/youtube/comments")
def api_youtube_comments(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    r = _ytc()
    if r is None:
        return {"enabled": False}
    return JSONResponse(_jsonable({"enabled": True, "status": r.status(), "pending": r.get_pending()}))


@router.post("/api/youtube/comments/mode")
async def api_youtube_comments_mode(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    r = _ytc_required()
    mode = str((await request.json()).get("mode", ""))
    if mode not in ("on", "off", "test"):
        raise HTTPException(status_code=400, detail="Noto'g'ri rejim")
    r.set_mode(mode)
    brain.log_entry(f"YouTube komentga javob rejimi: {mode}")
    return {"status": r.status()}


@router.post("/api/youtube/comments/limit")
async def api_youtube_comments_limit(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    r = _ytc_required()
    try:
        n = int((await request.json()).get("limit"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Limit raqam bo'lsin")
    n = r.set_day_limit(n)
    brain.log_entry(f"YouTube kunlik javob limiti {n} ga o'zgartirildi")
    return {"status": r.status()}


@router.post("/api/youtube/comments/{cid}")
def api_youtube_comments_action(cid: str, body: dict, x_init_data: str = Header(default="")):
    """Ruxsat navbati: "send" faqat founder_ok=true bilan (Founder'ning o'z "ha"si), "skip" javobsiz qoldiradi."""
    require_owner(x_init_data)
    r = _ytc_required()
    action = body.get("action")
    if action == "send":
        if body.get("founder_ok") is not True:
            raise HTTPException(status_code=403, detail="Yuborish uchun founder_ok: true kerak (Founder'ning o'z tasdig'i)")
        ok, msg = r.approve(cid, (body.get("text") or "").strip() or None, founder_ok=True)
    elif action == "skip":
        ok, msg = r.reject(cid)
    else:
        raise HTTPException(status_code=400, detail="Noma'lum amal")
    return {"ok": ok, "message": msg}


@router.get("/api/ads")
def api_ads(period: str = "7", x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    if not ads_api.is_configured():
        return {"connected": False, "account": ads_api.account_id()}
    try:
        period = period if period in ads_api.PRESETS else "7"
        data = _cached("ads_" + period, 900, lambda: ads_api.get_summary(period))
    except ads_api.AdsError as e:
        return {"connected": True, "error": str(e)}
    return JSONResponse(_jsonable({"connected": True, **data}))



# ---------- YouTube statistikasi (faqat o'qish) ----------

def _yt_owner(x_init_data):
    """HUD egasi (Telegram imzosi) yoki agentlik kaliti: X-Init-Data = 'agent:<kuzatuv kaliti>'."""
    raw = str(x_init_data or "")
    if raw.startswith("agent:") and audit.key_ok(raw[len("agent:"):]):
        return {"agent": True}
    return require_owner(x_init_data)


def _yt_call(fn, *a, **kw):
    if not youtube_api.has_key():
        return {"connected": False, "error": "YouTube API kaliti yo'q (Telegram'da /ytkey)"}
    try:
        return JSONResponse(_jsonable({"connected": True, **fn(*a, **kw)}))
    except youtube_api.YouTubeError as e:
        return JSONResponse({"connected": True, "error": str(e), "quota": bool(e.quota)})


@router.get("/api/youtube/overview")
def api_youtube_overview(refresh: int = 0, x_init_data: str = Header(default="")):
    _yt_owner(x_init_data)
    return _yt_call(youtube_stats.overview, bool(refresh))


@router.get("/api/youtube/videos")
def api_youtube_videos(period: str = "30", n: int = 5, refresh: int = 0, x_init_data: str = Header(default="")):
    _yt_owner(x_init_data)
    return _yt_call(youtube_stats.videos_view, period, n, bool(refresh))


@router.get("/api/youtube/topics")
def api_youtube_topics(period: str = "90", refresh: int = 0, x_init_data: str = Header(default="")):
    _yt_owner(x_init_data)
    return _yt_call(youtube_stats.topics_view, period, bool(refresh))


@router.get("/api/youtube/competitors")
def api_youtube_competitors(refresh: int = 0, x_init_data: str = Header(default="")):
    _yt_owner(x_init_data)
    return _yt_call(youtube_stats.competitors_view, bool(refresh))


@router.post("/api/youtube/competitors")
def api_youtube_competitors_edit(body: dict, x_init_data: str = Header(default="")):
    """{"add": "@handle | UC... | havola"} yoki {"remove": "UC..."}."""
    _yt_owner(x_init_data)
    if not youtube_api.has_key():
        return {"connected": False, "error": "YouTube API kaliti yo'q"}
    try:
        if body.get("add"):
            res = {"added": youtube_stats.add_competitor(str(body["add"])[:200])}
        elif body.get("remove"):
            res = {"removed": youtube_stats.remove_competitor(str(body["remove"])[:200])}
        else:
            raise HTTPException(status_code=400, detail="add yoki remove kerak")
    except youtube_api.YouTubeError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    audit.record("agency" if is_agent_call(x_init_data) else "owner", action="youtube_competitors",
                 change=list(res)[0])
    return {**res, "list": youtube_stats.competitor_refs()}


@router.post("/api/youtube/channel")
def api_youtube_channel(body: dict, x_init_data: str = Header(default="")):
    """O'z kanalimiz: {"channel": "@handle | UC... | havola"}."""
    _yt_owner(x_init_data)
    if not youtube_api.has_key():
        return {"connected": False, "error": "YouTube API kaliti yo'q"}
    try:
        ch = youtube_stats.set_own_channel(str(body.get("channel", ""))[:200])
    except youtube_api.YouTubeError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"channel": {"id": ch["id"], "title": ch["title"]}}


def is_agent_call(x_init_data):
    return str(x_init_data or "").startswith("agent:")


@router.get("/api/feed")
def api_feed(n: int = 15, x_init_data: str = Header(default="")):
    """Jarvisning oxirgi qilgan ishlari (komentga javob, direkt, ruxsatga yuborish)."""
    require_owner(x_init_data)
    return {"items": brain.journal_items(max(1, min(n, 50))), "now": int(time.time())}


@router.get("/api/followers")
def api_followers(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    out = {"connected": ig.is_configured()}
    if not out["connected"]:
        return out
    try:
        followers_live.sample(40)
        out["instagram_today"] = followers_live.instagram_today()
    except InstagramError as e:
        out["error"] = _ig_error(e)
    out.update(followers_live.view())
    try:
        out["reels"] = reel_sources.top()
    except Exception as e:  # noqa: BLE001
        log.warning("Reels manbasi: %s", e)
    out["now"] = int(time.time())
    return JSONResponse(_jsonable(out))


@router.post("/api/comments/{cid}")
def api_comments_action(cid: str, body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    responder = _resp()
    if responder is None:
        raise HTTPException(status_code=400, detail="Komentlarga javob tizimi o'chiq")
    action = body.get("action")
    try:
        if action == "send":
            require_founder_ok(body)
            text = (body.get("text") or "").strip() or None
            msg = responder.approve(cid, text)
        elif action == "hide":
            msg = responder.hide(cid)
        elif action == "skip":
            msg = responder.reject(cid)
        else:
            raise HTTPException(status_code=400, detail="Noma'lum amal")
    except InstagramError as e:
        raise HTTPException(status_code=502, detail=_ig_error(e))
    return {"message": msg}


# ---------- direkt ----------

@router.post("/api/dm/mode")
async def api_dm_mode(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    responder = _resp()
    mode = str((await request.json()).get("mode", ""))
    if responder is None or mode not in ("approve", "auto", "off"):
        raise HTTPException(status_code=400, detail="Noto'g'ri rejim")
    responder.set_dm_mode(mode)
    return {"status": responder.status()}


@router.post("/api/dm/{cid}")
def api_dm_action(cid: str, body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    responder = _resp()
    if responder is None:
        raise HTTPException(status_code=400, detail="Tizim o'chiq")
    try:
        if body.get("action") == "send":
            require_founder_ok(body)
            msg = responder.approve_dm(cid, (body.get("text") or "").strip() or None)
        elif body.get("action") == "skip":
            msg = responder.reject_dm(cid)
        else:
            raise HTTPException(status_code=400, detail="Noma'lum amal")
    except InstagramError as e:
        raise HTTPException(status_code=502, detail=_ig_error(e))
    return {"message": msg}


# ---------- Facebook sahifa ----------

def _fb_systems():
    c, m = _fb.get("comments"), _fb.get("chat")
    if c is None and m is None:
        raise HTTPException(status_code=400, detail="Facebook tizimi o'chiq (Gemini yoki sozlama kerak)")
    return c, m


@router.get("/api/facebook")
def api_facebook(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    c, m = _fb.get("comments"), _fb.get("chat")
    if c is None and m is None:
        return {"enabled": False}
    import facebook_api as fbapi
    return {"enabled": True, "configured": fbapi.is_configured(),
            "comments": {"status": c.status(), "pending": c.get_pending()} if c else None,
            "chat": {"status": m.status(), "pending": m.get_pending()} if m else None}


@router.post("/api/facebook/mode")
async def api_facebook_mode(request: Request, x_init_data: str = Header(default="")):
    """Facebook komentlariga javob rejimi: on | off | test."""
    require_owner(x_init_data)
    c, _m = _fb_systems()
    mode = str((await request.json()).get("mode", ""))
    if c is None or mode not in ("on", "off", "test"):
        raise HTTPException(status_code=400, detail="Noto'g'ri rejim")
    c.set_mode(mode)
    brain.log_entry(f"Facebook komment rejimi {mode} ga o'zgartirildi (mini ilova)")
    return {"status": c.status()}


@router.post("/api/facebook/chat/mode")
async def api_facebook_chat_mode(request: Request, x_init_data: str = Header(default="")):
    """Messenger rejimi: on (=auto) | auto | approve | test | off."""
    require_owner(x_init_data)
    _c, m = _fb_systems()
    mode = str((await request.json()).get("mode", ""))
    if m is None or mode not in ("on", "auto", "approve", "test", "off"):
        raise HTTPException(status_code=400, detail="Noto'g'ri rejim")
    m.set_mode(mode)
    brain.log_entry(f"Facebook Messenger rejimi {mode} ga o'zgartirildi (mini ilova)")
    return {"status": m.status()}


@router.post("/api/facebook/limit")
async def api_facebook_limit(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    c, _m = _fb_systems()
    try:
        n = int((await request.json()).get("limit"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Limit raqam bo'lsin")
    return {"status": {**c.status(), "limit_day": c.set_day_limit(n)}}


@router.post("/api/facebook/comments/{cid}")
def api_facebook_comment_action(cid: str, body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    c, _m = _fb_systems()
    if c is None:
        raise HTTPException(status_code=400, detail="Facebook komment tizimi o'chiq")
    action = body.get("action")
    try:
        if action == "send":
            _fb_gate(body)
            msg = c.approve(cid, (body.get("text") or "").strip() or None)
        elif action == "hide":
            msg = c.hide(cid)
        elif action == "skip":
            msg = c.reject(cid)
        else:
            raise HTTPException(status_code=400, detail="Noma'lum amal")
    except Exception as e:  # noqa: BLE001
        if isinstance(e, HTTPException):
            raise
        from facebook_api import FacebookError
        if isinstance(e, FacebookError):
            raise HTTPException(status_code=502, detail=str(e))
        raise
    return {"message": msg}


@router.post("/api/facebook/chat/{key}")
def api_facebook_chat_action(key: str, body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    _c, m = _fb_systems()
    if m is None:
        raise HTTPException(status_code=400, detail="Messenger tizimi o'chiq")
    action = body.get("action")
    try:
        if action == "send":
            _fb_gate(body)
            msg = m.approve(key, (body.get("text") or "").strip() or None)
        elif action == "skip":
            msg = m.reject(key)
        else:
            raise HTTPException(status_code=400, detail="Noma'lum amal")
    except Exception as e:  # noqa: BLE001
        if isinstance(e, HTTPException):
            raise
        from facebook_api import FacebookError
        if isinstance(e, FacebookError):
            raise HTTPException(status_code=502, detail=str(e))
        raise
    return {"message": msg}


# ---------- postlar bo'yicha ma'lumot ----------

@router.get("/api/posts")
def api_posts(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    data = catalog.load()
    out = {"shop": data["shop"], "memory": data["memory"], "posts": []}
    if not ig.is_configured():
        out["posts_error"] = "Instagram ulanmagan"
        return out
    try:
        recent = _cached("hud_posts", 120, lambda: ig.get_recent_posts(30))
    except InstagramError as e:
        out["posts_error"] = _ig_error(e)
        return out
    for p in recent:
        facts = catalog.post_facts(p)
        out["posts"].append({
            "id": p.get("id"), "kind": analytics.kind_name(p),
            "time": catalog._post_time(p),
            "thumb": p.get("thumbnail_url") or p.get("media_url") or "",
            "caption": p.get("caption") or "", "permalink": p.get("permalink"),
            "comments": p.get("comments_count"),
            "info": catalog.get_post_info(p.get("id")),
            "has_price": facts["has_price"],
            "reply_off": catalog.is_reply_off(p.get("id")),
        })
    return out


@router.post("/api/posts/{media_id}/reply")
def api_post_reply(media_id: str, body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    off = bool(body.get("off"))
    catalog.set_reply_off(media_id, off)
    brain.log_entry(f"Post {media_id} komment javobi: {'ochirildi' if off else 'yoqildi'} (mini ilova)")
    return {"reply_off": off}


@router.post("/api/posts/{media_id}/info")
def api_post_info(media_id: str, body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    return {"info": catalog.set_post_info(media_id, body)}


@router.get("/api/tasks")
def api_tasks(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    data = catalog.load()
    out = {"global": data.get("task", ""), "posts": []}
    if ig.is_configured():
        try:
            for p in _cached("hud_posts", 120, lambda: ig.get_recent_posts(30))[:15]:
                out["posts"].append({
                    "id": p.get("id"), "kind": analytics.kind_name(p), "time": catalog._post_time(p),
                    "caption": (p.get("caption") or "")[:90], "comments": p.get("comments_count"),
                    "task": catalog.get_post_info(p.get("id"))["task"],
                })
        except InstagramError as e:
            out["posts_error"] = _ig_error(e)
    return out


@router.post("/api/tasks")
def api_tasks_set(body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    media_id = body.get("media_id") or None
    catalog.set_task(str(media_id) if media_id else None, body.get("task", ""))
    return {"ok": True}


@router.post("/api/memory")
def api_memory_add(body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    try:
        return {"memory": catalog.add_memory(body.get("text", ""))}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/api/memory/{index}")
def api_memory_delete(index: int, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    try:
        catalog.delete_memory(index)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"memory": catalog.get_memory()}


# ---------- ombor ----------

@router.get("/api/stock")
def api_stock(x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    return {"stock": catalog.get_stock()}


@router.post("/api/stock")
def api_stock_add(body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    try:
        stock = catalog.save_stock_item(body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    brain.log_entry(f"Omborga qo'shildi: {body.get('name', '')} (mini ilova)")
    return {"stock": stock}


@router.post("/api/stock/{index}")
def api_stock_edit(index: int, body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    try:
        stock = catalog.save_stock_item(body, index)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"stock": stock}


@router.delete("/api/stock/{index}")
def api_stock_delete(index: int, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    try:
        return {"stock": catalog.delete_stock_item(index)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/shop")
def api_shop(body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    return {"shop": catalog.set_shop(body)}


# ---------- direkt yozishmalar ----------

@router.post("/api/inbox/mode")
async def api_inbox_mode(request: Request, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    chat = _chat()
    mode = str((await request.json()).get("mode", ""))
    if chat is None or mode not in ("approve", "auto", "off"):
        raise HTTPException(status_code=400, detail="Noto'g'ri rejim")
    chat.set_mode(mode)
    return {"status": chat.status()}


@router.post("/api/inbox/{key}")
def api_inbox_action(key: str, body: dict, x_init_data: str = Header(default="")):
    require_owner(x_init_data)
    chat = _chat()
    if chat is None:
        raise HTTPException(status_code=400, detail="Tizim o'chiq")
    try:
        if body.get("action") == "send":
            require_founder_ok(body)
            msg = chat.approve(key, (body.get("text") or "").strip() or None)
        elif body.get("action") == "skip":
            msg = chat.reject(key)
        else:
            raise HTTPException(status_code=400, detail="Noma'lum amal")
    except InstagramError as e:
        raise HTTPException(status_code=502, detail=_ig_error(e))
    return {"message": msg}
