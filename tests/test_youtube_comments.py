"""
tests/test_youtube_comments.py (T-0021)
YouTube komentlariga avto-javob: kvota, ruxsat navbati, founder_ok, narx yo'qligi, rejimlar.
Haqiqiy YouTube/Gemini kerak emas. Ishga tushirish: python -m tests.test_youtube_comments
"""
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-ytc-")
os.environ["YT_NO_DELAY"] = "1"
os.environ["YT_CLIENT_ID"] = "cid"
os.environ["YT_CLIENT_SECRET"] = "secret"

import youtube_api as yt  # noqa: E402
import youtube_comments as yc  # noqa: E402
import brain  # noqa: E402
import catalog  # noqa: E402
from tests.test_instagram import check  # noqa: E402

CH = "UCmine"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeAI:
    def __init__(self):
        self.out = {}
        self.calls = []

    def generate_json(self, system, message, temperature=0.9, **kw):
        self.calls.append((system, message))
        text = message.split("<komment>")[-1].split("</komment>")[0]
        return self.out.get(text) or {"category": "positive", "confidence": 0.9, "reply": "Rahmat, xursand bo'ldik",
                                      "dm": "", "dm_answered": False, "topic": "maqtov"}


def thread(cid, text, author="Ali", vid="vid00000001", mine=False, replied=False):
    return {"id": cid, "video_id": vid, "username": author, "author_channel": CH if mine else "UCother",
            "text": text, "timestamp": NOW, "reply_count": 0, "replied_by_us": replied}


class Env:
    """youtube_api ni soxta qiladi: kvota hisobi haqiqiy, tarmoq soxta."""
    def __init__(self, threads):
        self.threads = threads
        self.sent = []
        self.listed = 0
        yt._update(refresh_token="rt", channel_id=CH, quota={"day": yt._pacific_day(), "used": 0})
        yt.list_comment_threads = self.list_threads
        yt.reply_to_comment = self.reply
        yt.has_our_reply = self.has_reply
        yt.get_video = lambda vid: {"snippet": {"title": "Rolikli krossovka", "description": "", "publishedAt": NOW}}

    def list_threads(self, channel, n=50):
        yt._spend("commentThreads.list")
        self.listed += 1
        return list(self.threads)

    def has_reply(self, parent, channel):
        yt._spend("comments.list")
        return any(p == parent for p, _ in self.sent)

    def reply(self, parent, text):
        yt._spend("comments.insert")
        self.sent.append((parent, text))
        return True


def new(threads, mode="on", ai=None):
    env = Env(threads)
    r = yc.YouTubeCommentResponder(ai or FakeAI(), state_path=os.path.join(tempfile.mkdtemp(), "s.json"),
                                   default_mode=mode)
    return env, r


