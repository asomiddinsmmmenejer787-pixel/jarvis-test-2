"""Nexora PM to'liq boshqaruvi (10.12): agentlik HUD'dagi /api amallarini "agent:<kalit>" bilan chaqiradi.
Noto'g'ri kalit o'tmaydi, o'zgarishlar jurnalga yoziladi, ruxsat kutayotgan narsani Founder "ha"sisiz yuborolmaydi,
oddiy Telegram egasi yo'li o'zgarmaydi.
Ishga tushirish: python -m tests.test_agency_hud"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-agh-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import audit  # noqa: E402
import catalog  # noqa: E402
import webapp  # noqa: E402


class FakeResponder:
    def __init__(self):
        self.mode, self.limit, self.sent = "on", 750, []

    def status(self):
        return {"mode": self.mode, "limit": self.limit}

    def set_mode(self, m):
        self.mode = m

    def set_day_limit(self, n):
        self.limit = n
        return n

    def approve(self, cid, text=None):
        self.sent.append(cid)
        return "yuborildi"

    def reject(self, cid):
        return "o'tkazildi"

    def get_pending(self):
        return []

    def get_dm_pending(self):
        return []


def main():
    app = FastAPI()
    app.include_router(webapp.router)
    c = TestClient(app)
    resp = FakeResponder()
    webapp.init(jarvis=None, responder=resp, get_owner_id=lambda: 42, bot_token="123:abc")
    key = audit.get_key()
    good = {"X-Init-Data": "agent:" + key}

    # 1. kalitsiz / noto'g'ri kalit bilan kirib bo'lmaydi
    assert c.get("/api/stock").status_code == 401
    assert c.get("/api/stock", headers={"X-Init-Data": "agent:notakey1234567890123456789012345"}).status_code == 401
    print("  ✅ noto'g'ri kalit o'tmaydi")

    # 2. to'g'ri kalit bilan HUD amallari ishlaydi
    assert c.get("/api/stock", headers=good).status_code == 200
    r = c.post("/api/stock", headers=good, json={"name": "Rolikli krossovka", "type": "oyoq kiyim",
                                                 "price": "350 000 so'm", "sizes": "30-37"})
    assert r.status_code == 200 and r.json()["stock"][-1]["name"] == "Rolikli krossovka", r.text
    assert c.post("/api/comments/limit", headers=good, json={"limit": 1000}).json()["status"]["limit"] == 1000
    assert c.post("/api/comments/mode", headers=good, json={"mode": "test"}).json()["status"]["mode"] == "test"
    assert c.post("/api/tasks", headers=good, json={"media_id": "777", "task": "Layk bosishni eslat"}).json()["ok"]
    assert catalog.get_post_info("777")["task"] == "Layk bosishni eslat"
    print("  ✅ ombor, limit, rejim, post vazifasi agentlik orqali o'zgaradi")

    # 3. o'zgarishlar jurnalga yoziladi
    hud = [x for x in audit.recent(200) if x.get("k") == "agency" and x.get("action") == "hud"]
    assert any(x.get("path") == "/api/comments/limit" for x in hud), hud
    print("  ✅ agentlik amallari jurnalda")

    # 4. ruxsat kutayotgan komentni Founder "ha"sisiz yubora olmaydi, "ha" bilan yuboradi
    assert c.post("/api/comments/c1", headers=good, json={"action": "send"}).status_code == 403
    assert resp.sent == []
    assert c.post("/api/comments/c1", headers=good, json={"action": "send", "founder_ok": True}).status_code == 200
    assert resp.sent == ["c1"]
    assert c.post("/api/comments/c2", headers=good, json={"action": "skip"}).status_code == 200
    print("  ✅ ruxsat kutayotgan koment faqat Founder 'ha'si bilan")

    # 5. egasining odatiy yo'li: imzosiz initData hali ham 401
    assert c.get("/api/stock", headers={"X-Init-Data": "user=1&hash=x"}).status_code == 401
    print("✅ Nexora PM HUD boshqaruvi testlari o'tdi")


if __name__ == "__main__":
    main()
