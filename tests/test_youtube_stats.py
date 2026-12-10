"""
tests/test_youtube_stats.py
---------------------------
YouTube statistikasi (youtube_stats.py + /api/youtube/*). Haqiqiy YouTube kerak emas: soxta server.

Ishga tushirish:
    python -m tests.test_youtube_stats
"""

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-ytstats-")
os.environ.pop("YOUTUBE_API_KEY", None)
os.environ.pop("YT_COMPETITORS", None)
os.environ["YT_DAILY_QUOTA"] = "10000"

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import audit  # noqa: E402
import webapp  # noqa: E402
import youtube_api as yt  # noqa: E402
import youtube_stats as ys  # noqa: E402
from tests.test_webapp import BOT_TOKEN, OWNER, sign  # noqa: E402


def check(cond, label):
    assert cond, label
    print("  ✅", label)


NOW = datetime.now(timezone.utc)


def ago(days):
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


UC_OWN = "UC" + "a" * 22
UC_RIV = "UC" + "b" * 22
UC_NEW = "UC" + "c" * 22
VIDS = {
    UC_OWN: [("v1", "Rolikli krossovka sharhi", 3, ["rolik", "krossovka"], 9000),
             ("v2", "Rolikli krossovka tanlash", 10, ["rolik"], 6000),
             ("v3", "Samokat sinovi", 20, ["samokat"], 300),
             ("v4", "Eski video", 200, [], 50)],
    UC_NEW: [("n1", "Yangi kanal videosi", 2, [], 10)],
    UC_RIV: [("r1", "Raqib o'yinchoq", 5, ["o'yinchoq"], 70000)],
}
calls = []


class Resp:
    def __init__(self, body, status=200):
        self._b, self.status_code = body, status

    def json(self):
        return self._b


def fake_request(method, url, params=None, json=None, headers=None, timeout=None):
    params = params or {}
    calls.append((url.rsplit("/", 1)[-1], dict(params)))
    if url.endswith("/channels"):
        cid = params.get("id") or (UC_RIV if params.get("forHandle") == "@raqib" else None)
        if cid not in VIDS:
            return Resp({"items": []})
        return Resp({"items": [{"id": cid, "snippet": {"title": "Kanal " + cid[2:4], "customUrl": "@k"},
                                "statistics": {"subscriberCount": "1500", "viewCount": "99999", "videoCount": "4"},
                                "contentDetails": {"relatedPlaylists": {"uploads": "UU" + cid[2:]}}}]})
    if url.endswith("/playlistItems"):
        cid = "UC" + params["playlistId"][2:]
        return Resp({"items": [{"contentDetails": {"videoId": v[0]}} for v in VIDS[cid]]})
    if url.endswith("/videos"):
        ids = params["id"].split(",")
        out = []
        for lst in VIDS.values():
            for v in lst:
                if v[0] in ids:
                    out.append({"id": v[0], "snippet": {"title": v[1], "publishedAt": ago(v[2]), "tags": v[3]},
                                "statistics": {"viewCount": str(v[4]), "likeCount": "5", "commentCount": "1"},
                                "contentDetails": {"duration": "PT30S"}})
        return Resp({"items": out})
    raise AssertionError("kutilmagan so'rov: " + url)


yt.requests.request = fake_request
yt.time.sleep = lambda s: None


REAL_DEFAULTS = ys.DEFAULTS_FILE
ys.DEFAULTS_FILE = os.path.join(os.environ["DATA_DIR"], "yoq.json")


