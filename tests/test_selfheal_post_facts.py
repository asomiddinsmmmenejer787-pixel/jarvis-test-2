"""
tests/test_selfheal_post_facts.py
T-0033: selfheal tekshiruvchisi har javobning postiga oid faktlarni (post narxi/topshirig'i) ko'radi;
ombor narxi faqat umumiy obzor postlarida.
Ishga tushirish: python -m tests.test_selfheal_post_facts
"""
import os
import sys
import tempfile
import time

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-shpf-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import audit  # noqa: E402
import catalog  # noqa: E402
import selfheal  # noqa: E402


class AI:
    def __init__(self):
        self.calls = []

    def generate_json(self, system, message, temperature=0.2):
        self.calls.append(message)
        return {"mistakes": []}


def test_post_price_in_review():
    d = catalog.load()
    d["stock"] = [{"name": "Samokat", "type": "samokat", "price": "3 000 000 so'm", "sizes": "", "in_stock": True}]
    catalog.save(d)
    catalog.set_task("R1", "Narxi 2.500.000 so'm, naqd 2.400.000")
    catalog.set_post_info("G1", {"title": "", "price": "", "info": "", "general": True})
    audit.record("comment", action="sent", category="price", user="a", post="R1", cid="c1", cap="Yangi samokat",
                 text="Narxi?", reply="Direktga yozing")
    audit.record("dm", type="dm_sent", username="a", cid="c1", text="Narxi 2 500 000 so'm")
    audit.record("comment", action="sent", category="price", user="b", post="G1", cap="Umumiy obzor",
                 text="Narxi?", reply="Direktga yozing")
    ai = AI()
    res = selfheal.review(ai, now=time.time() + 5, force=True)
    assert res["checked"] == 3, res
    msg = ai.calls[0]
    facts = msg.split("HOZIRGI QOIDALAR")[0]
    assert "POST [R1] FAKTLARI" in facts and "2.500.000" in facts and "2.400.000" in facts, facts
    r1 = facts.split("POST [R1] FAKTLARI")[1].split("POST [G1]")[0]
    assert "3 000 000" not in r1, r1                      # oddiy postda ombor narxi yo'q
    assert "[POST R1] DIREKT" in msg                       # direkt cid orqali postga bog'landi
    g1 = facts.split("POST [G1] FAKTLARI")[1]
    assert "3 000 000" in g1, g1                           # umumiy postda ombor narxi bor
    assert "3 000 000" not in facts.split("POST [R1]")[0]  # umumiy qismda ombor narxi yo'q
    print("  ✅ selfheal: post narxi faktlarda, ombor narxi faqat umumiy postda")


def test_daily_facts_note():
    t = selfheal._facts_text()
    assert "har postning o'z narxi" in t
    print("  ✅ kunlik tahlil faktlarida post narxi eslatmasi")


if __name__ == "__main__":
    test_post_price_in_review()
    test_daily_facts_note()
    print("✅ selfheal post faktlari testlari o'tdi")
