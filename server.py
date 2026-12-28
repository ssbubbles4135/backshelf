"""Backshelf web server. Run `python3 server.py`, then open http://localhost:8420"""
import json
import os
import sys
import threading
import time
import traceback
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from finder import engine, letterboxd, wikidata
from finder.store import Store

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", 8420))
HOST = os.environ.get("HOST", "127.0.0.1")  # a hosting service needs 0.0.0.0
DATA = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
CLIENT_HEADER = os.environ.get("CLIENT_IP_HEADER", "")  # where the host's proxy puts the visitor's address
MAX_BODY = 12 * 1024 * 1024
MAX_FILMS = 20000
LIMITS = {"/api/recommend": (30, 150), "/api/export": (20, 60), "/api/search": (120, 600), "/api/wall": (60, 600)}  # a minute: each visitor, everyone
HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Robots-Tag": "noindex",  # remove once the site is ready for search engines
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data: https://image.tmdb.org https://www.themoviedb.org; "
                               "style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
                               "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
}
STATIC = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"), "/app.js": ("app.js", "text/javascript")}

with open(os.path.join(ROOT, "seeds.json")) as f:
    STARTERS = json.load(f)
SEEDS = STARTERS["members"] + STARTERS["well_known"]


class Limiter:
    """Counts requests over the last minute, for each visitor and for everyone together."""

    def __init__(self, limits):
        self.limits, self.lock = limits, threading.Lock()
        self.hits = defaultdict(deque)

    def allow(self, path, visitor):
        if path not in self.limits:
            return True
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 5000:
                self.hits = defaultdict(deque, {k: v for k, v in self.hits.items() if v and v[-1] > now - 60})
            queues = [(self.hits[path, who], most) for who, most in zip((visitor, None), self.limits[path])]
            for queue, _ in queues:
                while queue and queue[0] <= now - 60:
                    queue.popleft()
            if any(len(queue) >= most for queue, most in queues):
                return False
            for queue, _ in queues:
                queue.append(now)
        return True


def clean_export(data):
    """Check an export the browser sends back before the engine trusts its shape."""
    if not data:
        return None
    films = [{"title": str(f["title"])[:300], "year": f["year"] if isinstance(f["year"], int) else None,
              "rating": float(f["rating"]) if f["rating"] is not None else None,
              "liked": bool(f["liked"]), "favourite": bool(f["favourite"])} for f in data["films"][:MAX_FILMS]]
    watchlist = [{"title": str(f["title"])[:300], "year": f["year"] if isinstance(f["year"], int) else None}
                 for f in data["watchlist"][:MAX_FILMS]]
    return {"films": films, "watchlist": watchlist}


class Handler(BaseHTTPRequestHandler):
    store = None
    timeout = 30  # drop connections that stall
    limiter = Limiter(LIMITS)
    slots = threading.BoundedSemaphore(6)  # how many uploads and lookups run at once

    def allowed(self, path):
        visitor = self.headers.get(CLIENT_HEADER) if CLIENT_HEADER else None
        if self.limiter.allow(path, visitor or self.client_address[0]):
            return True
        self.send(429, {"error": "That’s a lot of requests at once. Wait a minute, then try again."})
        return False

    def send(self, status, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def guarded(self, work):
        """Run a request, turning failures into messages the page can show."""
        try:
            self.send(200, work())
        except letterboxd.LetterboxdError as e:
            self.send(400, {"error": str(e)})
        except wikidata.WikidataError as e:
            print(e, file=sys.stderr)
            self.send(502, {"error": "Film data from Wikidata isn’t responding. Try again in a minute."})
        except (AttributeError, KeyError, TypeError, ValueError):
            traceback.print_exc()
            self.send(400, {"error": "Something in that request couldn’t be read. Reload the page and try again."})

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in STATIC:
            name, kind = STATIC[url.path]
            with open(os.path.join(ROOT, "static", name), "rb") as f:
                return self.send(200, f.read(), kind)
        if not self.allowed(url.path):
            return
        if url.path == "/api/wall":
            return self.guarded(lambda: engine.wall(self.store, SEEDS))
        if url.path == "/api/search":
            text = parse_qs(url.query).get("q", [""])[0]
            return self.guarded(lambda: wikidata.search(self.store, text))
        self.send(404, {"error": "Not found."})

    do_HEAD = do_GET

    def do_POST(self):
        size = self.headers.get("Content-Length") or "0"
        if not size.isdigit():
            return self.send(400, {"error": "Something in that request couldn’t be read. Reload the page and try again."})
        if int(size) > MAX_BODY:
            return self.send(413, {"error": "That file is over 12 MB, which is larger than a Letterboxd export should be."})
        if not self.allowed(urlsplit(self.path).path):
            return
        if not self.slots.acquire(timeout=20):
            return self.send(503, {"error": "Backshelf is busy right now. Try again in a minute."})
        try:
            self.answer(self.rfile.read(int(size)))
        finally:
            self.slots.release()

    def answer(self, body):
        kind = self.headers.get("Content-Type", "")
        url = urlsplit(self.path)
        if url.path == "/api/export" and kind == "application/zip":
            return self.guarded(lambda: letterboxd.parse_export(body))
        if url.path == "/api/export" and kind == "text/csv":
            name = parse_qs(url.query).get("name", [""])[0]
            return self.guarded(lambda: letterboxd.parse_csv(body, name))
        if self.path == "/api/recommend" and kind == "application/json":
            return self.guarded(lambda: self.recommend(json.loads(body)))
        self.send(404, {"error": "Not found."})

    def recommend(self, req):
        return engine.recommend(
            self.store,
            letterboxd.clean_username(req.get("username")),
            favourites=[str(q) for q in req.get("favourites", [])][:4],
            compare=[letterboxd.clean_username(u) for u in req.get("compare", [])][:10],
            seen=[str(s) for s in req.get("seen", [])][:2000],
            export=clean_export(req.get("export")),
            passed=[str(s) for s in req.get("passed", [])][:400],
            seeds=SEEDS,
            well_known=STARTERS["well_known"],
        )

    def log_message(self, fmt, *args):
        print(self.command, urlsplit(self.path).path, args[1] if len(args) > 1 else "")


def warm_up(store):
    """Load the starter profiles in the background so the first visitor waits less."""
    try:
        engine.warm(store, SEEDS)
    except wikidata.WikidataError as e:
        print("Warm-up skipped:", e, file=sys.stderr)


if __name__ == "__main__":
    Handler.store = Store(os.path.join(DATA, "backshelf.db"))
    threading.Thread(target=warm_up, args=[Handler.store], daemon=True).start()
    print(f"Backshelf is running at http://localhost:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