def main():
    # 1. standart rejim OFF, off rejimda hech narsa o'qilmaydi
    r0 = yc.YouTubeCommentResponder(FakeAI(), state_path=os.path.join(tempfile.mkdtemp(), "s.json"))
    check(r0.mode == "off", "standart rejim off")
    env, r = new([thread("c1", "zo'r video")], mode="off")
    check(r.run_once(force=True) == [] and env.listed == 0 and not env.sent, "off: o'qimaydi ham, yozmaydi ham")

    # 2. oddiy komentga javob yuboriladi; o'zimizning komment va javob berilgani o'tkaziladi
    env, r = new([thread("c1", "zo'r video"), thread("c2", "men", mine=True), thread("c3", "x", replied=True)])
    ev = r.run_once(force=True)
    check([e["type"] for e in ev] == ["sent"] and len(env.sent) == 1 and env.sent[0][0] == "c1", "oddiy komentga javob")
    check(r.run_once(force=True) == [] and len(env.sent) == 1, "bir komentga ikki marta javob yozilmaydi")

    # 3. test rejimi: yozmaydi
    env, r = new([thread("c1", "zo'r video")], mode="test")
    ev = r.run_once(force=True)
    check(ev and ev[0]["type"] == "test" and not env.sent, "test rejimi: yuborilmaydi")
    r.set_mode("on")
    check([e["type"] for e in r.run_once(force=True)] == ["sent"], "test -> on: endi yuboriladi")

    # 4. raqobatchi / so'kinish -> navbat, yuborilmaydi
    ai = FakeAI()
    ai.out["bizdan arzon, kiring boshqa do'konga"] = {"category": "competitor", "confidence": 0.9,
                                                      "reply": "Bizga ishonganingiz uchun rahmat", "dm": "", "topic": ""}
    env, r = new([thread("k1", "bizdan arzon, kiring boshqa do'konga"), thread("k2", "ahmoq do'kon ekansizlar")], ai=ai)
    ev = r.run_once(force=True)
    check(sorted(e["type"] for e in ev) == ["approval", "approval"] and not env.sent, "raqobatchi va so'kinish yuborilmaydi")
    check(len(r.get_pending()) == 2, "navbatda 2 ta")

    # 5. founder_ok: busiz yuborilmaydi
    ok, msg = r.approve("k1")
    check(not ok and not env.sent, "founder_ok yo'q: yuborilmaydi")
    ok, msg = r.approve("k1", founder_ok="true")
    check(not ok and not env.sent, "founder_ok faqat True (matn 'true' emas)")
    ok, msg = r.approve("k1", founder_ok=True)
    check(ok and env.sent[-1][0] == "k1" and len(r.get_pending()) == 1, "founder_ok bilan yuboriladi")
    ok, _ = r.approve("k2", text="Narxi 150 000 so'm", founder_ok=True)
    check(not ok and len(env.sent) == 1, "Founder matnida ham narx bo'lsa yuborilmaydi")
    ok, _ = r.reject("k2")
    check(ok and not r.get_pending(), "skip: javobsiz qoldiriladi")

    # 6. narx yo'qligi: AI narx yozsa ham chiqmaydi
    ai = FakeAI()
    ai.out["narxi qancha?"] = {"category": "price", "confidence": 0.95, "reply": "Narxi 389 000 so'm, direktga yozdik",
                               "dm": "narxi 389 000", "dm_answered": True, "topic": "narx"}
    ai.out["necha pul"] = {"category": "price", "confidence": 0.95, "reply": "Atigi 250 ming so'm turadi",
                           "dm": "", "topic": "narx"}
    env, r = new([thread("p1", "narxi qancha?"), thread("p2", "necha pul")], ai=ai)
    r.run_once(force=True)
    check(len(env.sent) == 2, "narx so'rovlariga javob ketdi")
    for _, text in env.sent:
        check(not yc.has_price(text) and not yc.DIRECT_RE.search(text), f"javobda narx/direkt yo'q: {text}")
    for bad in ("389 000 so'm", "250 ming so'm", "narxi 5000", "15% chegirma", "$20", "bor, 100 000"):
        check(yc.has_price(bad), f"has_price ushlaydi: {bad}")
    for good in ("Rahmat, 5 yosh bolalarga mos", "10 ta rangda bor"):
        check(not yc.has_price(good), f"has_price adashmaydi: {good}")

    # 7. OMBOR narxi bor post: baribir komentga yozilmaydi
    catalog.set_post_info("vid00000001", {"title": "Krossovka", "price": "389 000 so'm", "info": "", "task": ""})
    ai = FakeAI()
    ai.out["qancha turadi"] = {"category": "price", "confidence": 0.9, "reply": "389 000 so'm turadi", "dm": "", "topic": ""}
    env, r = new([thread("o1", "qancha turadi")], ai=ai)
    r.run_once(force=True)
    check(env.sent and "389" not in env.sent[0][1] and not yc.has_price(env.sent[0][1]), "OMBOR narxi komentga chiqmaydi")
    check("389 000" in ai.calls[0][1], "OMBOR faktlari AI'ga berildi (qayta ishlatilgan)")
    check("YOUTUBE QOIDALARI" in ai.calls[0][0], "prompt YouTube qoidalarini o'z ichiga oladi")

    # 8. kvota: reserve chegarasida to'xtaydi, kuniga hisoblanadi
    os.environ["YT_QUOTA_RESERVE"] = "1000"
    env, r = new([thread(f"q{i}", f"komment {i}") for i in range(5)])
    yt._update(quota={"day": yt._pacific_day(), "used": yt.DAILY_QUOTA - 1000 - 50 * 2 - 1})  # 1 birlik o'qishga, 2 ta javobga joy
    ev = r.run_once(force=True)
    check(len(env.sent) == 2, f"kvota chegarasida to'xtadi (yuborildi {len(env.sent)})")
    check(r.status()["quota_stopped"] and yt.quota_used() <= yt.DAILY_QUOTA - 1000 + 1, "kvota hisoblagichi chegaradan oshmadi")
    n = env.listed
    check(r.run_once(force=True) == [] and env.listed == n, "to'xtagach shu kuni qayta o'qimaydi")
    check(r.status()["replies_left_by_quota"] == 0, "status: qolgan javob 0")
    # keyingi kun (Tinch okeani) to'xtash bekor
    r.state.flags["quota_stop"] = "2000-01-01"
    check(not r.quota_blocked(), "yangi kuni to'xtash bekor bo'ladi")
    # Founder navbatini ham kvota to'sadi
    yt._update(quota={"day": yt._pacific_day(), "used": yt.DAILY_QUOTA})
    r.state.pending["z"] = {"cid": "z", "reply": "Rahmat", "text": "t", "category": "negative"}
    ok, msg = r.approve("z", founder_ok=True)
    check(not ok and "kvota" in msg.lower(), "kvota tugasa founder_ok bilan ham yuborilmaydi")
    check(yt.can_spend("comments.insert", 0) is False and yt.COST["comments.insert"] == 50, "javob = 50 birlik")
    check(yt.DAILY_QUOTA == 10000, "kunlik kvota 10 000")

    # 9. tekshirish oralig'i 3-5 daqiqa: tez-tez chaqirilsa o'qimaydi
    check((yc.POLL_MIN, yc.POLL_MAX) == (180, 300), "oraliq 3-5 daqiqa")
    env, r = new([thread("t1", "salom")])
    r.run_once()
    n = env.listed
    r.run_once()
    check(env.listed == n == 1, "oraliqdan oldin qayta o'qimaydi")

    # 10. kunlik javob limiti
    env, r = new([thread(f"d{i}", f"fikr {i}") for i in range(6)])
    r.set_day_limit(10)
    r.state.day_limit = 2
    r.run_once(force=True)
    check(len(env.sent) == 2, "kunlik limitda to'xtaydi")

    # 11. kanal ulanmagan bo'lsa hech narsa qilmaydi
    env, r = new([thread("n1", "salom")])
    yt._update(refresh_token=None)
    check(r.run_once(force=True) == [] and env.listed == 0, "ulanmagan: o'qimaydi")

    # 12. HUD API: founder_ok shart
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import webapp
    webapp.require_owner = lambda init: {"id": 1}
    env, r = new([thread("h1", "ahmoq ekansizlar")])
    r.run_once(force=True)
    webapp.set_youtube(r)
    app = FastAPI()
    app.include_router(webapp.router)
    c = TestClient(app)
    check(c.get("/api/youtube/comments").json()["pending"][0]["cid"] == "h1", "API: navbat ko'rinadi")
    check(c.post("/api/youtube/comments/h1", json={"action": "send"}).status_code == 403, "API: founder_ok'siz 403")
    check(not env.sent, "API: yuborilmadi")
    check(c.post("/api/youtube/comments/mode", json={"mode": "test"}).json()["status"]["mode"] == "test", "API: rejim")
    check(c.post("/api/youtube/comments/mode", json={"mode": "x"}).status_code == 400, "API: noto'g'ri rejim 400")
    yt._update(refresh_token="rt")
    r.state.pending["h1"]["reply"] = "Fikringiz uchun rahmat, hurmat bilan"
    res = c.post("/api/youtube/comments/h1", json={"action": "send", "founder_ok": True}).json()
    check(res["ok"] and env.sent and env.sent[0][0] == "h1", "API: founder_ok bilan yuborildi")
    print("✅ YouTube komentlari: rejim, kvota, navbat, founder_ok, narx yo'q")


if __name__ == "__main__":
    main()
