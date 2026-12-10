"""
tests/test_facebook.py
----------------------
Facebook sahifa: komentlarga javob, Messenger, webhook, HUD API (agency/facebook-page).
Tarmoq yo'q: requests.request soxta Facebook bilan almashtirilgan.

Ishga tushirish: python -m tests.test_facebook
"""

import hashlib
import hmac
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-fb-")
for k in ("INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_TOY_TOKEN", "FACEBOOK_COMMENT_MODE", "FACEBOOK_CHAT_MODE"):
    os.environ.pop(k, None)
os.environ["FACEBOOK_PAGE_TOKEN"] = "SECRET_PAGE_TOKEN_123"
os.environ["FACEBOOK_PAGE_ID"] = "PAGE1"
os.environ["FACEBOOK_APP_SECRET"] = "appsecret"
os.environ["FACEBOOK_VERIFY_TOKEN"] = "verify-me"
os.environ["REPLY_DELAY_MIN"] = os.environ["REPLY_DELAY_MAX"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402

import facebook_api as fb  # noqa: E402
import facebook_page as fp  # noqa: E402
import facebook_webhook  # noqa: E402
import webapp  # noqa: E402
import brain  # noqa: E402
from facebook_api import FacebookError  # noqa: E402

DATA = os.environ["DATA_DIR"]


def ts(hours_ago=0.0):
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S+0000")


def check(cond, label):
    assert cond, label
    print("  ✅", label)


class Resp:
    def __init__(self, body, status=200):
        self._b, self.status_code = body, status

    def json(self):
        return self._b


class FakeFacebook:
    def __init__(self):
        self.calls = []
        self.comments = []        # post P1 komentlari
        self.convs = []
        self.fail_send = None     # FacebookError javobi uchun body
        self.posts = [{"id": "PAGE1_P1", "message": "Yangi o'yinchoqlar keldi", "created_time": ts(3),
                       "permalink_url": "https://facebook.com/p1", "comments": {"summary": {"total_count": 9}}}]

    def request(self, method, url, params=None, data=None, timeout=None):
        path = url.split("/v23.0/")[1]
        self.calls.append((method, path, dict(params or {}), dict(data or {})))
        assert params and params.get("access_token") == "SECRET_PAGE_TOKEN_123"
        assert params.get("appsecret_proof")
        if method == "GET" and path == "PAGE1/posts":
            return Resp({"data": self.posts})
        if method == "GET" and path == "PAGE1_P1/comments":
            return Resp({"data": self.comments})
        if method == "GET" and path == "PAGE1/conversations":
            return Resp({"data": self.convs})
        if method == "POST" and path.endswith("/messages"):
            if self.fail_send:
                return Resp(self.fail_send, 400)
            return Resp({"message_id": "m_out_%d" % len(self.calls), "recipient_id": "x"})
        if method == "POST" and (path.endswith("/comments") or (data or {}).get("is_hidden")):
            return Resp({"id": path + "_reply", "success": True})
        if path == "190":
            return Resp({"error": {"message": "Invalid OAuth access_token=SECRET_PAGE_TOKEN_123", "code": 190}}, 400)
        return Resp({"error": {"message": "not found", "code": 100}}, 404)

    def sent(self, kind="comment"):
        out = []
        for m, p, _q, d in self.calls:
            if m != "POST":
                continue
            if kind == "comment" and p.endswith("/comments"):
                out.append((p, d["message"]))
            if kind == "message" and p.endswith("/messages"):
                out.append((p, d))
            if kind == "hide" and d.get("is_hidden"):
                out.append((p, d))
        return out


def comment(cid, text, user="u1", name="Ali", hours=1, parent=None, page=False):
    c = {"id": cid, "message": text, "created_time": ts(hours),
         "from": {"id": "PAGE1" if page else user, "name": "Sahifa" if page else name}, "can_comment": True}
    if parent:
        c["parent"] = {"id": parent[0], "from": {"id": parent[1]}}
    return c


class AI:
    """Komment matniga qarab tayyor javoblar. Messenger uchun system matnida 'Messenger' bor."""

    def __init__(self):
        self.msgs = 0

    def generate_json(self, system, message, temperature=0.9, **kw):
        if "Facebook Messenger'da" in system:
            self.msgs += 1
            return {"text": "Hozir aniq narxini aytolmayman, aniqlab yozamiz", "kind": "answer", "topic": "narx"}
        assert "Facebook sahifasi" in system and "Messenger'ga yozing" in system   # FB bloki ulangan
        text = message.split("<komment>")[1].split("</komment>")[0].lower()
        if "narx" in text:
            return {"category": "price", "confidence": 0.9, "reply": "Narxi 389 000 so'm, olib keling"}
        if "direkt" in text:
            return {"category": "question", "confidence": 0.9, "reply": "Direktga yozing, aniqlab aytamiz"}
        if "do'konda" in text:
            return {"category": "competitor", "confidence": 0.9, "reply": "Bizda kafolat bor."}
        if "suka" in text:
            return {"category": "positive", "confidence": 0.9, "reply": "Rahmat!"}
        if "spam" in text:
            return {"category": "spam", "confidence": 0.9, "reply": ""}
        return {"category": "positive", "confidence": 0.9, "reply": "Rahmat, kayfiyatimiz ko'tarildi 😊"}


def new_comments(mode, name):
    return fp.FacebookComments(AI(), state_path=os.path.join(DATA, "facebook", name + ".json"), default_mode=mode)


def test_api_errors_and_token():
    f = FakeFacebook()
    requests.request = f.request
    fb.reset_cache()
    try:
        fb._request("GET", "190")
        raise AssertionError("xato kutilgan edi")
    except FacebookError as e:
        check(e.fatal and "SECRET_PAGE_TOKEN" not in str(e), "190 xatosi fatal, token matnga chiqmadi")

    def boom(*a, **k):
        raise requests.RequestException("https://x?access_token=SECRET_PAGE_TOKEN_123 timeout")
    requests.request = boom
    try:
        fb._request("GET", "PAGE1/posts")
    except FacebookError as e:
        check("SECRET_PAGE_TOKEN" not in str(e) and not e.fatal, "tarmoq xatosi token'siz, fatal emas")
    err = fb._error_from({"error": {"message": "x", "code": 10, "error_subcode": 2018278}}, 400)
    check(err.window_closed and not err.permission, "2018278: 24 soatlik oyna yopilgan deb tanildi")
    check(fb._error_from({"error": {"message": "x", "code": 4}}, 400).rate_limited, "kod 4: limit")
    requests.request = f.request


def test_comments_modes():
    f = FakeFacebook()
    requests.request = f.request
    f.comments = [comment("c1", "Zo'r o'yinchoq"), comment("c2", "Narxi qancha?", user="u2")]

    # 1. yangi tizim standart rejimi: test (hech narsa yubormaydi)
    r = new_comments(None, "c_default")
    check(r.mode == "test", "standart rejim test")
    ev = r.run_once()
    check(sorted(e["type"] for e in ev) == ["test", "test"] and not f.sent(), "test rejimi: hech narsa yuborilmadi")
    # restartdan keyin ham test (avto'ga o'tib ketmaydi)
    check(new_comments(None, "c_default").mode == "test", "qayta yuklashda rejim saqlandi")

    # 2. on rejimi
    f.calls.clear()
    r = new_comments("on", "c_on")
    ev = r.run_once()
    sent = dict(f.sent())
    check(set(sent) == {"c1/comments", "c2/comments"}, "ikkala komentga javob yuborildi")
    check("389" not in sent["c2/comments"] and "so'm" not in sent["c2/comments"], "komentda narx yo'q")
    check("Messenger" in sent["c2/comments"], "narx so'ragan Messenger'ga yo'naltirildi")
    # xuddi shu komentlar qayta javob olmaydi
    f.calls.clear()
    r.run_once(force=True)
    check(not f.sent(), "ikkinchi tekshiruvda takror javob yo'q")

    # 3. 'direkt' so'zi Facebook'da Messenger bilan almashtiriladi
    f.calls.clear()
    f.comments = [comment("c3", "direkt bormi?", user="u3")]
    r.run_once(force=True)
    s = dict(f.sent())
    check("irekt" not in s["c3/comments"] and "Messenger" in s["c3/comments"], "'direkt' o'rniga Messenger")


def test_comments_held_and_filters():
    f = FakeFacebook()
    requests.request = f.request
    f.comments = [
        comment("h1", "Bizning do'konda arzonroq", user="u1"),          # raqobatchi
        comment("h2", "suka nima bu", user="u2"),                       # so'kinish
        comment("o1", "Mening komentim", page=True),                    # o'z komentimiz
        comment("a1", "Savolim bor", user="u4"),                        # sahifa javob yozgan
        comment("a1r", "Javob", page=True, parent=("a1", "u4")),
        comment("t1", "Men ham shunday deb o'ylayman", user="u5", parent=("x9", "u7")),  # boshqa odam tredi
        comment("old", "Rahmat", user="u6", hours=60),                  # eski
        comment("sp", "spam link", user="u8"),                          # spam
        comment("pic", "", user="u9"),                                  # faqat rasm
    ]
    r = new_comments("on", "c_held")
    ev = r.run_once()
    types = {e["cid"]: e["type"] for e in ev}
    check(types == {"h1": "approval", "h2": "approval"}, "raqobatchi va so'kinish egasiga qoldi: %s" % types)
    check(not f.sent(), "ruxsatsiz hech narsa yuborilmadi (o'z, javob berilgan, tred, eski, spam, rasm o'tkazildi)")
    check(len(r.get_pending()) == 2, "ikkita komment ruxsat kutmoqda")

    # tasdiqlash
    check("narx yozilmaydi" in r.approve("h1", "Narxi 100 000 so'm"), "qo'lda yozilgan narx ham komentga o'tmaydi")
    check(not f.sent(), "narxli matn yuborilmadi")
    msg = r.approve("h1", "Fikringiz uchun rahmat, Messenger'ga yozing")
    check(f.sent() == [("h1/comments", "Fikringiz uchun rahmat, Messenger'ga yozing")], "egasi tasdiqlagach yuborildi")
    check("allaqachon" in r.approve("h1"), "ikki marta yuborilmaydi")
    r.hide("h2")
    check(f.sent("hide") and f.sent("hide")[0][0] == "h2", "yashirish is_hidden bilan")
    check(r.get_pending() == [], "kutayotganlar qolmadi")


def test_comments_limits_and_errors():
    f = FakeFacebook()
    requests.request = f.request
    f.comments = [comment("l%d" % i, "Rahmat", user="u%d" % i) for i in range(5)]
    r = new_comments("on", "c_lim")
    r.state.day_limit = 2
    r.run_once()
    check(len(f.sent()) == 2, "kunlik limit (2) oshmadi")

    f2 = FakeFacebook()
    requests.request = f2.request
    f2.comments = [comment("e1", "Rahmat")]
    r2 = new_comments("on", "c_err")
    orig = f2.request

    def rate(method, url, **kw):
        if method == "POST":
            return Resp({"error": {"message": "limit", "code": 4}}, 400)
        return orig(method, url, **kw)
    requests.request = rate
    r2.run_once()
    check(r2.status()["paused"], "limit xatosida 15 daqiqaga to'xtadi (tizim yiqilmadi)")
    requests.request = orig
    # token yaroqsiz -> fatal ko'tariladi
    r3 = new_comments("on", "c_fatal")

    def dead(method, url, **kw):
        return Resp({"error": {"message": "expired", "code": 190}}, 400)
    requests.request = dead
    try:
        r3.run_once()
        raise AssertionError("fatal kutilgan edi")
    except FacebookError as e:
        check(e.fatal, "yaroqsiz token fatal xato beradi (egasiga ogohlantirish uchun)")
    requests.request = orig
    # off rejimi
    r4 = new_comments("off", "c_off")
    f.calls.clear()
    check(r4.run_once() == [] and not f.calls, "off: Facebook'ga so'rov ham ketmaydi")


def conv(mid, text, who="U1", hours=0.2, extra=None):
    msgs = [{"id": mid, "message": text, "created_time": ts(hours), "from": {"id": who, "name": "Mijoz " + who}}]
    msgs += extra or []
    return {"id": "t_" + who, "messages": {"data": msgs}}


def new_chat(mode, name):
    path = os.path.join(DATA, "facebook", name + ".json")
    if os.path.exists(path):
        os.remove(path)
    os.environ["FACEBOOK_CHAT_MODE"] = mode
    c = fp.MessengerChat(AI(), state_path=path)
    os.environ.pop("FACEBOOK_CHAT_MODE")
    c.s["since"] = 0.001      # test: eski xabarlar ham "tizim yoqilgandan keyin" hisoblansin
    return c


def test_messenger():
    f = FakeFacebook()
    requests.request = f.request

    # 1. test rejimi
    f.convs = [conv("mid1", "Salom narxi qancha?")]
    c = new_chat("test", "m_test")
    check(c.mode == "test", "Messenger standart/env rejimi test")
    ev = c.run_once()
    check([e["type"] for e in ev] == ["chat_test"] and not f.sent("message"), "test: yuborilmadi, faqat ko'rsatildi")
    check(fp.MessengerChat(AI(), state_path=c.path).mode == "test", "test rejimi qayta yuklashda saqlanadi (avto'ga o'tmaydi)")
    check(c.run_once() == [], "test'da ko'rilgan xabar takrorlanmaydi")

    # 2. auto: narx so'ragan 24 soat ichida -> RESPONSE bilan yuboriladi
    c = new_chat("auto", "m_auto")
    f.calls.clear()
    ev = c.run_once()
    out = f.sent("message")
    check(len(out) == 1 and out[0][1]["messaging_type"] == "RESPONSE", "Messenger javobi RESPONSE turi bilan yuborildi")
    check(json.loads(out[0][1]["recipient"]) == {"id": "U1"}, "to'g'ri mijozga (PSID)")
    check(ev[0]["type"] == "chat_sent", "voqea chat_sent")
    f.calls.clear()
    c.run_once()
    check(not f.sent("message"), "bir xabarga ikki marta javob yo'q")

    # 3. 24 soatdan oshgan xabarga javob yozilmaydi
    f.convs = [conv("mid2", "narxi qancha?", who="U2", hours=25)]
    c = new_chat("auto", "m_old")
    f.calls.clear()
    c.run_once()
    check(not f.sent("message"), "24 soatlik oynadan tashqari xabarga yozilmadi")

    # 4. narx so'ramagan xabar (egasining narx-faqat qoidasi) o'tkaziladi
    f.convs = [conv("mid3", "Rahmat katta", who="U3")]
    c = new_chat("auto", "m_noprice")
    c.run_once()
    check(not f.sent("message"), "narx so'ralmagan xabarga yozilmadi (Instagram'dagi qoida)")

    # 5. so'kinish -> egasiga, yuborilmaydi
    f.convs = [conv("mid4", "narxi qancha ahmoq", who="U4")]
    c = new_chat("auto", "m_prof")
    ev = c.run_once()
    check([e["type"] for e in ev] == ["chat_approval"] and not f.sent("message"), "so'kinish: egasiga, yuborilmadi")

    # 6. approve rejimi + tasdiq + oyna
    f.convs = [conv("mid5", "narxi qancha?", who="U5")]
    c = new_chat("approve", "m_appr")
    ev = c.run_once()
    key = ev[0]["key"]
    check(ev[0]["type"] == "chat_approval" and not f.sent("message"), "approve rejimida tasdiq kutadi")
    f.calls.clear()
    out = c.approve(key)
    check("Messenger'ga yuborildi" in out and len(f.sent("message")) == 1, "tasdiqlangach Messenger'ga bir marta yuborildi")
    check(not c.get_pending(), "tasdiqdan keyin kutayotgan qolmadi")
    c2 = new_chat("approve", "m_appr2")
    key = c2.run_once()[0]["key"]
    c2.s["pending"][key]["created"] = 1000            # 24 soatdan oshgan
    f.calls.clear()
    check("24 soatlik" in c2.approve(key) and not f.sent("message"), "oyna yopilgach tasdiq ham yubormaydi")

    # 7. Facebook oyna xatosi: yiqilmaydi, chat_error
    f.convs = [conv("mid6", "narxi qancha?", who="U6")]
    f.fail_send = {"error": {"message": "(#10) outside of allowed window", "code": 10, "error_subcode": 2018278}}
    c = new_chat("auto", "m_win")
    ev = c.run_once()
    check(ev[0]["type"] == "chat_error" and "24 soatlik" in ev[0]["error"], "oyna xatosi chat_error, qayta urinmaydi")
    f.fail_send = None

    # 8. egasi o'zi yozgan suhbatga aralashmaydi
    owner_msg = {"id": "mo", "message": "Men o'zim yozaman", "created_time": ts(0.1), "from": {"id": "PAGE1", "name": "S"}}
    mine = conv("mid7", "narxi qancha?", who="U7", hours=0.3)
    mine["messages"]["data"].append(owner_msg)
    mine["messages"]["data"].append({"id": "mid8", "message": "narxi qancha?", "created_time": ts(0.05),
                                     "from": {"id": "U7", "name": "Mijoz U7"}})
    f.convs = [mine]
    c = new_chat("auto", "m_human")
    c.s["human_since"] = 0.001
    f.calls.clear()
    c.run_once()
    check(not f.sent("message"), "egasi yozgan suhbatda Jarvis jim")

    # 9. off
    c = new_chat("off", "m_off")
    f.calls.clear()
    check(c.run_once() == [] and not f.calls, "off: so'rov ham ketmaydi")
    c.set_mode("on")
    check(c.mode == "auto", "on = auto")


def test_webhook():
    check(fb.check_verify_challenge("subscribe", "verify-me", "123") == "123", "to'g'ri verify token: challenge qaytdi")
    check(fb.check_verify_challenge("subscribe", "xato", "123") is None, "noto'g'ri token rad etildi")
    check(fb.check_verify_challenge("subscribe", "", "1") is None, "bo'sh token rad etildi")
    body = b'{"object":"page","entry":[]}'
    sig = "sha256=" + hmac.new(b"appsecret", body, hashlib.sha256).hexdigest()
    check(fb.verify_signature(body, sig), "to'g'ri imzo")
    check(not fb.verify_signature(body, "sha256=00"), "noto'g'ri imzo rad")
    check(not fb.verify_signature(body, None), "imzosiz rad")

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(facebook_webhook.router)
    c = TestClient(app)
    r = c.get("/webhooks/facebook", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "777"})
    check(r.status_code == 200 and r.text == "777", "GET tasdiqlash: challenge")
    check(c.get("/webhooks/facebook", params={"hub.mode": "subscribe", "hub.verify_token": "x", "hub.challenge": "1"}).status_code == 403,
          "GET noto'g'ri token: 403")
    fp.wake.clear()
    check(c.post("/webhooks/facebook", content=body, headers={"x-hub-signature-256": "sha256=bad"}).status_code == 403
          and not fp.wake.is_set(), "POST imzosiz/noto'g'ri: 403, uyg'otmadi")
    check(c.post("/webhooks/facebook", content=body, headers={"x-hub-signature-256": sig}).status_code == 200
          and fp.wake.is_set(), "POST to'g'ri imzo: fon sikli uyg'ondi")
    fp.wake.clear()
    os.environ["FACEBOOK_APP_SECRET"] = ""
    check(not fb.verify_signature(body, sig), "app secret bo'lmasa webhook POST qabul qilinmaydi")
    os.environ["FACEBOOK_APP_SECRET"] = "appsecret"


