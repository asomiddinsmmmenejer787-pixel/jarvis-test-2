"""
tests/test_youtube_comments_once.py (T-0021, Auditor tuzatishlari)
Haqiqiy youtube_api._request ustida, soxta HTTP bilan: comments.insert BIR marta yuboriladi
(timeout/503'da qayta urinmaydi, 50 birlik hisoblanadi), noaniq natijadan keyin takror yuborilmaydi,
approve() ikki marta bosilsa / parallel bo'lsa bitta yuboradi.
Ishga tushirish: python -m tests.test_youtube_comments_once
"""
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-ytc1-")
os.environ["YT_NO_DELAY"] = "1"
os.environ["YT_CLIENT_ID"] = "cid"
os.environ["YT_CLIENT_SECRET"] = "secret"

import requests  # noqa: E402
import youtube_api as yt  # noqa: E402
import youtube_comments as yc  # noqa: E402
from tests.test_instagram import check  # noqa: E402

CH = "UCmine"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Resp:
    def __init__(self, body, status=200):
        self._b, self.status_code = body, status

    def json(self):
        return self._b


class Server:
    """Soxta YouTube. insert_mode: ok | timeout_delivered | timeout_lost | 503_delivered | 503_lost."""
    def __init__(self, comments):
        self.comments = comments            # [(id, text)]
        self.mode = "ok"
        self.posts = []                     # qabul qilingan javoblar (parent ids)
        self.delay = 0
        self.lists = 0

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        params = params or {}
        if url.endswith("/commentThreads"):
            items = [{"id": cid, "snippet": {"videoId": "vid00000001", "totalReplyCount": 0,
                                             "topLevelComment": {"id": cid, "snippet": {
                                                 "videoId": "vid00000001", "authorDisplayName": "Ali",
                                                 "authorChannelId": {"value": "UCother"}, "textDisplay": t,
                                                 "publishedAt": NOW}}}} for cid, t in self.comments]
            return Resp({"items": items})
        if url.endswith("/videos"):
            return Resp({"items": [{"snippet": {"title": "Video", "description": "", "publishedAt": NOW}}]})
        if url.endswith("/comments") and method == "GET":
            self.lists += 1
            items = [{"snippet": {"authorChannelId": {"value": CH}}} for p in self.posts if p == params.get("parentId")]
            return Resp({"items": items})
        if url.endswith("/comments") and method == "POST":
            parent = json["snippet"]["parentId"]
            if self.delay:
                time.sleep(self.delay)
            m = self.mode
            if m.endswith("delivered") or m == "ok":
                self.posts.append(parent)
            if m.startswith("timeout"):
                raise requests.Timeout("t")
            if m.startswith("503"):
                return Resp({"error": {"message": "backend"}}, 503)
            return Resp({"id": "r1"})
        raise AssertionError(url)


class AI:
    def generate_json(self, system, message, temperature=0.9, **kw):
        return {"category": "positive", "confidence": 0.9, "reply": "Rahmat, xursand bo'ldik",
                "dm": "", "dm_answered": False, "topic": ""}


def setup(comments, mode="ok", resp_mode="on"):
    srv = Server(comments)
    srv.mode = mode
    requests.request = srv.request
    yt._update(refresh_token="rt", access_token="tok", access_exp=time.time() + 3000, channel_id=CH,
               quota={"day": yt._pacific_day(), "used": 0})
    yc.time.sleep = lambda s: None
    yt.time.sleep = lambda s: None
    r = yc.YouTubeCommentResponder(AI(), state_path=os.path.join(tempfile.mkdtemp(), "s.json"), default_mode=resp_mode)
    return srv, r


