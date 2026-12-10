"""
youtube_stats.py
----------------
YouTube statistikasi (faqat O'QISH, YouTube Data API v3, API kalit bilan):
  - kanal holati: obunachi, jami ko'rish, videolar soni, so'nggi videolar;
  - eng yaxshi / eng yomon videolar (davr bo'yicha);
  - qaysi mavzu ishlayotgani (teg va sarlavha so'zlari bo'yicha guruhlash);
  - raqobatchi kanallarni kuzatish (ro'yxat sozlanadi).

Faqat YouTube qaytargan haqiqiy raqamlar ishlatiladi, hech narsa taxmin qilinmaydi.
Muhim cheklov: Data API videoning UMUMIY ko'rishini beradi, "shu davrdagi ko'rish"ni emas.
Shuning uchun "davr" = videoning chop etilgan sanasi shu davrga to'g'ri kelishi.

Kvota: search ishlatilmaydi. Bir kanal ~2-3 birlik (channels.list + playlistItems.list + videos.list).
Hisoblagich youtube_api bilan UMUMIY (YouTube komment avto-javobi ham shuni ishlatadi).
Statistika kvotaning faqat bir qismini ishlatadi: kuniga DAILY_QUOTA - YT_COMMENT_RESERVE (standart 3000)
dan oshsa, yangi so'rov yuborilmaydi, saqlangan (kesh) natija qaytariladi.

Sozlamalar:
  YT_CHANNEL_ID        - o'z kanalimiz (UC...), yoki POST /api/youtube/channel orqali.
  YT_COMPETITORS       - vergul bilan: UC..., @handle yoki kanal havolasi (boshlang'ich ro'yxat).
  DATA_DIR/youtube_stats.json - HUD/agentlik qo'shgan raqobatchilar va kesh.
"""

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone

import config
import youtube_api as yt

log = logging.getLogger("youtube_stats")

OWN_TTL = 3 * 3600
COMP_TTL = 6 * 3600
MAX_COMPETITORS = 30
PERIODS = {"7": 7, "30": 30, "90": 90, "365": 365, "all": None}
_UC = re.compile(r"^UC[A-Za-z0-9_\-]{22}$")
_lock = threading.Lock()


def comment_reserve():
    try:
        return max(0, int(os.environ.get("YT_COMMENT_RESERVE", "3000")))
    except ValueError:
        return 3000


# ---------- saqlash ----------

def _path():
    return os.path.join(config.DATA_DIR, "youtube_stats.json")


def _load():
    try:
        with open(_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d):
    p = _path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(p + ".tmp", p)
    except OSError as e:
        log.error("youtube_stats saqlab bo'lmadi: %s", type(e).__name__)


def _mutate(fn):
    with _lock:
        d = _load()
        out = fn(d)
        _save(d)
        return out


# ---------- kanal ko'rsatkichlari ----------

def parse_channel_ref(text):
    """UC... ID, @handle yoki kanal havolasidan ('id'|'handle'|'username', qiymat). Topilmasa None."""
    t = (text or "").strip()
    if not t:
        return None
    if _UC.match(t):
        return ("id", t)
    m = re.search(r"youtube\.com/channel/(UC[A-Za-z0-9_\-]{22})", t, re.I)
    if m:
        return ("id", m.group(1))
    m = re.search(r"youtube\.com/@([A-Za-z0-9_.\-]{3,60})", t, re.I)
    if m:
        return ("handle", "@" + m.group(1))
    m = re.search(r"youtube\.com/user/([A-Za-z0-9_.\-]{1,60})", t, re.I)
    if m:
        return ("username", m.group(1))
    if re.fullmatch(r"@[A-Za-z0-9_.\-]{3,60}", t):
        return ("handle", t)
    return None


def own_channel_id():
    return (_load().get("own_channel") or os.environ.get("YT_CHANNEL_ID") or yt._load().get("channel_id") or "").strip()


def set_own_channel(ref):
    parsed = parse_channel_ref(ref)
    if not parsed:
        raise yt.YouTubeError("Kanal manzili tushunarsiz (UC... ID, @handle yoki havola kerak)")
    ch = resolve_channel(*parsed)
    def put(d):
        old = d.get("own_channel")
        d["own_channel"] = ch["id"]
        if (old or "").lower() != ch["id"].lower():
            (d.get("cache") or {}).pop("own", None)   # eski kanal statistikasi ko'rinmasin
    _mutate(put)
    return ch


