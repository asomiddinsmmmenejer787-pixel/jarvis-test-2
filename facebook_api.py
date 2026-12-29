"""
facebook_api.py
---------------
Facebook sahifa (Page) Graph API: sahifa postlari, komentlar, komentga javob, komentni yashirish,
Messenger yozishmalari va xabar yuborish.

Kerakli Meta ruxsatlari (Page access token): pages_show_list, pages_read_engagement,
pages_read_user_content, pages_manage_engagement, pages_messaging.

Muhit (Railway Variables):
  FACEBOOK_PAGE_TOKEN   sahifa tokeni (hech qachon logga/xatoga chiqmaydi)
  FACEBOOK_PAGE_ID      sahifa raqami (bo'lmasa token orqali /me dan olinadi)
  FACEBOOK_APP_SECRET   ixtiyoriy: appsecret_proof va webhook imzosini tekshirish uchun
  FB_API_VERSION        standart v23.0

Fayllar: DATA_DIR/facebook/ ichida (Instagram fayllariga tegmaydi).
"""

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time

import requests

import config

log = logging.getLogger("facebook_api")

API_VERSION = os.environ.get("FB_API_VERSION", "v23.0").strip() or "v23.0"
BASE = f"https://graph.facebook.com/{API_VERSION}"
TIMEOUT = 30

RATE_LIMIT_CODES = {4, 17, 32, 341, 368, 613}
TOKEN_CODES = {102, 190}                # token yaroqsiz / muddati o'tgan: odam aralashuvi kerak
PERMISSION_CODES = {10, 200}            # ruxsat yo'q (200-299 oralig'i ham)
# Messenger 24 soatlik oyna yopilgan
WINDOW_SUBCODES = {2018278, 2534022, 2018109}

POST_FIELDS = "id,message,created_time,permalink_url,comments.limit(0).summary(true)"
COMMENT_FIELDS = "id,message,created_time,from{id,name},parent{id,from{id}},can_comment,can_hide,is_hidden,attachment"
CONV_FIELDS = ("id,updated_time,participants,"
               "messages.limit(15){id,message,created_time,from{id,name},attachments,shares}")

_lock = threading.Lock()


class FacebookError(RuntimeError):
    """Facebook API xatosi.
    fatal: token yo'q/yaroqsiz, odam aralashuvisiz tuzalmaydi.
    rate_limited: limit to'lgan, keyinroq urinish kerak.
    window_closed: Messenger 24 soatlik oynasi yopilgan (xabar yuborib bo'lmaydi).
    permission: shu amalga ruxsat yo'q."""

    def __init__(self, message, fatal=False, code=None, rate_limited=False, window_closed=False,
                 permission=False):
        super().__init__(message)
        self.fatal = fatal
        self.code = code
        self.rate_limited = rate_limited
        self.window_closed = window_closed
        self.permission = permission


# ---------- sozlama ----------

def _dir():
    return os.path.join(config.DATA_DIR, "facebook")


def path(name):
    return os.path.join(_dir(), name)


def _token():
    return (os.environ.get("FACEBOOK_PAGE_TOKEN") or "").strip()


def _secret():
    return (os.environ.get("FACEBOOK_APP_SECRET") or "").strip()


def verify_token():
    """Webhook ulanishidagi tasdiq so'zi (Meta'da Founder o'zi o'ylab topadi)."""
    return (os.environ.get("FACEBOOK_VERIFY_TOKEN") or "").strip()


def is_configured():
    return bool(_token())


_page_cache = {"id": "", "name": ""}


def page_id():
    pid = (os.environ.get("FACEBOOK_PAGE_ID") or "").strip()
    if pid:
        return pid
    if not _page_cache["id"]:
        me = _request("GET", "me", params={"fields": "id,name"})
        _page_cache.update(id=str(me.get("id") or ""), name=str(me.get("name") or ""))
    return _page_cache["id"]


def reset_cache():
    _page_cache.update(id="", name="")


# ---------- so'rov ----------

def _proof(token):
    sec = _secret()
    if not sec:
        return ""
    return hmac.new(sec.encode(), token.encode(), hashlib.sha256).hexdigest()


def _error_from(body, status):
    err = (body or {}).get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return FacebookError(f"Facebook javobi tushunarsiz (HTTP {status})", code=status,
                             rate_limited=status == 429)
    code = err.get("code")
    sub = err.get("error_subcode")
    # xabar matni tokenni o'z ichiga olmaydi, lekin baribir kesamiz
    msg = str(err.get("message") or "Facebook xatosi")[:300]
    msg = re.sub(r"(access_token=)[^&\s]+", r"\1***", msg)
    window = sub in WINDOW_SUBCODES or "outside of allowed window" in msg.lower()
    fatal = code in TOKEN_CODES
    rate = code in RATE_LIMIT_CODES or (isinstance(code, int) and 80000 <= code <= 80014)
    perm = code in PERMISSION_CODES or (isinstance(code, int) and 200 <= code <= 299)
    if fatal:
        msg = "Facebook tokeni yaroqsiz yoki muddati o'tgan. Yangi sahifa tokeni kerak."
    return FacebookError(msg, fatal=fatal, code=code, rate_limited=rate, window_closed=window,
                         permission=perm and not window)