def test_hud_api():
    f = FakeFacebook()
    requests.request = f.request
    f.comments = [comment("h1", "Bizning do'konda arzonroq")]
    comments = new_comments("on", "hud_c")
    comments.run_once()
    chat = new_chat("approve", "hud_m")
    webapp.set_facebook(comments, chat)
    webapp.require_owner = lambda init: {"id": 1}
    import asyncio

    class Req:
        def __init__(self, body):
            self._b = body

        async def json(self):
            return self._b

    st = webapp.api_facebook("x")
    check(st["enabled"] and st["configured"] and st["comments"]["status"]["mode"] == "on"
          and len(st["comments"]["pending"]) == 1, "GET /api/facebook: holat va kutayotganlar")
    r = asyncio.run(webapp.api_facebook_mode(Req({"mode": "test"}), "x"))
    check(r["status"]["mode"] == "test", "HUD: komment rejimi test")
    try:
        asyncio.run(webapp.api_facebook_mode(Req({"mode": "zzz"}), "x"))
        raise AssertionError
    except webapp.HTTPException as e:
        check(e.status_code == 400, "noto'g'ri rejim 400")
    r = asyncio.run(webapp.api_facebook_chat_mode(Req({"mode": "on"}), "x"))
    check(r["status"]["mode"] == "auto", "HUD: Messenger on = auto")
    asyncio.run(webapp.api_facebook_mode(Req({"mode": "on"}), "x"))

    # Founder 'ha'si: agentlik yo'li require_founder_ok bilan yopiq
    def gate(body):
        if body.get("founder_ok") is not True:
            raise webapp.HTTPException(status_code=403, detail="founder_ok")
    webapp.require_founder_ok = gate
    try:
        try:
            webapp.api_facebook_comment_action("h1", {"action": "send", "text": "Rahmat"}, "x")
            raise AssertionError("yuborilmasligi kerak edi")
        except webapp.HTTPException as e:
            check(e.status_code == 403 and not f.sent(), "founder_ok'siz ruxsat kutayotgan komment yuborilmadi")
        out = webapp.api_facebook_comment_action("h1", {"action": "send", "text": "Rahmat", "founder_ok": True}, "x")
        check("yuborildi" in out["message"] and f.sent() == [("h1/comments", "Rahmat")], "founder_ok bilan yuborildi")
    finally:
        del webapp.require_founder_ok
    out = webapp.api_facebook_comment_action("nope", {"action": "skip"}, "x")
    check("allaqachon" in out["message"], "noma'lum komment xavfsiz javob")
    out = webapp.api_facebook_chat_action("nope", {"action": "skip"}, "x")
    check("allaqachon" in out["message"], "Messenger: noma'lum kalit xavfsiz")
    webapp.set_facebook(None, None)
    check(webapp.api_facebook("x") == {"enabled": False}, "tizim o'chiq bo'lsa enabled=False")


def test_no_instagram_leak():
    # Facebook fayllari alohida papkada, Instagram fayllariga tegilmagan
    check(os.path.isdir(os.path.join(DATA, "facebook")), "Facebook holati DATA_DIR/facebook ichida")
    check(not os.path.exists(os.path.join(DATA, "auto_reply_state.json")), "Instagram holat fayli yaratilmadi")
    prompt = fp.facebook_comment_prompt()
    check("Instagram sahifasi" not in prompt and "Facebook sahifasi" in prompt, "prompt Facebook uchun")


if __name__ == "__main__":
    test_api_errors_and_token()
    test_comments_modes()
    test_comments_held_and_filters()
    test_comments_limits_and_errors()
    test_messenger()
    test_webhook()
    test_hud_api()
    test_no_instagram_leak()
    print("✅ Facebook testlari o'tdi")
