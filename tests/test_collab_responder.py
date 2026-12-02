"""02.12: ikkala akkaunt collab qilgan postga egasi tanlagan akkaunt javob yozadi (oldin doim post egasi)."""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-cr-")
os.environ["INSTAGRAM_TOY_TOKEN"] = "x"
os.environ["INSTAGRAM_ACCESS_TOKEN"] = "y"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import accounts  # noqa: E402
import auto_reply  # noqa: E402
import brain  # noqa: E402
import instagram_api as ig  # noqa: E402

TOYU = accounts.DEFAULT_USERNAMES[accounts.TOY]
POST = {"id": "P1", "caption": "Ismingizni yozing", "timestamp": "2026-12-01T10:00:00+0000",
        "username": TOYU, "permalink": "https://www.instagram.com/reel/ISM/", "comments_count": 3}


def main():
    ig.get_collab_posts = lambda limit=5: [dict(POST)]
    r = auto_reply.CommentResponder.__new__(auto_reply.CommentResponder)
    r._collab, r._collab_next = [], 0
    with accounts.use(accounts.MAIN):
        assert r._collab_posts() == []                      # sukut: o'yinchoq o'z postiga o'zi yozadi
        assert accounts.responder_for("P1", accounts.TOY) == accounts.TOY
    # egasi asosiy sahifadagi Jarvis'ga: "shu videoga asosiy sahifadan yoz"
    with accounts.use(accounts.MAIN):
        ig.get_recent_posts = lambda limit=10: []
        brain._POSTS["t"] = 0
        lines, _ = brain.apply({"reply": "ok", "actions": [{"type": "post_responder", "post": 1, "account": "main"}]},
                               object())
        assert any("Asosiy sahifa" in x for x in lines), lines
        r._collab_next = 0
        assert [p["id"] for p in r._collab_posts()] == ["P1"]   # endi asosiy sahifa yozadi
    with accounts.use(accounts.TOY):
        assert accounts.responder_for("P1", accounts.TOY) == accounts.MAIN   # o'yinchoq yozmaydi
    accounts.set_responder("", "P1")
    accounts.set_responder(accounts.MAIN)                       # /collab asosiy - hammasi uchun
    assert accounts.responder_for("P1", accounts.TOY) == accounts.MAIN
    assert accounts.responder_for("BOSHQA", accounts.TOY) == accounts.TOY   # collab bo'lmagan post o'zgarmaydi
    print("✅ Collab postga egasi tanlagan akkaunt javob yozadi; oddiy postlar o'zgarmaydi")


if __name__ == "__main__":
    main()
