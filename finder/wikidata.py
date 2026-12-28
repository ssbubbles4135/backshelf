"""Film facts from Wikidata, which is open data and needs no API key.

Films are identified by Wikidata id ("qid"). Lookups are cached in the store.
"""
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

USER_AGENT = "backshelf/0.1 (film recommendations)"
MONTH = 30 * 86400
CHUNK = 120
FACTS = "facts3:"  # raise the number when the shape of a cached film changes
RETRY_WAITS = (0.5, 1.5)
BUSY = (429, 500, 502, 503, 504)
_slots = threading.Semaphore(4)  # Wikidata allows five parallel queries per client

PEOPLE = {"P57": "directors", "P58": "writers", "P344": "cinematographers", "P86": "composers", "P161": "cast"}
LINKS = dict(PEOPLE, P136="genres", P495="countries", P179="series")
LABELS = ('OPTIONAL{?%s rdfs:label ?en FILTER(LANG(?en)="en")} '
          'OPTIONAL{?%s rdfs:label ?mul FILTER(LANG(?mul)="mul")}')


class WikidataError(Exception):
    pass


def _open(url, data=None):
    """Fetch JSON, retrying the brief outages Wikidata has under load."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    for wait in (*RETRY_WAITS, None):
        try:
            with _slots, urllib.request.urlopen(req, timeout=20) as res:
                return json.load(res)
        except (OSError, ValueError) as e:
            busy = not isinstance(e, urllib.error.HTTPError) or e.code in BUSY
            if wait is None or not busy:
                raise WikidataError(f"Wikidata request failed: {e}")
            if isinstance(e, urllib.error.HTTPError) and (e.headers.get("Retry-After") or "").isdigit():
                wait = min(int(e.headers["Retry-After"]), 10)
            time.sleep(wait)


def sparql(query):
    body = urllib.parse.urlencode({"query": query, "format": "json"}).encode()
    rows = _open("https://query.wikidata.org/sparql", body)["results"]["bindings"]
    return [{k: v["value"].replace("http://www.wikidata.org/entity/", "").replace("http://www.wikidata.org/prop/direct/", "")
             for k, v in row.items()} for row in rows]


def optional(fn, *args):
    """Run a lookup that only widens the choice of films. If it fails, carry on without it."""
    try:
        return fn(*args)
    except WikidataError as e:
        print("Skipped:", e, file=sys.stderr)
        return None


def _chunks(items, size=CHUNK):
    items = list(items)
    return [items[i:i + size] for i in range(0, len(items), size)]


def _parallel(fn, parts):
    if len(parts) < 2:
        return [fn(p) for p in parts]
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(fn, parts))


def _literal(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ") + '"'


def _qids(ids):
    return " ".join("wd:" + i for i in ids if re.fullmatch(r"Q\d+", i))


def _resolve_ids(store, prefix, prop, values):
    """Map external ids to qids. Misses are cached too, as an empty string."""
    values = set(values)
    known = store.get_many([prefix + v for v in values], MONTH)
    missing = [v for v in values if prefix + v not in known]

    def look_up(part):
        marks = " ".join(_literal(v) for v in part)
        rows = sparql(f"SELECT ?f ?v WHERE {{ VALUES ?v {{ {marks} }} ?f wdt:{prop} ?v }}")
        found = {prefix + v: "" for v in part}
        found.update((prefix + r["v"], r["f"]) for r in rows)
        store.put_many(found)
        return found

    for found in _parallel(look_up, _chunks(missing, 150)):
        known.update(found)
    return {v: known.get(prefix + v) or None for v in values}


def resolve_slugs(store, slugs):
    return _resolve_ids(store, "slug:", "P6127", [s for s in slugs if s and re.fullmatch(r"[a-z0-9-]+", s)])


def resolve_tmdb(store, ids):
    return _resolve_ids(store, "tmdb:", "P4947", [i for i in ids if i and i.isdigit()])


def resolve_titles(store, films):
    """Map (title, year) to qid for export rows, which carry no external ids."""
    key = lambda f: f"title:{f[0].lower()}|{f[1]}"
    films = set(films)
    known = store.get_many([key(f) for f in films], MONTH)
    missing = [f for f in films if key(f) not in known]

    def look_up(part):
        marks = " ".join(f"{_literal(t)}@{lang}" for t in {f[0] for f in part} for lang in ("en", "mul"))
        rows = sparql(f"""SELECT DISTINCT ?f ?l ?y ?s WHERE {{ VALUES ?l {{ {marks} }} ?f rdfs:label ?l; wdt:P6127 ?slug;
            wdt:P577 ?d; wikibase:sitelinks ?s. BIND(YEAR(?d) AS ?y) }}""")
        found = {}
        for title, year in part:
            hits = [r for r in rows if r["l"] == title and (year is None or abs(int(r["y"]) - year) <= 1)]
            hits.sort(key=lambda r: (year is not None and abs(int(r["y"]) - year), -int(r["s"])))
            found[key((title, year))] = hits[0]["f"] if hits else ""
        store.put_many(found)
        return found

    for found in _parallel(look_up, _chunks(missing, 60)):
        known.update(found)
    return {f: known.get(key(f)) or None for f in films}


def _labels(store, qids):
    known = store.get_many(["label:" + q for q in qids], 3 * MONTH)
    missing = [q for q in qids if "label:" + q not in known]

    def look_up(part):
        rows = sparql(f"SELECT ?x ?en ?mul WHERE {{ VALUES ?x {{ {_qids(part)} }} {LABELS % ('x', 'x')} }}")
        found = {"label:" + r["x"]: r.get("en") or r.get("mul") or "" for r in rows}
        store.put_many(found)
        return found

    for found in _parallel(look_up, _chunks(missing, 300)):
        known.update(found)
    return {q: known.get("label:" + q) or "" for q in qids}


def film_facts(store, qids, partial=False):
    """Return {qid: film}. With partial=True, films whose lookup fails are left out."""
    qids = {q for q in qids if q}
    known = store.get_many([FACTS + q for q in qids], MONTH)
    missing = [q for q in qids if FACTS + q not in known]

    def look_up(part):
        props = " ".join("wdt:" + p for p in [*LINKS, "P2047", "P6127", "P577", "P166", "P4947"])
        rows = sparql(f"""SELECT ?f ?p ?v WHERE {{ VALUES ?f {{ {_qids(part)} }}
            VALUES ?p {{ {props} wikibase:sitelinks }} ?f ?p ?v }}""")
        titles = _labels(store, part)
        films = {q: {"qid": q, "title": titles[q], "year": None, "slug": None, "tmdb": None, "runtime": None, "fame": 0, "awards": 0,
                     **{name: [] for name in LINKS.values()}} for q in part}
        for r in rows:
            film, p, v = films[r["f"]], r["p"], r["v"]
            if p in LINKS:
                if re.fullmatch(r"Q\d+", v) and v not in film[LINKS[p]]:
                    film[LINKS[p]].append(v)
            elif p == "P577" and re.match(r"\d{4}-", v):
                film["year"] = min(film["year"] or 9999, int(v[:4]))
            elif p == "P2047":
                film["runtime"] = film["runtime"] or round(float(v))
            elif p == "P6127":
                film["slug"] = film["slug"] or v
            elif p == "P4947":
                film["tmdb"] = film["tmdb"] or v
            elif p == "P166":
                film["awards"] += 1
            elif p.endswith("sitelinks"):
                film["fame"] = int(v)
        for film in films.values():
            film["cast"] = film["cast"][:12]
        found = {FACTS + q: f for q, f in films.items()}
        store.put_many(found)
        return found

    job = (lambda part: optional(look_up, part) or {}) if partial else look_up
    for found in _parallel(job, _chunks(missing)):
        known.update(found)
    return {f["qid"]: f for f in known.values() if f.get("title")}


def names(store, films, fields=tuple(LINKS.values())):
    """Readable names for the people, genres and countries in these films."""
    return _labels(store, {q for f in films for field in fields for q in f[field] if re.fullmatch(r"Q\d+", q)})


def _cached_candidates(store, key, query):
    hit = store.get(key, 7 * 86400)
    if hit is None:
        hit = list(dict.fromkeys(r["f"] for r in sparql(query)))
        store.put_many({key: hit})
    return hit


def films_by_people(store, people, prop, min_fame, limit=150):
    people = sorted(people)
    if not people:
        return []
    return _cached_candidates(store, f"by:{prop}:{min_fame}:{','.join(people)}", f"""SELECT DISTINCT ?f ?s WHERE {{
        VALUES ?p {{ {_qids(people)} }} ?f wdt:{prop} ?p; wdt:P6127 ?slug; wikibase:sitelinks ?s.
        FILTER(?s >= {min_fame}) }} ORDER BY DESC(?s) LIMIT {limit}""")


def films_by_genres(store, genres, min_fame, limit=60):
    """Films that carry every one of these genres."""
    match = " ".join(f"wdt:P136 wd:{g};" for g in sorted(genres))
    return _cached_candidates(store, f"genre:{min_fame}:{','.join(sorted(genres))}", f"""SELECT DISTINCT ?f ?s WHERE {{
        ?f {match} wdt:P6127 ?slug; wikibase:sitelinks ?s. FILTER(?s >= {min_fame}) }} ORDER BY DESC(?s) LIMIT {limit}""")


def search(store, text):
    """Title search for the top four picker."""
    text = re.sub(r"[^\w\s'’&.-]", " ", text).strip()[:80]
    if len(text) < 2:
        return []
    key = "search:" + text.lower()
    ids = store.get(key, MONTH)
    if ids is None:
        def ask(term):
            url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode({
                "action": "query", "list": "search", "format": "json", "srlimit": 15,
                "srsearch": f"{term} haswbstatement:P6127"})
            return [h["title"] for h in _open(url).get("query", {}).get("search", [])]
        ids = list(dict.fromkeys(i for hits in _parallel(ask, [text, text + "*"]) for i in hits))
        store.put_many({key: ids})
    words = text.lower().split()
    films = [f for f in film_facts(store, ids).values() if all(w in f["title"].lower() for w in words)]
    films.sort(key=lambda f: (not f["title"].lower().startswith(text.lower()), -f["fame"]))
    return [{"qid": f["qid"], "title": f["title"], "year": f["year"]} for f in films[:7]]
