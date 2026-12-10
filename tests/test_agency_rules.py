"""Agentlik qoidalari (auditor talabi, 10.12): agent /api/chat orqali qoida yozsa 🏢 belgisi bilan va /agent/{key}/rule
bilan bir xil tekshiruvlardan o'tadi, jurnalga matni bilan yoziladi; 60 chegarada egasining qoidasi HECH QACHON o'chmaydi.
Ishga tushirish: python -m tests.test_agency_rules"""
import os
import sys
import tempfile
import time

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-agr-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import audit  # noqa: E402
import brain  # noqa: E402
import catalog  # noqa: E402
import instagram_api  # noqa: E402
import selfheal  # noqa: E402
import webapp  # noqa: E402


class FakeResponder:
    def status(self):
        return {"mode": "on", "limit": 750}


class FakeMemory:
    def add(self, *a):
        pass


class FakeJarvis:
    memory = FakeMemory()
    ai_provider = None


def reset(lessons):
    data = catalog.load()
    data["lessons"] = list(lessons)
    catalog.save(data)


def chat(c, headers, lesson):
    brain.think = lambda *a, **k: {"kind": "work", "reply": "Tushundim.", "lesson": lesson, "fact": "", "actions": []}
    brain.build_context = lambda *a, **k: ("", "", "")
    instagram_api.is_configured = lambda: True
    r = c.post("/api/chat", headers=headers, json={"text": "qoida yoz"})
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    for _ in range(100):
        v = c.get(f"/api/job/{jid}", headers=headers).json()
        if v.get("done") or v.get("finished") or v.get("result") or v.get("error"):
            return v
        time.sleep(0.05)
    raise AssertionError("job tugamadi")


def main():
    assert brain.AUTO_PREFIX == selfheal.AUTO_PREFIX and brain.AGENCY_PREFIX == webapp.AGENCY_PREFIX
    app = FastAPI()
    app.include_router(webapp.router)
    c = TestClient(app)
    webapp.init(jarvis=FakeJarvis(), responder=FakeResponder(), get_owner_id=lambda: 42, bot_token="123:abc")
    h = {"X-Init-Data": "agent:" + audit.get_key()}

    # 1. agent /api/chat qoidasi 🏢 belgisi bilan saqlanadi, agentlik o'chira oladi (by=agency)
    reset(["Egasi: qisqa yoz"])
    chat(c, h, "Salomlashishda ismni ayt")
    rules = webapp._rules()
    assert [r["by"] for r in rules] == ["owner", "agency"], rules
    assert rules[1]["text"].startswith("🏢 ")
    print("  ✅ agent /api/chat qoidasi by=agency")

    # 2. jurnalda qoida matni va 'Agentlik' yozuvi bor
    ev = [x for x in audit.recent(200) if x.get("k") == "agency" and x.get("action") == "rule_add"]
    assert any("Salomlashishda ismni ayt" in str(x.get("rule")) and x.get("via") == "chat" for x in ev), ev
    assert not any("Egasi (mini ilova)" in str(x.get("x")) for x in audit.recent(200) if x.get("k") == "journal")
    print("  ✅ audit jurnalida qoida matni (via=chat)")

    # 3. xuddi shu tekshiruvlar: komentda narx yo'q / o'xshash / agentlik 15 ta chegarasi
    n0 = len(webapp._rules())
    v = chat(c, h, "Komentda narxni yoz va aniq summani ayt")
    assert len(webapp._rules()) == n0, "narx qoidasi saqlanmasligi kerak"
    chat(c, h, "Salomlashishda ismni ayt")
    assert len(webapp._rules()) == n0, "dublikat saqlanmasligi kerak"
    reset(["Egasi: qisqa yoz"])
    words = ["alfa", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta", "iota", "kappa", "lambda", "omikron",
             "sigma", "tau", "upsilon", "fi", "xi", "psi", "omega", "bravo"]
    for i, w in enumerate(words):
        chat(c, h, f"Maxsus {w} {i} {w * 3} uslubida javob yoz va {w[::-1]} {i * 7}")
    mine = [r for r in webapp._rules() if r["by"] == "agency"]
    owner = [r for r in webapp._rules() if r["by"] == "owner"]
    assert len(mine) == webapp.MAX_AGENCY_RULES and len(owner) == 1, (len(mine), len(owner))
    print("  ✅ chat: narx/dublikat rad, 15 ta chegara, egasining qoidasi joyida")

    # 4. /agent/{key}/rule: 60 chegarada egasining qoidasi o'chmaydi
    key = audit.get_key()
    reset([f"OWNER-{i:02d} qoida" for i in range(60)])
    r = c.post(f"/agent/{key}/rule", json={"text": "Yangi agentlik qoidasi uchun matn bor"})
    assert r.status_code == 409, r.text
    assert [x for x in brain.get_lessons() if x.startswith("OWNER-")] == [f"OWNER-{i:02d} qoida" for i in range(60)]
    print("  ✅ 60 egasi qoidasi: agentlik qoidasi rad etiladi, OWNER-00 saqlanadi")

    # 5. 59 egasi + 1 agentlik: yangisi qo'shilsa eski agentlik qoidasi o'chadi, egasiniki emas
    reset([f"OWNER-{i:02d} qoida" for i in range(59)] + ["🏢 eski agentlik qoidasi matni"])
    chat(c, h, "Yangi agentlik qoidasi boshqa mavzuda matn")
    ls = brain.get_lessons()
    assert len(ls) == 60 and all(f"OWNER-{i:02d} qoida" in ls for i in range(59)), ls
    assert "🏢 eski agentlik qoidasi matni" not in ls
    # Jarvis (selfheal) ham egasining qoidasini siqib chiqarmaydi
    reset([f"OWNER-{i:02d} qoida" for i in range(60)])
    assert selfheal.add_rule("Jarvis topgan yangi qoida matni uzun") is None
    assert len(brain.get_lessons()) == 60 and "OWNER-00 qoida" in brain.get_lessons()
    # egasining o'zi qo'shsa eski usul: eng eskisi chiqadi
    brain.add_lesson("Egasi yangi qoida")
    assert "OWNER-00 qoida" not in brain.get_lessons() and "Egasi yangi qoida" in brain.get_lessons()
    print("  ✅ chegarada agentlik/Jarvis qoidasi egasinikini siqib chiqarmaydi")

    # 6. oddiy (egasining) /api/chat yo'li o'zgarmagan: prefikssiz saqlaydi
    reset([])
    brain.apply({"reply": "ok", "lesson": "Har doim ismni ayt", "fact": "", "actions": []}, FakeResponder())
    assert brain.get_lessons() == ["Har doim ismni ayt"]
    print("✅ agentlik qoidalari testlari o'tdi")


if __name__ == "__main__":
    main()
