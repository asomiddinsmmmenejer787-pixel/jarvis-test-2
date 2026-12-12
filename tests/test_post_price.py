"""
tests/test_post_price.py
------------------------
T-0032: har post o'z narxi bilan; ombordagi umumiy narx faqat 'umumiy obzor' postlarida.

Ishga tushirish:
    python -m tests.test_post_price
"""

import os
import sys
import time
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-pp-")
os.environ["INSTAGRAM_ACCESS_TOKEN"] = "ENV_TOKEN_1"

import catalog  # noqa: E402
import dm_chat  # noqa: E402
from tests.test_instagram import check  # noqa: E402


class PriceAI:
    def __init__(self, text):
        self.text, self.msgs = text, []

    def generate_json(self, system, message, temperature=0.4):
        self.msgs.append(message)
        return {"text": self.text, "answered": True, "topic": "narx"}


def run():
    print("T-0032 post narxi")
    d = catalog.load()
    if not d["stock"]:
        d["stock"] = [{"name": "Samakat", "type": "samokat", "price": "3 000 000 so'm", "sizes": "", "in_stock": True}]
        catalog.save(d)
    reel = {"id": "R1", "caption": "Yangi samokat"}

    # 1. post topshirig'idagi narx manba va faktlarda
    catalog.set_task("R1", "Narxi 2.500.000 so'm, to'lov bo'lib ham bor, 2.400.000 naqd")
    f = catalog.post_facts(reel)
    check(catalog.numbers_ok("Narxi 2 500 000 so'm, naqd 2 400 000", f["source_text"]), "task narxi numbers_ok manbasida")
    check("2.500.000" in f["task"], "task facts['task']da")

    # 2. oddiy postda ombor narxi yo'q
    txt = "\n".join(f["lines"])
    check("3 000 000" not in txt and "3 000 000" not in f["source_text"], "ombor narxi oddiy postga kirmadi")
    check("Samakat" in txt, "ombor (narxsiz) bor-yo'qligi uchun qoldi")
    check(not catalog.numbers_ok("Samakat 3 000 000 so'm", f["source_text"]), "ombor narxi to'qilgan hisoblanadi")
    check(f["general"] is False, "general=False")

    # post narxi yo'q: narx manbasi bo'sh
    f2 = catalog.post_facts({"id": "R2", "caption": "Salom"})
    check(not catalog.numbers_ok("3 000 000 so'm", f2["source_text"]), "narxsiz postda umumiy narx o'tmaydi")

    # 3. umumiy obzor belgisi
    check(catalog.set_post_info("R2", {"title": "", "price": "", "info": "", "general": True})["general"] is True,
          "general saqlandi")
    f3 = catalog.post_facts({"id": "R2", "caption": "Salom"})
    check("3 000 000" in f3["source_text"] and f3["general"], "umumiy obzor postida ombor narxi ishlaydi")
    # eski HUD general yubormasa belgi saqlanadi; task ham
    catalog.set_post_info("R2", {"title": "x", "price": "", "info": "", "use_caption": True})
    check(catalog.is_general("R2"), "general maydon kelmasa saqlanib qoladi")
    catalog.set_post_info("R2", {"title": "x", "general": False})
    check(not catalog.is_general("R2"), "general o'chirildi")
    catalog.set_post_info("R1", {"title": "", "price": "2 500 000", "info": "", "use_caption": True})
    check("2.500.000" in catalog.get_post_info("R1")["task"], "set_post_info task'ni saqlaydi")

    # 4a. komment direkti (compose_dm)
    ai = PriceAI("Narxi 2 500 000 so'm. Buyurtma uchun yozing.")
    out = catalog.compose_dm(ai, reel, "narxi qancha")
    check(out["safe"], "post narxi bilan direkt xavfsiz")
    check("2.500.000" in ai.msgs[0], "task AI xabariga kirdi")
    ai = PriceAI("Narxi 3 000 000 so'm.")
    out = catalog.compose_dm(ai, reel, "narxi qancha")
    check(not out["safe"], "ombor narxi oddiy postda direktga o'tmaydi")

    # 4b. DM chat (Instagram'ga bormaslik uchun kesh to'ldiriladi)
    dm_chat._posts_cache.update(at=time.time() + 3600, posts=[reel])
    k, src = dm_chat.knowledge(focus=reel)
    check("3 000 000" not in k and "3 000 000" not in src, "dm_chat: focus oddiy postda ombor narxi yo'q")
    k, src = dm_chat.knowledge()
    check("3 000 000" in k and "3 000 000" in src, "dm_chat: postsiz umumiy suhbatda ombor narxi bor")
    gen = {"id": "G1", "caption": "Obzor"}
    catalog.set_post_info("G1", {"general": True})
    k, src = dm_chat.knowledge(focus=gen)
    check("3 000 000" in src, "dm_chat: umumiy obzor focus'da ombor narxi bor")
    k, _ = dm_chat.knowledge(focus=reel)
    check("egasining vazifasi (shu post)" in k and "2.500.000" in k, "dm_chat: post vazifasi ro'yxatda")
    print("OK")


if __name__ == "__main__":
    run()