def _request(method, endpoint, params=None, data=None):
    if config.UYQU:
        raise FacebookError(config.UYQU_XABARI)
    token = _token()
    if not token:
        raise FacebookError("FACEBOOK_PAGE_TOKEN o'rnatilmagan", fatal=True)
    q = dict(params or {})
    q["access_token"] = token
    proof = _proof(token)
    if proof:
        q["appsecret_proof"] = proof
    url = f"{BASE}/{endpoint.lstrip('/')}"
    try:
        r = requests.request(method, url, params=q, data=data, timeout=TIMEOUT)
    except requests.RequestException as e:
        # istisno matnida URL (va token) bo'lishi mumkin: faqat turini yozamiz
        raise FacebookError(f"Facebook'ga ulanib bo'lmadi ({type(e).__name__})") from None
    try:
        body = r.json()
    except ValueError:
        body = None
    status = getattr(r, "status_code", 200)
    if status >= 400 or (isinstance(body, dict) and "error" in body):
        raise _error_from(body, status)
    return body if isinstance(body, dict) else {}


def _paged(endpoint, params, limit):
    """Sahifalab o'qiydi (paging.next). limit - jami elementlar soni."""
    out, params = [], dict(params or {})
    params.setdefault("limit", min(limit, 100))
    body = _request("GET", endpoint, params=params)
    while True:
        out.extend(body.get("data") or [])
        nxt = ((body.get("paging") or {}).get("cursors") or {}).get("after")
        if len(out) >= limit or not nxt or not (body.get("paging") or {}).get("next"):
            break
        params["after"] = nxt
        body = _request("GET", endpoint, params=params)
    return out[:limit]


# ---------- sahifa, postlar, komentlar ----------

def get_page():
    pid = page_id()
    return _request("GET", pid, params={"fields": "id,name,username,fan_count,link"})


def get_recent_posts(limit=10):
    """Sahifaning oxirgi postlari. Post lug'ati Instagram shakliga o'xshatiladi (id, caption, permalink,
    timestamp, comments_count), shunda catalog.post_facts ishlaydi."""
    rows = _paged(f"{page_id()}/posts", {"fields": POST_FIELDS}, limit)
    return [normalize_post(p) for p in rows]


def normalize_post(p):
    return {
        "id": str(p.get("id") or ""),
        "caption": p.get("message") or "",
        "permalink": p.get("permalink_url") or "",
        "timestamp": p.get("created_time") or "",
        "comments_count": int((((p.get("comments") or {}).get("summary")) or {}).get("total_count") or 0),
        "media_product_type": "FACEBOOK",
    }


def get_comments(post_id, limit=100):
    """Postdagi komentlar (javoblar bilan birga, eng yangi oxirida emas: Facebook 'stream' tartibi)."""
    rows = _paged(f"{post_id}/comments", {"fields": COMMENT_FIELDS, "filter": "stream",
                                          "order": "reverse_chronological"}, limit)
    return rows


def reply_to_comment(comment_id, text):
    return _request("POST", f"{comment_id}/comments", data={"message": text})


def hide_comment(comment_id, hidden=True):
    return _request("POST", comment_id, data={"is_hidden": "true" if hidden else "false"})


# ---------- Messenger ----------

def get_conversations(limit=25):
    return _paged(f"{page_id()}/conversations", {"fields": CONV_FIELDS, "platform": "messenger"}, limit)


def send_message(psid, text):
    """Messenger javobi. Faqat mijoz oxirgi 24 soat ichida yozgan bo'lsa ishlaydi (RESPONSE)."""
    res = _request("POST", f"{page_id()}/messages", data={
        "recipient": json.dumps({"id": str(psid)}),
        "messaging_type": "RESPONSE",
        "message": json.dumps({"text": text}, ensure_ascii=False),
    })
    record_sent(res, text)
    return res


# ----- Jarvis yuborgan xabarlar (egasi o'zi yozganini farqlash uchun) -----

def _norm(text):
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())[:200]


def _load_sent():
    try:
        with open(path("sent_messages.json"), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return {"ids": list(d.get("ids") or []), "texts": list(d.get("texts") or [])}
    except (OSError, ValueError):
        pass
    return {"ids": [], "texts": []}


def record_sent(res, text):
    with _lock:
        d = _load_sent()
        mid = str((res or {}).get("message_id") or "")
        if mid:
            d["ids"] = (d["ids"] + [mid])[-500:]
        if text:
            d["texts"] = (d["texts"] + [_norm(text)])[-500:]
        try:
            os.makedirs(_dir(), exist_ok=True)
            tmp = path("sent_messages.json") + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f)
            os.replace(tmp, path("sent_messages.json"))
        except OSError as e:
            log.warning("Yuborilgan xabarni saqlab bo'lmadi: %s", e)


def is_jarvis_message(m):
    d = _load_sent()
    if str(m.get("id") or "") in set(d["ids"]):
        return True
    text = (m.get("message") or "").strip()
    return bool(text) and _norm(text) in set(d["texts"])


# ---------- webhook ----------

def verify_signature(raw_body, header):
    """X-Hub-Signature-256 tekshiruvi. App secret yo'q bo'lsa False (imzosiz webhook qabul qilinmaydi)."""
    sec = _secret()
    if not sec or not header or not str(header).startswith("sha256="):
        return False
    expected = hmac.new(sec.encode(), raw_body or b"", hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(header)[7:])


def check_verify_challenge(mode, token, challenge):
    """GET /webhooks/facebook: Meta tasdiqlash so'rovi. To'g'ri bo'lsa challenge matnini qaytaradi, aks holda None."""
    want = verify_token()
    if mode == "subscribe" and want and token and hmac.compare_digest(str(token), want):
        return str(challenge or "")
    return None