def main():
    for mode in ("timeout_delivered", "503_delivered", "timeout_lost", "503_lost"):
        srv, r = setup([("c1", "zo'r video")], mode=mode)
        used0 = yt.quota_used()
        ev = r.run_once(force=True)
        n_post = srv.posts.count("c1")
        check(len(ev) == 0 and r.state.done.get("c1") == "unknown", f"{mode}: noaniq deb belgilandi")
        check(n_post == (1 if mode.endswith("delivered") else 0), f"{mode}: YouTube'ga POST bir marta (qabul {n_post})")
        # POST urinishlari soni: kvota = 1 (o'qish) + 1 (video) + 50 (javob) bitta urinish
        check(yt.quota_used() - used0 == 52, f"{mode}: 50 birlik har holda hisoblandi (jami {yt.quota_used() - used0})")
        # keyingi tekshiruv: takror yuborilmaydi
        srv.mode = "ok"
        r.run_once(force=True)
        if mode.endswith("delivered"):
            check(srv.posts.count("c1") == 1, f"{mode}: keyingi tekshiruvda takror yo'q")
            check(r.state.done.get("c1") == "sent", f"{mode}: mavjud javob topilib 'sent' deb belgilandi")
        else:
            # javob yetib bormagan: tekshiruvdan keyin (comments.list) bitta yuboriladi, ikkitasi emas
            r.run_once(force=True)
            check(srv.posts.count("c1") == 1, f"{mode}: yetmagan javob keyin aniq bir marta yuboriladi")
            check(srv.lists >= 1, f"{mode}: yuborishdan oldin comments.list tekshiruvi bo'ldi")
        r.run_once(force=True)
        check(srv.posts.count("c1") == 1, f"{mode}: hech qachon 2 ta emas")

    # comments.list tekshiruvi ishlamasa: yubormaydi
    srv, r = setup([("c9", "zo'r")], mode="timeout_delivered")
    r.run_once(force=True)
    srv.mode = "ok"
    orig = srv.request

    def broken(method, url, **kw):
        if url.endswith("/comments") and method == "GET":
            return Resp({"error": {"message": "x"}}, 500)
        return orig(method, url, **kw)
    requests.request = broken
    yt.time.sleep = lambda s: None
    r.run_once(force=True)
    check(srv.posts.count("c9") == 1, "tekshirib bo'lmasa ham takror yuborilmaydi")

    # approve: ikki marta bosish
    srv, r = setup([("a1", "ahmoq ekansizlar")])
    r.run_once(force=True)
    check("a1" in r.state.pending, "navbatda")
    r.state.pending["a1"]["reply"] = "Fikringiz uchun rahmat, hurmat bilan"
    ok1, _ = r.approve("a1", founder_ok=True)
    ok2, m2 = r.approve("a1", founder_ok=True)
    check(ok1 and not ok2 and srv.posts.count("a1") == 1, "approve ikki marta bosilsa bitta javob")

    # approve: timeout, keyin qayta bosish
    srv, r = setup([("a2", "ahmoq ekansizlar")])
    r.run_once(force=True)
    r.state.pending["a2"]["reply"] = "Fikringiz uchun rahmat, hurmat bilan"
    srv.mode = "timeout_delivered"
    ok, msg = r.approve("a2", founder_ok=True)
    check(not ok and "noaniq" in msg and "a2" not in r.state.pending
          and r.state.done.get("a2") == "unknown", "approve timeout: 'noaniq' deb belgilandi, navbatdan chiqdi")
    srv.mode = "ok"
    ok, msg = r.approve("a2", founder_ok=True)
    check(not ok and srv.posts.count("a2") == 1, "approve qayta bosilsa takror yo'q (1 ta)")
    r.run_once(force=True)
    check(r.state.done.get("a2") == "sent" and srv.posts.count("a2") == 1, "a2: comments.list bilan 'sent' deb hal qilindi")
    srv, r = setup([("a3", "ahmoq ekansizlar")])
    r.run_once(force=True)
    r.state.pending["a3"]["reply"] = "Fikringiz uchun rahmat, hurmat bilan"
    srv.mode = "503_lost"
    ok, _ = r.approve("a3", founder_ok=True)
    srv.mode = "ok"
    ok2, _ = r.approve("a3", founder_ok=True)
    check(not ok and not ok2 and srv.posts.count("a3") == 0, "approve 503 (yetmagan): noaniq, avto yubormaydi")
    r.run_once(force=True)
    r.run_once(force=True)
    if "a3" in r.state.pending:
        r.state.pending["a3"]["reply"] = "Fikringiz uchun rahmat, hurmat bilan"
        ok3, _ = r.approve("a3", founder_ok=True)
        check(ok3 and srv.posts.count("a3") == 1, "a3: tekshiruvdan keyin Founder qayta tasdiqlaganda aynan bitta")

    # RACE (auditor): birinchi yuborish tugadi, state.mark'dan oldin ikkinchi so'rov keladi,
    # comments.list esa yangi javobni hali ko'rsatmaydi -> POST soni 1 qolishi shart
    srv, r = setup([("a5", "ahmoq ekansizlar")])
    r.run_once(force=True)
    r.state.pending["a5"]["reply"] = "Fikringiz uchun rahmat, hurmat bilan"
    orig_req = srv.request

    def lagging(method, url, params=None, json=None, headers=None, timeout=None):
        if url.endswith("/comments") and method == "GET":
            return Resp({"items": []})
        return orig_req(method, url, params=params, json=json, headers=headers, timeout=timeout)
    requests.request = lagging
    gate = threading.Event()
    orig_rec = yc.audit.record

    def slow_record(*a, **k):
        if k.get("action") == "sent_manual":
            gate.set()
            time.sleep(0.4)
        return orig_rec(*a, **k)
    yc.audit.record = slow_record
    try:
        res5 = []
        t1 = threading.Thread(target=lambda: res5.append(r.approve("a5", founder_ok=True)))
        t1.start()
        gate.wait(5)
        res5.append(r.approve("a5", founder_ok=True))
        t1.join()
    finally:
        yc.audit.record = orig_rec
    check(srv.posts.count("a5") == 1, "race: mark'dan oldingi ikkinchi so'rov -> POST 1 ta")
    check(sum(1 for ok, _ in res5 if ok) == 1, "race: aynan bitta so'rov ok=True")

    # approve: parallel
    srv, r = setup([("a4", "ahmoq ekansizlar")])
    r.run_once(force=True)
    r.state.pending["a4"]["reply"] = "Fikringiz uchun rahmat, hurmat bilan"
    srv.delay = 0.3
    res = []
    ts = [threading.Thread(target=lambda: res.append(r.approve("a4", founder_ok=True))) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    check(srv.posts.count("a4") == 1 and sum(1 for ok, _ in res if ok) == 1, "parallel 4 ta founder_ok: bitta yuborildi")

    # _request: comments.insert qayta urinmaydi, boshqa so'rovlar urinadi
    srv, r = setup([])
    srv.mode = "503_lost"
    calls = []
    orig = srv.request
    requests.request = lambda *a, **k: (calls.append(a[0]), orig(*a, **k))[1]
    try:
        yt.reply_to_comment("x", "salom")
    except yt.YouTubeError as e:
        check(e.unclear, "5xx: unclear=True")
    check(calls == ["POST"], "comments.insert: 1 ta so'rov (qayta urinish yo'q)")
    print("✅ YouTube komentlari: bir martalik yuborish, noaniq natija, approve qulfi")


if __name__ == "__main__":
    main()
