"""01.12: zaxira Groq mijozga yozmaydi. Gemini limiti tugasa komment kutadi (urinish oshmaydi)."""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="jarvis-bk-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai.base import AIError  # noqa: E402
from ai.fallback import FallbackProvider  # noqa: E402
import auto_reply  # noqa: E402


class Gem:
    name, primary = "Gemini", True
    def __init__(self, ok): self.ok = ok
    def generate_json(self, s, m, t=0.9):
        if not self.ok:
            raise AIError("429 limit")
        return {"reply": "gemini"}


class Groq:
    name = "Groq"
    def generate_json(self, s, m, t=0.9): return {"reply": "groq"}


def main():
    ai = FallbackProvider([Gem(False), Groq()])
    assert ai.generate_json("s", "m")["reply"] == "groq"                        # egasi bilan suhbat: zaxira ishlaydi
    ai = FallbackProvider([Gem(False), Groq()])
    try:
        auto_reply._customer_json(ai, "s", "m", 0.9)
        raise SystemExit("Groq mijozga yozib yubordi")
    except AIError as e:
        assert getattr(e, "waiting", False), e
    ai = FallbackProvider([Gem(False), Gem(True), Groq()])                      # ikkinchi Gemini kaliti
    assert auto_reply._customer_json(ai, "s", "m", 0.9)["reply"] == "gemini"
    print("✅ Mijozga faqat Gemini yozadi; limit tugasa kutadi; qo'shimcha Gemini kaliti ishlaydi")


if __name__ == "__main__":
    main()
