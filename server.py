"""Shifrlangan saytni xotirada ochib beradi va javobni Telegramga yuboradi."""
import hashlib, io, json, os, threading, time, urllib.request, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.fernet import Fernet

SLUG = "/" + os.environ["SITE_SLUG"].strip("/")
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "site.enc"), "rb") as f:
    z = zipfile.ZipFile(io.BytesIO(Fernet(os.environ["SITE_KEY"].encode()).decrypt(f.read())))
FILES = {n: z.read(n) for n in z.namelist()}
TAGS = {n: '"%s"' % hashlib.sha256(b).hexdigest()[:16] for n, b in FILES.items()}
TYPES = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8", "jpg": "image/jpeg",
         "webp": "image/webp", "mp3": "audio/mpeg", "woff2": "font/woff2", "txt": "text/plain; charset=utf-8"}
TEXT = {"sinov": "Sinov xabari: saytdagi javob shu yerga keladi.", "ha": "❤️ Nafosat «Ha» ni bosdi. Xat ochildi.", "yoq": "Nafosat «Yo‘q» ni bosdi."}
lock, sent = threading.Lock(), []


def telegram(text):
    body = json.dumps({"chat_id": os.environ["TG_CHAT"], "text": text}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{os.environ['TG_TOKEN']}/sendMessage",
                                 data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status == 200


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def out(self, code, body=b"", ctype="text/plain", extra=()):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", ctype)
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/health":
            return self.out(200, b"ok")
        if p == SLUG:
            return self.out(302, extra=[("Location", SLUG + "/")])
        name = p[len(SLUG) + 1:] or "index.html" if p.startswith(SLUG + "/") else None
        if name not in FILES:
            return self.out(404)
        head = [("Cache-Control", "no-cache"), ("ETag", TAGS[name])]
        if self.headers.get("If-None-Match") == TAGS[name]:
            return self.out(304, extra=head)
        self.out(200, FILES[name], TYPES[name.rsplit(".", 1)[-1]], head)

    do_HEAD = do_GET

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if self.path != SLUG + "/javob" or not 0 < n < 200:
            self.close_connection = True
            return self.out(404)
        try:
            text = TEXT[json.loads(self.rfile.read(n))["a"]]
        except (ValueError, KeyError, TypeError):
            return self.out(400)
        with lock:  # bir soatda ko'pi bilan 30 ta xabar
            now = time.time()
            sent[:] = [t for t in sent if now - t < 3600]
            if len(sent) >= 30:
                return self.out(429)
            sent.append(now)
        try:
            ok = telegram(text)
        except Exception as e:  # noqa: BLE001
            print("Telegram xatosi:", type(e).__name__, getattr(e, "code", ""), flush=True)
            ok = False
        print("Javob yuborildi" if ok else "Javob yuborilmadi", flush=True)
        self.out(204 if ok else 502)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("Tayyor:", len(FILES), "fayl", flush=True)
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), H).serve_forever()
