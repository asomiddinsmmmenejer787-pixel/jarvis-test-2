"""29.11: eng oxirgi post collab video bo'lsa, egasining "oxirgi post" ko'rsatmasi undan oldingi
(qo'zichoqlar) postiga emas, aynan shu videoga tegishi kerak. Ishga tushirish: python tests/test_latest_post.py"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-latest-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auto_reply  # noqa: E402
import brain  # noqa: E402
import catalog  # noqa: E402
import instagram_api as ig  # noqa: E402

OWN = [  # Instagram tartibi har doim vaqt bo'yicha emas (masalan qadalgan post)
    {"id": "o1", "caption": "Qo'zichoqlar bilan o'yin", "timestamp": "2026-11-27T10:00:00+0000",
     "permalink": "https://www.instagram.com/reel/QOZI/"},
    {"id": "o0", "caption": "Krossovka", "timestamp": "2026-11-20T10:00:00+0000",
     "permalink": "https://www.instagram.com/reel/KROS/"},
]
COLLAB = [{"id": "c1", "caption": "Yangi video bloger bilan", "timestamp": "2026-11-29T09:00:00+0000",
           "username": "bloger_uz", "permalink": "https://www.instagram.com/reel/YANGI/"}]


def main():
    ig.get_recent_posts = lambda limit=10: list(OWN)
    ig.get_collab_posts = lambda limit=5: list(COLLAB)
    posts = brain.recent_posts(10)
    assert [p["id"] for p in posts] == ["c1", "o1", "o0"], posts
    assert "COLLAB" in brain.post_label(posts[0]) and brain.post_label(posts[1]) == ""
    assert brain.find_linked_post("https://www.instagram.com/reel/YANGI/?igsh=x")["id"] == "c1"
    # "oxirgi postga shunday yoz" -> post 1 = collab video, qo'zichoqlar emas
    lines, _ = brain.apply({"reply": "ok", "actions": [{"type": "post_task", "post": 1,
                                                      "task": "Komentga: video 1-dekabrda chiqadi deb yoz"}]}, object())
    assert catalog.get_post_info("c1")["task"] and not catalog.get_post_info("o1")["task"], lines
    assert auto_reply.latest_post_id(OWN + COLLAB) == "c1"
    # 29.11: "oxirgi postdagi javoblarda qo'zichoq..." umumiy qoida bo'lmaydi, o'sha paytdagi postga yoziladi
    n0 = len(brain.get_lessons())
    brain.apply({"reply": "ok", "lesson": "Oxirgi postdagi javoblarda qo'zichoqni himoya qilish haqida savol ber",
                 "actions": []}, object())
    assert len(brain.get_lessons()) == n0 and "zichoq" in catalog.get_post_info("c1")["task"]
    assert "Komentga: video" in catalog.get_post_info("c1")["task"]          # oldingisi saqlandi
    import selfheal
    assert selfheal.add_rule("Oxirgi postdagi javoblarda bo'rilar haqida gapirma") is None
    brain.add_lesson("Oxirgi postdagi har bir javobda qo'zichoq haqida so'ra")
    assert "bitta aniq post uchun" in brain.lessons_block()
    print("✅ Oxirgi post collab video bo'lsa ham to'g'ri tanlanadi; qo'zichoqlar posti bilan adashmaydi")


if __name__ == "__main__":
    main()