def run():
    print("\n1) Havolalarni tushunish")
    check(ys.parse_channel_ref(UC_OWN) == ("id", UC_OWN), "UC ID")
    check(ys.parse_channel_ref("https://www.youtube.com/@raqib") == ("handle", "@raqib"), "@handle havolasi")
    check(ys.parse_channel_ref("@raqib") == ("handle", "@raqib"), "oddiy @handle")
    check(ys.parse_channel_ref("https://youtube.com/channel/" + UC_RIV) == ("id", UC_RIV), "channel havolasi")
    check(ys.parse_channel_ref("salom") is None and ys.parse_channel_ref("") is None, "keraksiz matn rad etildi")

    print("\n2) Tahlil (haqiqiy raqamlar, davr, mavzular)")
    vids = [{"id": v[0], "title": v[1], "published": ago(v[2]), "tags": v[3], "views": v[4], "likes": 0,
             "comments": 0} for v in VIDS[UC_OWN]]
    check([v["id"] for v in ys.in_period(vids, "7")] == ["v1"], "7 kunlik davr")
    check(len(ys.in_period(vids, "30")) == 3 and len(ys.in_period(vids, "all")) == 4, "30 kun va hammasi")
    bw = ys.best_worst(vids, 2)
    check([v["id"] for v in bw["best"]] == ["v1", "v2"] and [v["id"] for v in bw["worst"]] == ["v4", "v3"],
          "eng yaxshi/yomon videolar")
    check(ys.best_worst(vids[:1], 3)["worst"] == [], "bitta videoda 'yomon' ro'yxat to'qilmaydi")
    tp = ys.topics(vids)
    check([t["topic"] for t in tp["tag"]] == ["rolik"], "teg bo'yicha guruh (kamida 2 video)")
    check(any(t["topic"] == "krossovka" and t["videos"] == 2 for t in tp["word"]), "sarlavha so'zi bo'yicha guruh")
    check(not any(t["topic"] == "samokat" for t in tp["tag"] + tp["word"]), "1 ta videoli mavzu ko'rsatilmaydi")
    check(tp["word"][0]["avg_views_per_day"] >= tp["word"][-1]["avg_views_per_day"], "saralash: kuniga ko'rish")
    check(ys.topics([]) == {"tag": [], "word": []}, "bo'sh ro'yxat xato bermaydi")

    print("\n3) Sozlama: o'z kanal va raqobatchilar ro'yxati")
    check(ys.own_channel_id() == "" and ys.competitor_refs() == [], "boshida bo'sh")
    os.environ["YT_COMPETITORS"] = "@raqib, " + UC_RIV.lower().replace("uc", "UC", 1)
    check(len(ys.competitor_refs()) == 2, "muhitdagi ro'yxat o'qildi")
    os.environ["YT_COMPETITORS"] = "@raqib,@RAQIB"
    check(ys.competitor_refs() == ["@raqib"], "takrorlar olib tashlandi")
    os.environ.pop("YT_COMPETITORS")

    print("\n4) Endpointlar va ruxsat")
    webapp.init(None, None, lambda: OWNER, BOT_TOKEN)
    app = FastAPI()
    app.include_router(webapp.router)
    c = TestClient(app)
    H = {"X-Init-Data": sign(OWNER)}
    check(c.get("/api/youtube/overview").status_code == 401, "imzosiz rad etildi")
    check(c.get("/api/youtube/overview", headers={"X-Init-Data": "agent:xxxxxxxx"}).status_code == 401,
          "noto'g'ri agentlik kaliti rad etildi")
    check(c.get("/api/youtube/overview", headers={"X-Init-Data": sign(555)}).status_code == 403, "begona rad etildi")
    r = c.get("/api/youtube/overview", headers=H).json()
    check(r["connected"] is False and "kalit" in r["error"], "API kalit yo'q bo'lsa tushunarli javob")
    yt._update(api_key="AIza" + "x" * 35)
    r = c.get("/api/youtube/overview", headers=H).json()
    check("sozlanmagan" in r["error"], "o'z kanal sozlanmagan bo'lsa tushunarli xato")
    A = {"X-Init-Data": "agent:" + audit.get_key()}
    r = c.post("/api/youtube/channel", json={"channel": UC_OWN}, headers=A).json()
    check(r["channel"]["id"] == UC_OWN, "agentlik kaliti bilan o'z kanal sozlandi")
    check(c.post("/api/youtube/channel", json={"channel": "xato matn"}, headers=A).status_code == 400, "xato manzil 400")

    calls.clear()
    ov = c.get("/api/youtube/overview", headers=H).json()
    check(ov["channel"]["subscribers"] == 1500 and ov["channel"]["videos"] == 4 and len(ov["latest"]) == 4,
          "kanal holati: obunachi, videolar, so'nggi videolar")
    check("uploads" not in ov["channel"], "ichki maydon chiqmaydi")
    check(not any(x[0] == "search" for x in calls), "search (100 birlik) ishlatilmadi")
    n_before = len(calls)
    c.get("/api/youtube/overview", headers=H)
    check(len(calls) == n_before, "ikkinchi so'rov keshdan (kvota sarflanmadi)")
    used = yt.quota_used()
    check(used == 4, f"kvota umumiy hisoblagichga yozildi: {used}")

    v = c.get("/api/youtube/videos?period=30&n=2", headers=A).json()
    check([x["id"] for x in v["best"]] == ["v1", "v2"] and v["count"] == 3, "videolar: davr bo'yicha eng yaxshi")
    tpv = c.get("/api/youtube/topics?period=90", headers=H).json()
    check(tpv["videos_analyzed"] == 3 and any(t["topic"] == "rolik" for t in tpv["tag"]), "mavzular endpointi")

    print("\n5) Raqobatchilar")
    r = c.get("/api/youtube/competitors", headers=H).json()
    check(r["competitors"] == [] and r["configured"] == 0, "ro'yxat bo'sh")
    r = c.post("/api/youtube/competitors", json={"add": "@raqib"}, headers=A).json()
    check(r["added"]["id"] == UC_RIV and r["list"] == [UC_RIV], "@handle bo'yicha qo'shildi, ID saqlandi")
    c.post("/api/youtube/competitors", json={"add": UC_RIV}, headers=A)
    check(ys.competitor_refs() == [UC_RIV], "takror qo'shilmadi")
    check(c.post("/api/youtube/competitors", json={"add": "@yoq"}, headers=A).status_code == 400, "topilmagan kanal rad")
    check(c.post("/api/youtube/competitors", json={}, headers=A).status_code == 400, "bo'sh so'rov 400")
    r = c.get("/api/youtube/competitors", headers=H).json()
    comp = r["competitors"][0]
    check(comp["top_recent"]["views"] == 70000 and comp["videos_last_30d"] == 1, "raqobatchi: eng ko'p ko'rilgan video")
    check(any(e.get("k") == "agency" and e.get("action") == "youtube_competitors" for e in audit.recent(20)),
          "agentlik o'zgartirishi jurnalga yozildi")
    r = c.post("/api/youtube/competitors", json={"remove": UC_RIV}, headers=A).json()
    check(r["removed"] == 1 and r["list"] == [], "raqobatchi o'chirildi")

    print("\n5b) Boshlang'ich ro'yxat (Tadqiqotchi) fayli")
    import json as _json
    tmpd = os.path.join(os.environ["DATA_DIR"], "defaults.json")
    with open(tmpd, "w") as f:
        _json.dump({"exclude": [UC_OWN], "competitors": [{"id": UC_RIV}, {"id": UC_OWN}]}, f)
    ys.DEFAULTS_FILE = tmpd
    ys._mutate(lambda d: d.update(competitors=[], removed=[]))
    check(ys.competitor_refs() == [UC_RIV], "o'z kanalimiz ro'yxatdan chiqarildi")
    check(c.post("/api/youtube/competitors", json={"add": UC_OWN}, headers=A).status_code == 400, "o'z kanalni qo'shib bo'lmaydi")
    c.post("/api/youtube/competitors", json={"remove": UC_RIV}, headers=A)
    check(ys.competitor_refs() == [], "o'chirilgan boshlang'ich kanal qaytib kelmaydi")
    c.post("/api/youtube/competitors", json={"add": UC_RIV}, headers=A)
    check(ys.competitor_refs() == [UC_RIV], "qayta qo'shsa ishlaydi")
    ys.DEFAULTS_FILE = REAL_DEFAULTS
    real = ys._defaults()
    check(len(real["competitors"]) == 9 and all(x["id"].startswith("UC") for x in real["competitors"]), "repo'dagi T-0022 ro'yxati: 9 kanal")
    check("UCXqb2tekugDRxNrsjpDB6cQ" in real["exclude"] and all(x["id"] != "UCXqb2tekugDRxNrsjpDB6cQ" for x in real["competitors"]),
          "o'z kanal (@bolalar_dunyosiuzb) raqobatchilarda yo'q")
    ys.DEFAULTS_FILE = tmpd
    ys._mutate(lambda d: d.update(competitors=[], removed=[]))

    print("\n6) Kvota himoyasi (komment avto-javobi uchun zaxira)")
    yt._update(quota={"day": yt._pacific_day(), "used": 10000 - 3000})
    calls.clear()
    r = c.get("/api/youtube/overview?refresh=1", headers=H).json()
    check(r.get("stale_error") and "kvota" in r["stale_error"].lower() and not calls,
          "zaxira tugasa: so'rov yuborilmaydi, eski natija ogohlantirish bilan")
    r = c.get("/api/youtube/videos?refresh=1", headers=H).json()
    check(r["best"] and r.get("cached_at"), "videolar keshdan beriladi")
    yt._update(quota={"day": yt._pacific_day(), "used": 9999})
    try:
        ys.resolve_channel("id", UC_OWN)
        check(False, "kvota tugaganda resolve rad etiladi")
    except yt.YouTubeError as e:
        check(e.quota, "kvota tugaganda resolve rad etiladi")
    yt._update(quota={"day": yt._pacific_day(), "used": 0})
    ys._mutate(lambda d: d.pop("cache", None))
    yt._update(quota={"day": yt._pacific_day(), "used": 10000 - 3000})
    r = c.get("/api/youtube/overview", headers=H).json()
    check(r.get("quota") is True and "kvota" in r["error"].lower(), "keshsiz va zaxira tugagan: xato, quota=true")

    print("\n7) Komment avto-javobi bilan umumiy hisoblagich")
    check(yt.COST["comments.insert"] == 50 and yt.COST["commentThreads.list"] == 1, "komment amallari narxi bor")
    yt._update(quota={"day": yt._pacific_day(), "used": 0})
    yt._spend("comments.insert")
    check(yt.quota_used() == 50, "komment javobi ham shu hisoblagichga yozildi")
    print("\n7b) Owner kanali o'zgarganda eski kesh tozalanadi")
    yt._update(quota={"day": yt._pacific_day(), "used": 0})
    ys.set_own_channel(UC_OWN)
    ys.own(True)
    check(ys.own()["channel"]["id"] == UC_OWN, "eski kanal keshlandi")
    ys.set_own_channel(UC_NEW)
    check("own" not in (ys._load().get("cache") or {}), "set_own_channel eski keshni o'chirdi")
    r = c.get("/api/youtube/overview", headers=H).json()
    check(r["channel"]["id"] == UC_NEW, "HUD yangi kanalni ko'rsatadi")
    ys.own(True)  # yangi kanal keshda
    ys._mutate(lambda d: d.__setitem__("own_channel", UC_OWN))   # env/qo'lda o'zgarish: kesh yangi kanalniki
    check(ys.own()["channel"]["id"] == UC_OWN, "kesh boshqa kanalniki bo'lsa majburan yangilanadi")

    print("\n8) HUD sahifasi")
    html = c.get("/app").text
    check('id="v-yt"' in html and "go('yt')" in html and "loadYoutube" in html, "HUD'da YouTube bo'limi bor")
    print("\nHammasi o'tdi ✅")


if __name__ == "__main__":
    run()
