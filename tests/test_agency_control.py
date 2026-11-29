"""Agentlik boshqaruvi: /agent/{kalit}/... - kalitsiz kirib bo'lmaydi, egasining ko'rsatmasiga tegolmaydi,
zid qoida qo'shilmaydi, profillar aralashmaydi.
Ishga tushirish: python -m tests.test_agency_control"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-agc-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import accounts  # noqa: E402
import audit  # noqa: E402
import brain  # noqa: E402
import selfheal  # noqa: E402
import webapp  # noqa: E402


def main():
    app = FastAPI()
    app.include_router(webapp.router)
    c = TestClient(app)
    key = audit.get_key()
    assert c.get("/agent/notakey12345678901234567890123456/status").status_code == 404
    brain.add_lesson("Egasining ko'rsatmasi: salomga salom bilan javob ber")
    brain.add_lesson(selfheal.AUTO_PREFIX + "Jarvis topgan qoida: ism yozilsa tasdiqla")
    st = c.get(f"/agent/{key}/status").json()
    assert [r["by"] for r in st["rules"]] == ["owner", "jarvis"], st["rules"]
    assert c.delete(f"/agent/{key}/rule/0").status_code == 403            # egasiniki - yo'q
    assert c.post(f"/agent/{key}/rule", json={"text": "Krasofka narxi so'ralsa komentda narxini ayt"}).status_code == 400
    r = c.post(f"/agent/{key}/rule", json={"text": "Yetkazib berish so'ralsa viloyatlarga ham borishini ayt"}).json()
    assert r["ok"] and r["rules"][-1]["by"] == "agency", r
    assert c.delete(f"/agent/{key}/rule/1").json()["ok"]                  # Jarvis qoidasi o'chdi
    rules = c.get(f"/agent/{key}/status").json()["rules"]
    assert [x["by"] for x in rules] == ["owner", "agency"], rules
    toy = c.get(f"/agent/{key}/status", headers={"X-Account": "toy"}).json()
    assert toy["account"] == accounts.TOY and all(x["by"] != "agency" for x in toy["rules"]), toy["rules"]
    print("✅ Agentlik boshqaruvi: kalit shart, egasining ko'rsatmasi himoyalangan, zid qoida yo'q, profillar alohida")


if __name__ == "__main__":
    main()
