"""
tests/test_hud_youtube.py (T-0031)
HUD'da YouTube komentlarini boshqarish bo'limi (Instagram/Facebook namunasida): HTML tuzilmasi va xavfsizlik qoidalari.
Ishga tushirish: python -m tests.test_hud_youtube
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
HTML = open(os.path.join(ROOT, "webapp", "index.html"), encoding="utf-8").read()

fails = []


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        fails.append(msg)


def main():
    # nav: aynan 6 tugma, YouTube uchun yangi tugma yo'q
    nav = re.search(r"<nav.*?</nav>", HTML, re.S).group(0)
    check(len(re.findall(r"<button", nav)) == 6, "nav'da aynan 6 tugma")
    # Komentlar ichida YouTube bloki
    inbox = re.search(r'<section class="view" id="v-inbox">.*?</section>', HTML, re.S).group(0)
    for i in ("ytcBox", "ytcSeg", "ytcGauge", "ytcLimitIn", "ytcQuota", "ytcPending", "ytcShort"):
        check(f'id="{i}"' in inbox, f"Komentlar ichida #{i}")
    check(all(f'data-m="{m}"' in re.search(r'id="ytcSeg".*?</div>', inbox, re.S).group(0) for m in ("on", "test", "off")),
          "rejim: YONIQ/TEST/O'CHIQ")
    # mavjud bloklar o'chmagan
    for i in ("modeSeg", "dmSeg", "chatSeg", "fbBox", "fbSeg", "tasksBox", "pending", "dmPending", "chatPending"):
        check(f'id="{i}"' in inbox, f"mavjud #{i} saqlangan")
    # YouTube ko'rinishidan kirish
    yt = re.search(r'<section class="view" id="v-yt">.*?</section>', HTML, re.S).group(0)
    check('id="ytcEntry"' in yt and "openYtc()" in yt, "YouTube ko'rinishida boshqaruvga kirish kartasi")
    for i in ("ytBox", "ytBestCard", "ytTopicCard", "ytCompCard"):
        check(f'id="{i}"' in yt, f"statistika #{i} saqlangan")
    # API yo'llari
    for u in ("/api/youtube/comments'", "/api/youtube/comments/mode", "/api/youtube/comments/limit", "/api/youtube/comments/'+encodeURIComponent"):
        check(u in HTML, f"HUD {u} ni chaqiradi")
    # founder_ok: faqat yuborishda, faqat tasdiq dialogidan keyin
    fn = re.search(r"async function ytcAct\(.*?\n}\n", HTML, re.S).group(0)
    check(fn.count("founder_ok:true") == 1 and "action==='send'?{action,text,founder_ok:true}:{action,text}" in fn,
          "founder_ok faqat 'send' da")
    check(fn.index("confirm(") < fn.index("founder_ok"), "yuborishdan oldin tasdiq oynasi")
    check("founder_ok" not in HTML.replace(fn, ""), "founder_ok boshqa joyda yo'q")
    check("hide" not in fn, "YouTube'da 'yashirish' yo'q (API qo'llamaydi)")
    # narx yozilmaydi
    check("O'z javobingiz (ixtiyoriy, narxsiz)" in HTML and "narx yozmaydi" in HTML, "narxsiz eslatmalar")
    # nishon (badge) YouTube navbatini ham sanaydi
    check("IG_N+YTC_N" in HTML and HTML.count("+YTC_N") >= 3, "badge/home 'sizni kutyapti' YouTube navbatini sanaydi")
    # JS sintaksisi
    import shutil, subprocess, tempfile
    node = shutil.which("node")
    if node:
        js = "\n".join(re.findall(r"<script>(.*?)</script>", HTML, re.S))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(js)
        r = subprocess.run([node, "--check", f.name], capture_output=True, text=True)
        os.unlink(f.name)
        check(r.returncode == 0, "HUD JS sintaksisi to'g'ri " + r.stderr[:200])
    if fails:
        print("\nFAIL:", fails)
        sys.exit(1)
    print("\n✅ HUD YouTube boshqaruvi")


if __name__ == "__main__":
    main()
