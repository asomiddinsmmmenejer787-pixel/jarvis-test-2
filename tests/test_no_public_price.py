"""
tests/test_no_public_price.py
-----------------------------
T-0032 R-0044: (A) ochiq komment javobida narx hech qachon yozilmaydi (Instagram + YouTube),
(B) selfheal topgan qoidalar TAKLIF sifatida yoziladi, brain lessons'ga avtomatik qo'shilmaydi.

Ishga tushirish:
    python -m tests.test_no_public_price
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-npp-")
os.environ["INSTAGRAM_ACCESS_TOKEN"] = "ENV_TOKEN_1"
os.environ["REPLY_DELAY_MIN"] = os.environ["REPLY_DELAY_MAX"] = "0"

import audit  # noqa: E402
import auto_reply  # noqa: E402
import brain  # noqa: E402
import instagram_api as ig  # noqa: E402
import selfheal  # noqa: E402
import youtube_comments as yc  # noqa: E402
from tests.test_instagram import FakeAI, FakeInstagram, check, ts  # noqa: E402

PRICED = ["Samakatlarimiz narxi 3 million so'mdan boshlanadi",
          "Narxi 2.500.000 so'm", "Bor, 3 mln dan", "Uch million so'm turadi", "Narxi: 389000",
          "Narxi 450 ming so'm", "Atigi $120", "Narxi 1 250 000 bo'ladi", "Besh yuz ming so'm"]
CLEAN = ["Narxini direktga yozdik 😊", "Direktga yozing, narxini aytib beramiz. Qaysi model qiziqtirdi?",
         "Bolangiz 5 yoshdami? Qaysi rangi yoqdi?", "Rahmat 😊 Qaysi biri yoqdi?"]


class PriceAI(FakeAI):
    def generate_json(self, system, message, temperature=0.9):
        text = message.split("<komment>")[1].split("</komment>")[0].lower()
        if "narx" in text:
            return {"category": "price", "confidence": 0.9, "dm": "", "dm_answered": False,
                    "reply": "Samakatlarimiz narxi 3 million so'mdan boshlanadi. Qaysi biri yoqdi?"}
        return super().generate_json(system, message, temperature)


class Resp:
    mode = "on"


def run():
    print("\n1) Narx aniqlash")
    for t in PRICED:
        check(auto_reply.has_public_price(t), f"narx ushlandi: {t}")
        check(yc.has_price(t), f"YouTube ham ushladi: {t}")
    for t in CLEAN:
        check(not auto_reply.has_public_price(t), f"narxsiz o'tdi: {t}")

    print("\n2) Oxirgi himoya funksiyasi")
    for t in PRICED:
        out = auto_reply.no_public_price(t)
        check(not auto_reply.has_public_price(out) and out in auto_reply.DM_OFF_REPLIES,
              f"direkt yuborilmaganda direktga taklif: {t}")
        out = auto_reply.no_public_price(t, dm_price_sent=True)
        check(out in auto_reply.SAFE_FALLBACK["price"], "narx haqiqatan direktga ketsa 'yozdik' javobi")
        out = auto_reply.no_public_price(t, krasofka=True)
        check(not auto_reply.has_public_price(out), "krasofka javobi ham narxsiz")
    check(auto_reply.no_public_price(CLEAN[3]) == CLEAN[3], "narxsiz javob o'zgarmaydi")
    check(auto_reply.safe_reply(PRICED[0]) == "", "safe_reply 'million so'm' javobini rad etadi")

    print("\n3) Instagram: AI ochiq narx yozsa, komentga narxsiz javob ketadi")
    os.environ["AUTO_REPLY_MODE"] = "on"
    fake = FakeInstagram()
    ig.requests.request = fake.request
    fake.comments["m1"].append({"id": "cx1", "text": "Narxi qancha?", "username": "uX", "timestamp": ts(1)})
    r = auto_reply.CommentResponder(PriceAI())
    r.run_once()
    sent = [m for cid, m in fake.replies]
    check(sent and all(not auto_reply.has_public_price(m) for m in sent), f"yuborilgan javoblarda narx yo'q: {sent}")
    check(not any("3 million" in m for m in sent), "'3 million' ochiq yozilmadi")

    # safe_reply'ni chetlab o'tgan holat: faqat oxirgi himoya qoladi
    real = auto_reply.safe_reply
    auto_reply.safe_reply = lambda x: x
    try:
        fake2 = FakeInstagram()
        ig.requests.request = fake2.request
        fake2.comments["m1"].append({"id": "cx2", "text": "Narxi qancha?", "username": "uY", "timestamp": ts(1)})
        auto_reply.CommentResponder(PriceAI(), state_path=os.path.join(os.environ["DATA_DIR"], "ar2.json")).run_once()
        sent2 = [m for cid, m in fake2.replies]
        check(sent2 and all(not auto_reply.has_public_price(m) for m in sent2) and
              any(x.get("action") == "price_blocked" for x in audit.recent(100, kinds=("comment",))),
              f"safe_reply'siz ham oxirgi himoya narxni to'sdi: {sent2}")
    finally:
        auto_reply.safe_reply = real

    print("\n4) YouTube: ochiq narx almashtiriladi")
    v, changed = yc.fix_reply({"action": "auto", "category": "price", "reply": PRICED[0]})
    check(changed and not yc.has_price(v["reply"]), "YouTube fix_reply narxni almashtirdi")

    print("\n5) Selfheal: qoida TAKLIF, brain lessons'ga qo'shilmaydi")
    class AI:
        def generate_json(self, system, message, temperature=0.2):
            return {"mistakes": [{"problem": "Yetkazib berishga javob berilmadi", "example": "x",
                                  "rule": "Yetkazib berish so'ralsa Toshkent bo'ylab 1 kunda deb ayt"}]}
    audit.record("comment", action="sent", category="question", user="a", post="p1",
                 text="Yetkazib berish bormi?", reply="Direktga yozing 😊")
    before = list(brain.get_lessons())
    res = selfheal.review(AI(), force=True)
    check(res["rules"] == [] and len(res["proposals"]) == 1, "review: taklif bor, qo'shilgan qoida yo'q")
    check(brain.get_lessons() == before, "brain lessons o'zgarmadi")
    check(selfheal.auto_rules() == [], "avto-qoida yo'q")
    v = selfheal.view()
    check(v["proposals"] and v["proposals"][0]["text"].startswith("Yetkazib berish"), "HUD view'da taklif ko'rinadi")
    check(any(x.get("action") == "taklif" for x in audit.recent(50, kinds=("selfheal",))), "audit logda 'taklif'")
    check("QO'SHILMADI" in selfheal.review_text(res), "hisobot taklif ekanini aytadi")
    # mavjud qoidalar va purge ishlaydi
    brain.add_lesson(selfheal.AUTO_PREFIX + "Narx so'ralsa komentda aniq raqamni yoz")
    check(selfheal.purge_bad_rules() == ["Narx so'ralsa komentda aniq raqamni yoz"], "purge_bad_rules ishlaydi")
    print("OK")


if __name__ == "__main__":
    run()