def resolve_channel(kind, value):
    """channels.list (1 birlik). Qaytaradi: {id,title,handle,subscribers,views,videos,uploads}."""
    key = {"id": "id", "handle": "forHandle", "username": "forUsername"}[kind]
    _guard(1)
    data = yt._request("GET", "channels", "channels.list",
                       {"part": "snippet,statistics,contentDetails", key: value})
    items = data.get("items") or []
    if not items:
        raise yt.YouTubeError("Kanal topilmadi: " + str(value)[:60])
    return _channel_row(items[0])


def _int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def _channel_row(it):
    sn, st = it.get("snippet") or {}, it.get("statistics") or {}
    uploads = ((it.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads", "")
    return {
        "id": it.get("id", ""),
        "title": sn.get("title", ""),
        "handle": sn.get("customUrl", ""),
        "subscribers": None if st.get("hiddenSubscriberCount") else _int(st.get("subscriberCount")),
        "views": _int(st.get("viewCount")),
        "videos": _int(st.get("videoCount")),
        "uploads": uploads,
    }


def _guard(units):
    """Statistika kvotasi: komment avto-javobi uchun zaxira qoldiriladi."""
    if yt.quota_used() + units > yt.DAILY_QUOTA - comment_reserve():
        raise yt.YouTubeError(
            f"YouTube kvotasi: statistika limiti tugadi ({yt.quota_used()}/{yt.DAILY_QUOTA}, "
            f"{comment_reserve()} birlik komment javoblari uchun zaxirada)", quota=True)


def recent_videos(channel, limit=50):
    """Kanalning oxirgi videolari (playlistItems.list + videos.list = 2 birlik)."""
    uploads = channel.get("uploads")
    if not uploads:
        return []
    limit = max(1, min(limit, 50))
    _guard(2)
    pl = yt._request("GET", "playlistItems", "playlistItems.list",
                     {"part": "contentDetails", "playlistId": uploads, "maxResults": limit})
    ids = [(i.get("contentDetails") or {}).get("videoId") for i in pl.get("items") or []]
    ids = [i for i in ids if i]
    if not ids:
        return []
    data = yt._request("GET", "videos", "videos.list",
                       {"part": "snippet,statistics,contentDetails", "id": ",".join(ids)})
    out = []
    for v in data.get("items") or []:
        sn, st = v.get("snippet") or {}, v.get("statistics") or {}
        out.append({
            "id": v.get("id"),
            "title": sn.get("title", ""),
            "published": sn.get("publishedAt", ""),
            "tags": [str(t) for t in (sn.get("tags") or [])][:30],
            "views": _int(st.get("viewCount")),
            "likes": _int(st.get("likeCount")),
            "comments": _int(st.get("commentCount")),
            "duration_sec": yt.iso_duration_sec((v.get("contentDetails") or {}).get("duration")),
        })
    out.sort(key=lambda x: x["published"], reverse=True)
    return out


# ---------- tahlil (sof funksiyalar) ----------

def _age_days(published, now=None):
    try:
        dt = datetime.strptime(published, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    now = now or datetime.now(timezone.utc)
    return max(0.0, (now - dt).total_seconds() / 86400)


def in_period(videos, period, now=None):
    days = PERIODS.get(str(period), 30)
    if days is None:
        return list(videos)
    out = []
    for v in videos:
        a = _age_days(v.get("published", ""), now)
        if a is not None and a <= days:
            out.append(v)
    return out


def best_worst(videos, n=5):
    ranked = sorted(videos, key=lambda v: v["views"], reverse=True)
    n = max(1, min(n, 20))
    worst = list(reversed(ranked[-n:])) if len(ranked) > n else []
    worst.sort(key=lambda v: v["views"])
    return {"best": ranked[:n], "worst": worst, "count": len(ranked)}


_STOP = {"bilan", "uchun", "haqida", "qanday", "bolalar", "video", "shorts", "dunyosi", "bu", "va", "eng",
         "yangi", "kerak", "bo'ldi", "bolalarga", "that", "this", "with", "from", "your", "the"}


def _words(title):
    out = []
    for w in re.findall(r"[^\W\d_][\w'’ʻʼ\-]*", (title or "").lower()):
        w = w.strip("'’ʻʼ-")
        if len(w) >= 4 and w not in _STOP:
            out.append(w)
    return out


def topics(videos, min_videos=2, now=None):
    """Teg va sarlavha so'zlari bo'yicha guruhlar. Kamida min_videos ta video bo'lgan guruhgina ko'rsatiladi.
    Saralash: kuniga o'rtacha ko'rish (yangi videolar kam ko'rilgani uchun kamsitilmasin)."""
    groups = {"tag": {}, "word": {}}
    for v in videos:
        age = _age_days(v.get("published", ""), now)
        per_day = v["views"] / max(1.0, age) if age is not None else None
        for kind, keys in (("tag", {t.strip().lower() for t in v.get("tags", []) if t.strip()}),
                           ("word", set(_words(v.get("title", ""))))):
            for k in keys:
                g = groups[kind].setdefault(k, {"videos": 0, "views": 0, "per_day": [], "ids": []})
                g["videos"] += 1
                g["views"] += v["views"]
                if per_day is not None:
                    g["per_day"].append(per_day)
                g["ids"].append(v["id"])
    out = {}
    for kind, gs in groups.items():
        rows = []
        for k, g in gs.items():
            if g["videos"] < min_videos:
                continue
            pd = sum(g["per_day"]) / len(g["per_day"]) if g["per_day"] else 0
            rows.append({"topic": k, "videos": g["videos"], "avg_views": round(g["views"] / g["videos"]),
                         "avg_views_per_day": round(pd, 1), "video_ids": g["ids"][:10]})
        rows.sort(key=lambda r: (r["avg_views_per_day"], r["videos"]), reverse=True)
        out[kind] = rows[:15]
    return out


# ---------- kesh va yuqori darajadagi ko'rinishlar ----------

def _cached(slot, ttl, fn, refresh=False):
    d = _load()
    item = (d.get("cache") or {}).get(slot)
    fresh = item and time.time() - item["at"] < ttl
    if fresh and not refresh:
        return {**item["data"], "cached_at": int(item["at"])}
    try:
        data = fn()
    except yt.YouTubeError as e:
        if item:   # kvota/tarmoq xatosida eski natijani ko'rsat, lekin ogohlantir
            return {**item["data"], "cached_at": int(item["at"]), "stale_error": str(e)}
        raise
    now = time.time()

    def put(d):
        d.setdefault("cache", {})[slot] = {"at": now, "data": data}
    _mutate(put)
    return {**data, "cached_at": int(now)}


def _own_data():
    cid = own_channel_id()
    if not cid:
        raise yt.YouTubeError("O'z kanalingiz sozlanmagan: POST /api/youtube/channel {\"channel\":\"@...\"} "
                              "yoki Railway'da YT_CHANNEL_ID")
    ch = resolve_channel("id", cid)
    vids = recent_videos(ch, 50)
    return {"channel": {k: v for k, v in ch.items() if k != "uploads"}, "videos": vids}


def own(refresh=False):
    d = _cached("own", OWN_TTL, _own_data, refresh)
    cid = own_channel_id()
    if cid and (d.get("channel") or {}).get("id", "").lower() != cid.lower():
        # kesh boshqa kanalniki (env/OAuth orqali o'zgargan): majburan yangilash
        d = _cached("own", OWN_TTL, _own_data, True)
    return d


def overview(refresh=False):
    d = own(refresh)
    vids = d["videos"]
    return {"channel": d["channel"], "latest": vids[:10], "quota_used": yt.quota_used(),
            "quota_limit": yt.DAILY_QUOTA, "cached_at": d["cached_at"],
            **({"stale_error": d["stale_error"]} if d.get("stale_error") else {})}


def videos_view(period="30", n=5, refresh=False):
    d = own(refresh)
    period = str(period) if str(period) in PERIODS else "30"
    sel = in_period(d["videos"], period)
    return {"period": period, "note": "Ko'rishlar videoning umumiy soni; davr — chop etilgan sana bo'yicha. "
            f"So'nggi {len(d['videos'])} ta video asosida.", **best_worst(sel, n), "cached_at": d["cached_at"]}


def topics_view(period="90", refresh=False):
    d = own(refresh)
    period = str(period) if str(period) in PERIODS else "90"
    sel = in_period(d["videos"], period)
    return {"period": period, "videos_analyzed": len(sel), **topics(sel), "cached_at": d["cached_at"],
            "note": "Faqat kamida 2 ta videoda uchragan teg/so'zlar. Saralash: kuniga o'rtacha ko'rish."}


# ---------- raqobatchilar ----------

DEFAULTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "youtube_competitors_default.json")


def _defaults():
    try:
        with open(DEFAULTS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def competitor_refs():
    """Ro'yxat: boshlang'ich fayl (Tadqiqotchi) + muhit (YT_COMPETITORS) + HUD/agentlik qo'shganlar.
    Takrorlanmaydi; o'z kanalimiz (exclude / own) kirmaydi; o'chirilganlar qaytmaydi."""
    base = _defaults()
    refs = [c["id"] for c in base.get("competitors") or [] if c.get("id")]
    for raw in (os.environ.get("YT_COMPETITORS") or "").split(","):
        if raw.strip():
            refs.append(raw.strip())
    refs += (_load().get("competitors") or [])
    skip = {x.lower() for x in (base.get("exclude") or [])} | {x.lower() for x in (_load().get("removed") or [])}
    own = own_channel_id()
    if own:
        skip.add(own.lower())
    seen, out = set(), []
    for r in refs:
        k = r.lower()
        if k not in seen and k not in skip:
            seen.add(k)
            out.append(r)
    return out


def add_competitor(ref):
    parsed = parse_channel_ref(ref)
    if not parsed:
        raise yt.YouTubeError("Kanal manzili tushunarsiz (UC... ID, @handle yoki havola kerak)")
    ch = resolve_channel(*parsed)   # mavjudligini tekshiradi
    canon = ch["id"]
    if canon.lower() == own_channel_id().lower() or canon.lower() in [x.lower() for x in _defaults().get("exclude") or []]:
        raise yt.YouTubeError("Bu o'z kanalimiz, raqobatchi emas")

    def put(d):
        lst = d.setdefault("competitors", [])
        if len(lst) >= MAX_COMPETITORS:
            raise yt.YouTubeError(f"Raqobatchilar soni {MAX_COMPETITORS} tadan oshmasin")
        d["removed"] = [x for x in d.get("removed") or [] if x.lower() != canon.lower()]
        if canon.lower() not in [x.lower() for x in lst]:
            lst.append(canon)
    _mutate(put)
    return {"id": canon, "title": ch["title"]}


def remove_competitor(ref):
    parsed = parse_channel_ref(ref)
    target = (parsed[1] if parsed else (ref or "")).strip().lower()

    def drop(d):
        lst = d.get("competitors") or []
        keep = [x for x in lst if x.lower() != target]
        d["competitors"] = keep
        if target and target not in [x.lower() for x in d.get("removed") or []]:
            d.setdefault("removed", []).append(target)
        d.get("cache", {}).pop("comp:" + target, None)
        return len(lst) - len(keep)
    return _mutate(drop)


def _competitor_data(ref):
    parsed = parse_channel_ref(ref)
    if not parsed:
        raise yt.YouTubeError("Tushunarsiz manzil: " + str(ref)[:60])
    ch = resolve_channel(*parsed)
    vids = recent_videos(ch, 20)
    top = max(vids, key=lambda v: v["views"]) if vids else None
    recent = [v for v in vids if (_age_days(v["published"]) or 9999) <= 30]
    return {
        "channel": {k: v for k, v in ch.items() if k != "uploads"},
        "latest": vids[:5],
        "top_recent": top,
        "videos_last_30d": len(recent),
        "avg_views_last_20": round(sum(v["views"] for v in vids) / len(vids)) if vids else 0,
    }


def competitors_view(refresh=False):
    out, errors = [], []
    for ref in competitor_refs():
        try:
            out.append(_cached("comp:" + ref.lower(), COMP_TTL, lambda r=ref: _competitor_data(r), refresh))
        except yt.YouTubeError as e:
            errors.append({"ref": ref, "error": str(e)})
            if e.quota:
                break
    out.sort(key=lambda x: x["channel"].get("subscribers") or 0, reverse=True)
    return {"configured": len(competitor_refs()), "competitors": out, "errors": errors,
            "quota_used": yt.quota_used(), "quota_limit": yt.DAILY_QUOTA}
