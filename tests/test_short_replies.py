"""
tests/test_short_replies.py
---------------------------
T-0018 (07.12 kuzatuv): qotib qolgan qisqa javoblar va obuna/layk talabi.
Ishga tushirish: python -m tests.test_short_replies
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-short-")

import auto_reply  # noqa: E402
from tests.test_instagram import check  # noqa: E402

OLD = ["Direktga yozing, aniqlab aytamiz 😊", "Batafsil bilish uchun direktga yozing 😊", "Rahmat 🤍",
       "Sizga ham rahmat, doim xursand bo'ling 😊", "Rahmat, yangi videolarni ham kutib qoling 😊",
       "Xursand bo'ldik, rahmat 🙌"]

print("1) Savolsiz eski shablonlar yo'q, har bir zaxira javob savol bilan tugaydi")
pools = (auto_reply.SAFE_FALLBACK["positive"] + auto_reply.SAFE_FALLBACK["question"]
         + auto_reply.DM_OFF_REPLIES + auto_reply.KRASOFKA_FALLBACK)
check(not set(OLD) & set(pools), "eski qotib qolgan shablonlar ro'yxatda yo'q")
check(all(x.rstrip().endswith("?") for x in pools), "hammasi savol bilan tugaydi")
check(not any(auto_reply.drop_demand_cta(x) != x for x in pools), "zaxira javoblarda obuna/layk talabi yo'q")

print("2) Krasofka: direktga o'tkazilmaydi, razmer faqat OMBORdan, narx yo'q")
import catalog  # noqa: E402
check(not catalog.load()["stock"], "ombor bo'sh")
for k in auto_reply.KRASOFKA_FALLBACK:
    check("direkt" not in k.lower() and not any(ch.isdigit() for ch in k), f"omborsiz krasofka javobi razmersiz: {k}")
    check(not auto_reply.PRICE_RE.search(k) and "so'm" not in k, "krasofka javobida narx yo'q")
check(auto_reply.krasofka_pool() == auto_reply.KRASOFKA_FALLBACK, "ombor bo'sh: razmersiz pool")
for cat in ("price", "question"):
    check(auto_reply.fallback_pool(cat, "Krasofka narxi qancha") == auto_reply.KRASOFKA_FALLBACK, f"{cat}: krasofka pool")
    check(auto_reply.fallback_pool(cat, "Samokat bormi") is auto_reply.SAFE_FALLBACK[cat], f"{cat}: boshqa mahsulot")
check(auto_reply.fallback_pool("positive", "krasofka") is auto_reply.SAFE_FALLBACK["positive"], "positive o'zgarmadi")
v = auto_reply.assess({"category": "question", "confidence": 0.9, "reply": "Narxi 300 000 so'm"}, "Yetkazib berish bormi")
check(v["reply"] in auto_reply.SAFE_FALLBACK["question"], "boshqa savolga oddiy zaxira (direktga yo'naltirish)")

print("3) Obuna/layk/ulashish talabi javobdan olib tashlanadi")
cases = {"Rahmat 😊. Obuna bo'ling. Qaysi biri yoqdi?": "Rahmat 😊. Qaysi biri yoqdi?",
         "Layk bosing! Razmeri 30 gacha": "Razmeri 30 gacha",
         "Videoni do'stlaringizga ulashing. Qaysi rang kerak?": "Qaysi rang kerak?",
         "Rahmat, yangi videolarni ham kutib qoling 😊": ""}
for src, want in cases.items():
    check(auto_reply.drop_demand_cta(src) == want, f"{src!r} -> {auto_reply.drop_demand_cta(src)!r}")
check(auto_reply.drop_demand_cta("Rangi qora. Qaysi razmer kerak?") == "Rangi qora. Qaysi razmer kerak?",
      "oddiy javob o'zgarmadi")
print("4) OMBORda krasofka razmeri bor: razmer faqat shu yerdan")
catalog.save_stock_item({"name": "Rolikli krasofka", "sizes": "31-38", "in_stock": True})
catalog.save_stock_item({"name": "Samokat", "sizes": "99", "in_stock": True})
pool = auto_reply.krasofka_pool()
check(all("31-38" in x and "direkt" not in x.lower() and x.rstrip().endswith("?") and "99" not in x for x in pool),
      "razmer OMBORdan, direkt yo'q, savol bilan tugaydi")
catalog.save_stock_item({"name": "Rolikli krasofka", "sizes": "31-38", "in_stock": False}, 0)
check(auto_reply.krasofka_pool() == auto_reply.KRASOFKA_FALLBACK, "tugagan tovar razmeri ishlatilmaydi")
print("\nOK")
