"""Posters and similar films from TMDB. Optional: without a key, the app runs on Wikidata alone.

The key is read from the TMDB_KEY environment variable or the project's .env file.
It stays on the server and is never sent to the page.
"""
import datetime
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest

API = "https://api.themoviedb.org/3"
ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
MONTH = 30 * 86400
POSTER = re.compile(r"/[\w-]+\.(jpg|png)")


class TmdbError(Exception):
    pass


class KeyRejected(TmdbError):
    pass


def key():
    """Read afresh each time, so adding a key doesn't need a restart."""
    if os.environ.get("TMDB_KEY"):
        return os.environ["TMDB_KEY"].strip()
    try:
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                name, _, value = line.partition("=")
                if name.strip() == "TMDB_KEY":
                    return value.strip().strip("\"'")
    except OSError:
        pass
    return ""


def _open(path, **params):
    secret, headers, url = key(), {"Accept": "application/json", "User-Agent": "backshelf/0.1"}, API + path
    if len(secret) > 40:  # the long read access token goes in a header, the short key in the address
        headers["Authorization"] = "Bearer " + secret
    else:
        params["api_key"] = secret
    if params:
        url += "?" + urllib.parse.urlencode(params)
    for wait in (1, None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as res:
                return json.load(res)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise KeyRejected("TMDB rejected the key")
            if e.code == 404:
                return {}
            if wait is None or e.code not in (429, 500, 502, 503, 504):
                raise TmdbError(f"TMDB request failed: code {e.code}")
        except (OSError, ValueError) as e:
            if wait is None:
                raise TmdbError(f"TMDB request failed: {type(e).__name__}")
        time.sleep(wait)


def _summary(movie):
    image = lambda field: movie.get(field) if POSTER.fullmatch(movie.get(field) or "") else ""
    return {"poster": image("poster_path"), "backdrop": image("backdrop_path"), "overview": movie.get("overview") or "",
            "rating": movie.get("vote_average") or 0, "votes": movie.get("vote_count") or 0}


def _fetch(store, prefix, ids, look_up, name=str):
    """Return {id: value}, asking TMDB only for what isn't cached. Single failures are skipped."""
    ids = list(dict.fromkeys(i for i in ids if i and (name is not str or i.isdigit())))
    saved = store.get_many([prefix + name(i) for i in ids], MONTH)
    known = {i: saved[prefix + name(i)] for i in ids if prefix + name(i) in saved}

    def one(i):
        try:
            return i, look_up(i)
        except KeyRejected:
            raise
        except TmdbError as e:
            print("Skipped:", e, file=sys.stderr)
            return i, None

    with ThreadPoolExecutor(6) as pool:
        fresh = {i: v for i, v in pool.map(one, [i for i in ids if i not in known]) if v is not None}
    store.put_many({prefix + name(i): v for i, v in fresh.items()})
    return {**known, **fresh}


def similar(store, ids):
    """Return {id: [tmdb id, ...]}, best matches first, leaving out films TMDB's users rate poorly."""
    summaries = {}

    def look_up(i):
        good = []
        for m in _open(f"/movie/{i}/recommendations").get("results", []):
            if m.get("vote_count", 0) >= 50 and m.get("vote_average", 0) < 5.5:
                continue
            good.append(str(m["id"]))
            summaries["movie2:" + str(m["id"])] = _summary(m)
        return good

    found = _fetch(store, "similar:", ids, look_up)
    store.put_many(summaries)
    return found


def movies(store, ids):
    """Return {id: {poster, backdrop, overview, rating, votes}}. Anything a film lacks is empty."""
    return _fetch(store, "movie2:", ids, lambda i: _summary(_open(f"/movie/{i}")))


def details(store, ids):
    """Like movies(), with "keywords" and the top billed "cast" as [person id, name] pairs."""
    def look_up(i):
        movie = _open(f"/movie/{i}", append_to_response="credits,keywords")
        return dict(_summary(movie),
                    keywords=[k["name"] for k in movie.get("keywords", {}).get("keywords", [])],
                    cast=[[a["id"], a["name"]] for a in movie.get("credits", {}).get("cast", [])[:5]])
    return _fetch(store, "about:", ids, look_up)


def wall(store):
    """Posters for the front page: popular films from the last two years, alternating with the
    best-known films of earlier decades. A new mix is drawn each day."""
    saved = store.get("wall", 86400)
    if saved or not key():
        return saved or []
    today = datetime.date.today()
    ago = lambda days: today - datetime.timedelta(days)
    # Most rated, not TMDB's "popularity", which follows a few days of buzz and turns up obscure films
    asks = [{"sort_by": "vote_count.desc", "vote_average.gte": low, "primary_release_date.gte": start, "primary_release_date.lte": end}
            for low, start, end in [(6, ago(270), today), (6, ago(730), ago(271))]
            + [(7, f"{y}-01-01", f"{y + 9}-12-31") for y in range(1970, 2020, 10)]]
    try:
        with ThreadPoolExecutor(4) as pool:
            found = [[p for p in (_summary(m)["poster"] for m in page.get("results", [])) if p]
                     for page in pool.map(lambda a: _open("/discover/movie", **a), asks)]
    except TmdbError as e:
        print("Skipped:", e, file=sys.stderr)
        return store.get("wall", 5 * MONTH) or []
    draw = lambda posters, count: random.sample(posters, min(count, len(posters)))
    new = draw(draw(found[0], 6) + draw(found[1], 6), 12)
    old = draw([p for decade in found[2:] for p in draw(decade, 3)], 12)
    posters = list(dict.fromkeys(p for pair in zip_longest(new, old) for p in pair if p))
    if posters:
        store.put_many({"wall": posters})
    return posters


def find(store, films):
    """Return {(title, year): tmdb id}. Letterboxd takes its titles from TMDB, so only exact titles count."""
    def look_up(film):
        title, year = film
        results = _open("/search/movie", query=title, **({"year": year} if year else {})).get("results", [])
        hits = [m for m in results if title.lower() in (m.get("title", "").lower(), m.get("original_title", "").lower())
                and (not year or abs(int((m.get("release_date") or "0")[:4]) - year) <= 1)]
        return str(hits[0]["id"]) if hits else ""
    return {f: i for f, i in _fetch(store, "find:", films, look_up, lambda f: f"{f[0].lower()}|{f[1]}").items() if i}
