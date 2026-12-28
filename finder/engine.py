"""Turns a member's films into a taste profile, then into picks with reasons.

1. Each film gets a weight: how far above or below the member's own average it
   sits, with extra for likes and a lot extra for their top four.
2. Weights add up into an affinity for each director, writer, genre, decade, etc.
3. Unseen films are scored on those affinities, plus ratings from people whose
   taste is close, shared lead actors and moods, and how widely seen they are.
4. mix.py chooses four of them, each for a different reason, and a varied rest.
"""
import datetime
import math
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import letterboxd, mix, tmdb, wikidata

FAVOURITE_WEIGHT = 3.0
LIST_WEIGHT = 0.8  # on a "best of" list
FAVOURITE_LIST_WEIGHT = 1.5  # on a list called "favourites" or "all time"
TRAITS = {  # how much each kind of match counts, and whether to use the best match or the average
    "directors": (2.2, max),
    "writers": (1.2, max),
    "cinematographers": (1.0, max),
    "composers": (0.5, max),
    "cast": (0.8, max),
    "genres": (1.6, None),
    "countries": (0.5, max),
    "decade": (0.5, max),
}
PERSON_REASON = {"writers": "Written by", "cinematographers": "Shot by", "composers": "Scored by", "cast": "Stars"}
# Wikidata has hundreds of overlapping genre labels. Each is folded into the familiar
# genres whose keyword it contains; labels that match nothing ("flashback film") are dropped.
GENRES = {
    "science fiction": "Science fiction", "cyberpunk": "Science fiction", "dystopia": "Science fiction",
    "horror": "Horror", "slasher": "Horror", "thriller": "Thriller", "crime": "Crime", "gangster": "Crime",
    "heist": "Crime", "noir": "Noir", "mystery": "Mystery", "comedy": "Comedy", "satir": "Satire",
    "romance": "Romance", "romantic": "Romance", "action": "Action", "adventure": "Adventure",
    "fantasy": "Fantasy", "superhero": "Superhero", "war film": "War", "anti-war": "War", "western": "Western",
    "musical": "Musical", "documentary": "Documentary", "anima": "Animation", "anime": "Animation",
    "samurai": "Samurai", "jidaigeki": "Samurai", "martial arts": "Martial arts", "wuxia": "Martial arts",
    "coming-of-age": "Coming of age", "teen": "Coming of age", "historical": "Historical", "period": "Historical",
    "biographical": "Biographical", "epic": "Epic", "political": "Political", "spy": "Spy", "sport": "Sports",
    "lgbt": "LGBTQ", "surreal": "Surreal", "experimental": "Experimental", "family": "Family",
    "children": "Family", "christmas": "Christmas", "drama": "Drama",
}
PICKS = 18  # shown below the four
PEOPLE_SHOWN = 8
WELL_KNOWN_SHOWN = 2  # the rest of the matches are ordinary members
SIMILAR_SOURCES = 20  # how many of the member's best-liked films to look up on TMDB
SIMILAR_WEIGHT = 2.5
NO_AWARDS = 0.4  # how far a TMDB suggestion counts for a film that has won nothing; TMDB pairs by audience, not by quality
SHORTLIST = 60  # how many films per ranking get their TMDB details checked
LOVED = 40  # how many of the member's best-liked films set their favourite actors and moods
QUALITY_WEIGHT = 1.0  # points gained or lost per point of audience score above or below 6.8
SERIES_YEARS = 10
NOT_A_SERIES = re.compile(r"\b(greatest|best|top|list)\b", re.I)
MAX_EXPORT_FILMS = 400
MAX_TITLE_SEARCHES = 80  # on TMDB, for each request


def baseline(films):
    """A member's average rating, pulled toward 3.25 when there is little to go on."""
    rated = [f["rating"] for f in films if f.get("rating") is not None]
    return (3.25 * 5 + sum(rated)) / (5 + len(rated))


def film_weight(film, base):
    if film.get("rating") is not None:
        weight = film["rating"] - base + (0.5 if film.get("liked") else 0)
    else:
        weight = 0.9 if film.get("liked") else 0.0  # watching something says nothing about liking it
    return max(weight, FAVOURITE_WEIGHT) if film.get("favourite") else weight


def traits(film):
    for kind in TRAITS:
        if kind == "decade":
            if film["year"]:
                yield kind, str(film["year"] // 10 * 10)
        else:
            for value in film[kind]:
                yield kind, value


def affinities(weights, facts):
    total, count = defaultdict(float), Counter()
    for qid, weight in weights.items():
        if not weight:
            continue
        for trait in traits(facts[qid]):
            total[trait] += weight
            count[trait] += 1
    return {t: total[t] / math.sqrt(count[t] + 1) for t in total}


def familiar_genres(label):
    label = label.lower()
    return list(dict.fromkeys(genre for word, genre in GENRES.items() if word in label))


def describe(store, qids, genre_ids, partial=False):
    """Film facts with familiar genres. Notes in genre_ids which Wikidata genres stand behind each one."""
    films = wikidata.film_facts(store, qids, partial)
    labels = wikidata.names(store, list(films.values()), ["genres"])
    out = {}
    for qid, film in films.items():
        genres = []
        for g in film["genres"]:
            matched = familiar_genres(labels.get(g, ""))
            genres += matched
            if len(matched) == 1:
                genre_ids[matched[0]][g] += 1
        out[qid] = dict(film, genres=list(dict.fromkeys(genres)))
    return out


def genre_rarity(films):
    """Common genres such as drama say little about taste, so they count for less."""
    seen = Counter(g for f in films for g in f["genres"])
    return {g: math.log(1 + len(films) / n) for g, n in seen.items()}


def top(aff, kind, n, floor=0.0):
    rows = [(value, score) for (k, value), score in aff.items() if k == kind and score > floor]
    return [v for v, _ in sorted(rows, key=lambda r: (-r[1], r[0]))[:n]]


def content_score(film, aff, rarity):
    """Return (score, {kind: (contribution, best matching value)})."""
    parts = {}
    for kind, (importance, combine) in TRAITS.items():
        values = [str(film["year"] // 10 * 10)] if kind == "decade" and film["year"] else film.get(kind) or []
        scored = [(aff.get((kind, v), 0.0) * (rarity.get(v, 1.0) if kind == "genres" else 1.0), v) for v in values]
        if not scored:
            continue
        best = max(scored)
        amount = best[0] if combine else sum(s for s, _ in scored) / math.sqrt(len(scored))
        parts[kind] = (importance * math.tanh(amount / 2), best[1])
    acclaim = 0.25 * math.log1p(film["awards"]) + 0.2 * math.log1p(film["fame"])
    return sum(p[0] for p in parts.values()) + acclaim, parts


def similarity(a, b):
    """Cosine similarity of two affinity maps, with each trait kind weighted."""
    weigh = lambda aff: {t: s * TRAITS[t[0]][0] for t, s in aff.items()}
    a, b = weigh(a), weigh(b)
    dot = sum(s * b[t] for t, s in a.items() if t in b)
    size = math.sqrt(sum(s * s for s in a.values())) * math.sqrt(sum(s * s for s in b.values()))
    return dot / size if size else 0.0


def stars(rating):
    return "★" * int(rating) + ("½" if rating % 1 else "")


def _other_spellings(store, titles):
    """Find films Wikidata titles differently, such as "Kill Bill: Vol. 1", by Letterboxd address and then on TMDB."""
    by_slug = wikidata.resolve_slugs(store, {s for t, y in titles for s in letterboxd.slugs(t, y)})
    facts = wikidata.film_facts(store, {q for q in by_slug.values() if q}, True)
    fits = lambda q, year: q in facts and (not year or abs((facts[q]["year"] or 0) - year) <= 1)
    found = {(t, y): q for t, y in titles for q in [by_slug.get(s) for s in letterboxd.slugs(t, y)][::-1] if fits(q, y)}
    left = sorted((f for f in titles if f not in found), key=str)[:MAX_TITLE_SEARCHES]
    if left and tmdb.key():
        try:
            ids = tmdb.find(store, left)
            qids = wikidata.resolve_tmdb(store, set(ids.values()))
            found.update({f: qids[i] for f, i in ids.items() if qids.get(i)})
        except (tmdb.TmdbError, wikidata.WikidataError) as e:  # these films just stay unmatched
            print("Skipped:", e, file=sys.stderr)
    return found


def attach_ids(store, films):
    """Give each film its Wikidata id, using whichever identifier it came with."""
    by_slug = wikidata.resolve_slugs(store, [f.get("slug") for f in films])
    left = [f for f in films if not f.get("qid") and not by_slug.get(f.get("slug"))]
    by_tmdb = wikidata.resolve_tmdb(store, [f.get("tmdb") for f in left])
    left = [f for f in left if not by_tmdb.get(f.get("tmdb")) and f.get("title")]
    by_title = wikidata.resolve_titles(store, [(f["title"], f["year"]) for f in left])
    by_title.update(_other_spellings(store, {(f["title"], f["year"]) for f in left if not by_title.get((f["title"], f["year"]))}))
    for f in films:
        f["qid"] = (f.get("qid") or by_slug.get(f.get("slug")) or by_tmdb.get(f.get("tmdb"))
                    or by_title.get((f.get("title"), f.get("year"))))
    return films


def merge(films):
    """One entry per film when the feed, the export and the top four overlap."""
    out = {}
    for f in films:
        old = out.get(f["qid"])
        if old:
            f = dict(old, rating=old["rating"] if old["rating"] is not None else f["rating"],
                     liked=old["liked"] or f["liked"], favourite=old.get("favourite") or f.get("favourite"))
        out[f["qid"]] = f
    return out


def _load_people(store, usernames):
    def load(name):
        try:
            return letterboxd.fetch_member(store, name, letterboxd.POOL_MAX_AGE)
        except letterboxd.LetterboxdError:
            return None
    with ThreadPoolExecutor(4) as pool:
        return [p for p in pool.map(load, usernames) if p]


def _candidates(store, aff, rarity, genre_ids):
    ranked = sorted(((s * rarity.get(g, 1.0), g) for (k, g), s in aff.items() if k == "genres" and s > 0), reverse=True)
    genres = [genre_ids[g].most_common(1)[0][0] for _, g in ranked if genre_ids.get(g)][:4]
    jobs = [lambda: wikidata.films_by_people(store, top(aff, "directors", 14), "P57", 3)]
    for kind, prop, fame in (("writers", "P58", 8), ("cinematographers", "P344", 12), ("cast", "P161", 25)):
        jobs.append(lambda kind=kind, prop=prop, fame=fame:
                    wikidata.films_by_people(store, top(aff, kind, 12), prop, fame, 100))
    for i, a in enumerate(genres):
        for b in genres[i + 1:]:
            jobs.append(lambda a=a, b=b: wikidata.films_by_genres(store, [a, b], 12, 40))
    with ThreadPoolExecutor(4) as pool:
        return {q for ids in pool.map(wikidata.optional, jobs) for q in ids or []}


def _similar(store, weights, facts):
    """Films TMDB recommends alongside the member's favourites.

    Returns {qid: [(strength, favourite it was paired with), ...]}.
    """
    loved = sorted((q for q, w in weights.items() if w > 0.3 and facts[q].get("tmdb")), key=lambda q: (-weights[q], q))
    loved = loved[:SIMILAR_SOURCES]
    found = tmdb.similar(store, [facts[q]["tmdb"] for q in loved])
    qids = wikidata.resolve_tmdb(store, {i for ids in found.values() for i in ids})
    pairs = defaultdict(list)
    for source in loved:
        for rank, i in enumerate(found.get(facts[source]["tmdb"], [])):
            if qids.get(i):
                pairs[qids[i]].append((weights[source] * (1 - rank / 30), source))
    return pairs


def _fresh_pairs(film, pairs, facts):
    """Keep pairings across different directors. Same-director ones, mostly sequels, are already scored.

    Returns (strength from 0 to 1, [favourite, ...]).
    """
    kept = [(s, q) for s, q in pairs if not set(facts[q]["directors"]) & set(film["directors"])]
    return math.tanh(sum(s for s, _ in kept) / 3), [q for _, q in kept]


def _why(item, mine, facts, name, fans, on_watchlist, aff, rarity, first=""):
    """Up to three plain reasons, strongest first. The kind of evidence named in `first` leads."""
    film, parts = item["film"], item["parts"]

    def example(kind, value):
        liked = [(w, q) for q, (w, _) in mine.items() if w > 0 and value in facts[q][kind]]
        if not liked:
            return None
        _, qid = max(liked)
        entry, title = mine[qid][1], facts[qid]["title"]
        if entry.get("favourite"):
            return f"{title} is in your top four"
        if entry.get("listed"):
            return f"{title} is on one of your best-of lists"
        if entry.get("rating") is not None:
            return f"you gave {title} {stars(entry['rating'])}"
        return f"you {'liked' if entry.get('liked') else 'watched'} {title}"

    reasons, credited = [], set()
    if on_watchlist:
        reasons.append((9, "", "Already on your watchlist"))
    for person in fans[:2]:
        verdict = f"gave it {stars(person['rating'])}" if person["rating"] is not None else "liked it"
        reasons.append((1.2 + person["closeness"], "people", f"{person['name']} {verdict}"))
    for kind, (amount, value) in parts.items():
        if amount < 0.25 or kind not in ("directors", *PERSON_REASON) or value in credited:
            continue
        because = example(kind, value)
        if because and name.get(value):
            credited.add(value)  # a writer-director only needs mentioning once
            lead = "Directed by" if kind == "directors" else PERSON_REASON[kind]
            reasons.append((amount, {"directors": "director", "cast": "actor"}.get(kind, ""), f"{lead} {name[value]}, and {because}"))
    strength, actor, titles = item["actor"]
    if titles:
        reasons.append((item["lanes"]["actor"], "actor", f"Stars {actor}, who’s also in {' and '.join(titles)}"))
    strength, words, titles = item["vibe"]
    if titles and (strength > 0.3 or first == "vibe"):
        reasons.append((item["lanes"]["vibe"], "vibe", f"{' and '.join(words).capitalize()}, like {' and '.join(titles)}"))
    if item["paired"]:
        titles = " and ".join(facts[q]["title"] for q in item["paired"][:2])
        reasons.append((item["lanes"]["similar"], "similar", f"TMDB recommends it to people who like {titles}"))
    strong = sorted((g for g in film["genres"] if aff.get(("genres", g), 0) > 0.3),
                    key=lambda g: -aff[("genres", g)] * rarity.get(g, 1))
    strong = ([g for g in strong if g != "Drama"] or strong)[:2]
    if strong:
        words = " and ".join(g if g in ("LGBTQ", "Christmas") else g.lower() for g in strong)
        # With no mood words to go on, genre is what "vibe" means
        reasons.append((parts["genres"][0] * 0.6, "" if item["vibe"][2] else "vibe", f"Fits your taste for {words} films"))
    reasons.sort(key=lambda r: (r[1] != first or not first, -r[0]))
    return [text for *_, text in reasons[:3]]


def _because(kind, item, name):
    """A few words saying which director, actor or mood a pick stands for."""
    if kind == "director":
        return name.get(item["parts"]["directors"][1], "")
    if kind == "actor":
        return item["actor"][1] or name.get(item["parts"].get("cast", (0, ""))[1], "")
    if kind == "vibe":
        return " and ".join(item["vibe"][1]) or " and ".join(g.lower() for g in item["film"]["genres"][:2])
    return ""


def _series(store, cand, facts, logged):
    """Return (films to skip, sequels to something logged).

    Skipped: films that lead up to one already logged, such as Dune for someone who has logged
    Part Three, and parts that come after another one the member still has to see. Only the ten
    years before count as leading up, so logging a new Bond film doesn't hide all the old ones.
    """
    started, unseen = defaultdict(list), defaultdict(set)
    for q in logged:
        for s in facts[q]["series"]:
            started[s].append(facts[q]["year"] or 0)
    for f in cand.values():
        for s in f["series"]:
            unseen[s].add(f["year"] or 9999)
    skip, sequels = [], []
    for q, f in cand.items():
        for s in f["series"] if f["year"] else []:
            last_seen = max((y for y in started[s] if y < f["year"]), default=0)
            if (any(0 <= y - f["year"] <= SERIES_YEARS for y in started[s])
                    or any(last_seen < y < f["year"] for y in unseen[s])):
                skip.append((q, s))
            elif started[s]:
                sequels.append((q, s))
    name = wikidata.names(store, [cand[q] for q, _ in skip + sequels], ["series"])
    real = lambda pairs: {q for q, s in pairs if not NOT_A_SERIES.search(name.get(s) or "")}
    return real(skip), real(sequels)


def quality(info):
    """Mark down poorly rated films and lift good ones a little. Too few votes means no opinion."""
    if not info or info["votes"] < 50:
        return 0
    return QUALITY_WEIGHT * max(-2, min(0.5, info["rating"] - 6.8))


def _shortlist(scored):
    """The best films by score, and again without counting directors, famous ones first in line."""
    rankings = (lambda i: i["score"], lambda i: i["score"] - i["lanes"]["director"],
                lambda i: i["score"] - i["lanes"]["director"] + mix.votes(i["film"], None, 0) / 3000)
    chosen = {i["film"]["qid"]: i for rank in rankings
              for i in sorted(scored, key=lambda i: (-rank(i), i["film"]["qid"]))[:SHORTLIST]}
    return list(chosen.values())


def _match_list(ranked, compare, well_known):
    """The closest people, with room kept for ordinary members. Anyone the visitor added always shows."""
    shown, famous = [], 0
    for p in ranked:
        username = p["person"]["username"]
        if username not in compare:
            if p["closeness"] <= 0.02:
                continue
            if username in well_known:
                if famous == WELL_KNOWN_SHOWN:
                    continue
                famous += 1
        shown.append(p)
    return shown[:PEOPLE_SHOWN]


def wall(store, usernames, count=24):
    """Posters of films the starter members loved recently, for the front page. Uses only what is already stored."""
    loved = {f["tmdb"]: f["when"] for u in usernames for f in store.diary(u)
             if f.get("tmdb") and (f.get("rating") or 0) >= 4.5}
    recent = sorted(loved, key=lambda i: -(loved[i] or 0))[:count]
    try:
        info = tmdb.movies(store, recent) if tmdb.key() else {}
    except tmdb.KeyRejected:
        return []
    return [info[i]["poster"] for i in recent if info.get(i, {}).get("poster")]


def warm(store, usernames):
    films = attach_ids(store, [f for p in _load_people(store, usernames) for f in p["films"]])
    describe(store, {f["qid"] for f in films if f["qid"]}, defaultdict(Counter))


def recommend(store, username, favourites=(), compare=(), seen=(), export=None, seeds=(), well_known=(), passed=()):
    member = letterboxd.fetch_member(store, username)
    others = [u for u in dict.fromkeys([*compare, *seeds]) if u != username]
    people = _load_people(store, others)

    films = [dict(f) for f in member["films"]]
    films += [{"qid": q, "rating": None, "liked": False, "favourite": True} for q in favourites]
    watchlist, seen_titles = [], set()
    if export:
        films += export["films"]
        watchlist = export["watchlist"]
        seen_titles = {(name, f["year"]) for f in export["films"] for name in (f["title"].lower(), letterboxd.slugs(f["title"], None)[0])}
    if not films:
        raise letterboxd.LetterboxdError(
            f"{member['name']} has no films in their public feed. Add a top four or a Letterboxd export to get picks.")

    base = baseline(films)
    if len(films) > MAX_EXPORT_FILMS:  # the strongest opinions carry the signal
        films.sort(key=lambda f: -abs(film_weight(f, base)) - (9 if f.get("favourite") else 0))
        films = films[:MAX_EXPORT_FILMS]

    # Titles on the member's own "favourites" style lists count as mild praise.
    logged = {f.get("slug") for f in films}
    listed = {}
    for l in member["lists"]:
        if letterboxd.is_favourites_list(l["title"]):
            weight = FAVOURITE_LIST_WEIGHT if letterboxd.TRUE_FAVOURITES.search(l["title"]) else LIST_WEIGHT
            listed.update((s, max(weight, listed.get(s, 0))) for s in l["slugs"])
    listed_films = [{"slug": s, "title": None, "year": None} for s in listed if s not in logged]

    # Resolve everybody's films in one go, then fetch the facts in one go.
    want = [{"title": w["title"], "year": w["year"]} for w in watchlist[:300]]
    attach_ids(store, films + listed_films + want + [f for p in people for f in p["films"]])
    mine_all = merge([f for f in films if f["qid"]])
    listed_ids = {f["qid"]: listed[f["slug"]] for f in listed_films if f["qid"]}
    wanted = {f["qid"] for f in want if f["qid"]}
    pool_ids = {f["qid"] for p in people for f in p["films"] if f["qid"]}
    genre_ids = defaultdict(Counter)
    facts = describe(store, set(mine_all) | set(listed_ids) | pool_ids, genre_ids)

    mine = {q: (film_weight(f, base), f) for q, f in mine_all.items() if q in facts}
    logged_count = len(mine)
    for q, weight in listed_ids.items():  # a rating beats a list, but a film merely marked watched doesn't
        entry = mine.get(q, (0, {}))[1]
        if q in facts and entry.get("rating") is None and not entry.get("favourite"):
            mine[q] = (weight, {"rating": None, "listed": True})
    if not any(w for w, _ in mine.values()):  # no opinions at all, so what they watch is the only clue
        mine = {q: (0.1, f) for q, (_, f) in mine.items()}
    weights = {q: w for q, (w, _) in mine.items()}
    if not weights:
        raise letterboxd.LetterboxdError("None of those films could be matched to film data yet. Add a top four to get picks.")
    aff = affinities(weights, facts)
    rarity = genre_rarity(list(facts.values()))

    # People: who rates things the way you do?
    ranked_people, fans = [], defaultdict(list)
    for p in people:
        p_base = baseline(p["films"])
        theirs = {f["qid"]: (film_weight(f, p_base), f) for f in p["films"] if f["qid"] in facts}
        if not theirs:
            continue
        p_aff = affinities({q: w for q, (w, _) in theirs.items()}, facts)
        shared = [q for q in theirs if q in mine]
        rated = [q for q in shared if theirs[q][1]["rating"] is not None and mine[q][1].get("rating") is not None]
        agreement = [1 - abs(theirs[q][1]["rating"] - mine[q][1]["rating"]) / 2 for q in rated]
        closeness = (similarity(aff, p_aff) * 4 + sum(agreement)) / (4 + len(agreement))
        in_common = sorted(((min(s, p_aff[t]) * (rarity.get(t[1], 1) if t[0] == "genres" else 1.5), t)
                            for t, s in aff.items() if s > 0 and p_aff.get(t, 0) > 0 and t[0] in ("genres", "directors")),
                           reverse=True)
        ranked_people.append({"person": p, "closeness": closeness, "shared": shared, "rated": rated,
                              "theirs": theirs, "common": [t for _, t in in_common[:3]]})
        for q, (w, f) in theirs.items():
            if w >= 0.7 and closeness > 0:
                fans[q].append({"name": p["name"], "rating": f["rating"], "closeness": closeness, "weight": w})
    ranked_people.sort(key=lambda p: (p["person"]["username"] not in compare, -p["closeness"]))
    for q in fans:
        fans[q].sort(key=lambda f: -f["closeness"])

    # Films
    tmdb_state, similar = "on" if tmdb.key() else "off", {}
    if tmdb_state == "on":
        try:
            similar = _similar(store, weights, facts)
        except tmdb.KeyRejected:
            tmdb_state = "rejected"
        except wikidata.WikidataError as e:  # matching ids failed, so go without similar films this time
            print("Skipped:", e, file=sys.stderr)
    candidates = (_candidates(store, aff, rarity, genre_ids) | set(fans) | set(similar) | wanted) - set(weights)
    cand = describe(store, candidates, genre_ids, partial=True)
    rarity = genre_rarity(list(cand.values()) or list(facts.values()))
    skip, sequels = _series(store, cand, facts, weights)
    this_year, scored = datetime.date.today().year, []
    seen_slugs = ({f.get("slug") for f in films} - {None}) | set(seen)
    for qid, film in cand.items():
        if (qid in skip or not film["slug"] or film["slug"] in seen_slugs or not film["year"] or film["year"] > this_year
                or (film["runtime"] or 90) < 40 or not film["directors"]
                or any((name, film["year"] + d) in seen_titles for d in (-1, 0, 1)
                       for name in (film["title"].lower(), re.sub(r"-\d{4}$", "", film["slug"])))):
            continue
        score, parts = content_score(film, aff, rarity)
        strength, paired = _fresh_pairs(film, similar.get(qid, ()), facts)
        part = lambda kind: max(0, parts.get(kind, (0,))[0])
        lanes = {"director": part("directors"), "actor": part("cast"), "vibe": part("genres") * 0.6,
                 "people": min(sum(f["closeness"] * f["weight"] for f in fans.get(qid, [])) * 1.5, 2.5),
                 "similar": SIMILAR_WEIGHT * strength * (1 if film["awards"] else NO_AWARDS)}
        score += lanes["people"] + lanes["similar"] + (0.8 if qid in wanted else 0)
        scored.append({"film": film, "score": score, "parts": parts, "lanes": lanes, "paired": paired, "sequel": qid in sequels,
                       "actor": (0, "", []), "vibe": (0, [], [])})
    order = lambda s: (-s["score"], s["film"]["qid"])
    shortlist, info = _shortlist(scored), {}
    if tmdb_state == "on":
        loved = sorted(((w, facts[q]["title"], facts[q]["tmdb"]) for q, w in weights.items() if w > 0.3 and facts[q].get("tmdb")),
                       reverse=True)[:LOVED]
        try:
            info = tmdb.details(store, [i for *_, i in loved] + [s["film"].get("tmdb") for s in shortlist])
        except tmdb.KeyRejected:
            tmdb_state = "rejected"
        taste = mix.Taste(loved, info)
        for s in shortlist:
            about = info.get(s["film"].get("tmdb"))
            if not about:
                continue
            s["score"] += quality(about) - s["lanes"]["actor"]
            s["actor"], s["vibe"] = taste.actor(about), taste.vibe(about)
            s["lanes"]["actor"] = mix.ACTOR_WEIGHT * s["actor"][0]
            mood = mix.VIBE_WEIGHT * s["vibe"][0]
            s["lanes"]["vibe"] += mood
            s["score"] += s["lanes"]["actor"] + mood
            s["parts"].pop("cast", None)  # TMDB's billing replaces Wikidata's unordered cast
    for s in shortlist:
        s["votes"] = mix.votes(s["film"], info.get(s["film"].get("tmdb")), this_year)
        s["score"] += mix.REACH_WEIGHT * mix.reach(s["votes"])
    scored.sort(key=order)
    four, started_over = mix.shuffle_four(shortlist, set(passed))
    rest = mix.choose_rest(shortlist, four, PICKS)
    picks = [i for _, i in four] + rest

    # Directors with nothing logged, judged by their best unseen films
    known_directors = {d for q in weights for d in facts[q]["directors"]}
    by_director = defaultdict(list)
    for item in scored:
        for d in item["film"]["directors"] if len(item["film"]["directors"]) == 1 else []:
            if d not in known_directors:
                by_director[d].append(item)
    new_directors = sorted((sum(i["score"] for i in items[:2]) / 2, d, items)
                           for d, items in by_director.items() if len(items) >= 2)[::-1][:6]

    name = wikidata.names(store, [i["film"] for i in picks] + [i["film"] for _, _, items in new_directors for i in items[:3]])
    name.update(wikidata.names(store, [facts[q] for q in weights], ["directors"]))

    # The films each person has in common with the member, closest ratings first
    matches = _match_list(ranked_people, compare, well_known)
    for p in matches:
        rated = sorted(p["rated"], key=lambda q: abs(p["theirs"][q][1]["rating"] - mine[q][1]["rating"]))
        p["both"] = (rated + sorted(set(p["shared"]) - set(rated)))[:3]

    liked_slugs = {facts[q]["slug"]: facts[q] for q, w in weights.items() if w > 0.3 and facts[q]["slug"]}
    pick_slugs = {i["film"]["slug"]: i["film"] for i in picks}
    lists = []
    for p in ranked_people:
        for l in p["person"]["lists"]:
            hits = [liked_slugs[s] for s in l["slugs"] if s in liked_slugs][:3]
            near = [pick_slugs[s] for s in l["slugs"] if s in pick_slugs][:3]
            if hits or near:
                lists.append((len(hits) * 2 + len(near) + p["closeness"], l, p["person"]["name"], hits, near))
    lists = sorted(lists, key=lambda l: -l[0])[:6]

    if tmdb_state == "on":
        shown = ([i["film"] for i in picks] + [i["film"] for _, _, items in new_directors for i in items[:3]]
                 + [facts[q] for p in matches for q in p["both"]] + [f for l in lists for f in l[3] + l[4]])
        try:
            info.update(tmdb.movies(store, [f.get("tmdb") for f in shown]))
        except tmdb.KeyRejected:
            tmdb_state = "rejected"

    def card(film, *extra):
        about = info.get(film.get("tmdb")) or {}
        return dict({"title": film["title"], "year": film["year"], "slug": film["slug"]},
                    **{k: about.get(k, "") for k in ("poster", *extra)})

    def their_rating(entries, q):
        rating = entries[q][1].get("rating")
        return stars(rating) if rating is not None else ""

    def person_row(p):
        return {
            "username": p["person"]["username"], "name": p["person"]["name"],
            "added": p["person"]["username"] in compare,
            "shared": len(p["shared"]),
            "common": [v if k == "genres" else name[v] for k, v in p["common"] if k == "genres" or name.get(v)],
            "both": [dict(card(facts[q]), you=their_rating(mine, q), them=their_rating(p["theirs"], q)) for q in p["both"]],
        }

    distinctive = sorted(((s * rarity.get(v, 1), v) for (k, v), s in aff.items() if k == "genres" and s > 0), reverse=True)
    rated = [f["rating"] for _, f in mine.values() if f.get("rating") is not None]
    return {
        "member": {"username": username, "name": member["name"]},
        "tmdb": tmdb_state, "started_over": started_over,
        "taste": {
            "films": logged_count, "average": round(sum(rated) / len(rated), 1) if rated else None,
            "genres": [g for _, g in distinctive][:4],
            "directors": [name[d] for d in top(aff, "directors", 4, 0.3) if name.get(d)],
            "decades": top(aff, "decade", 2, 0.3),
        },
        "picks": [{
            **card(i["film"], "backdrop", "overview"), "runtime": i["film"]["runtime"],
            "kind": kind, "because": _because(kind, i, name),
            "directors": [name[d] for d in i["film"]["directors"][:2] if name.get(d)],
            "genres": sorted(i["film"]["genres"], key=lambda g: -rarity.get(g, 0))[:3],
            "why": _why(i, mine, facts, name, fans.get(i["film"]["qid"], []), i["film"]["qid"] in wanted, aff, rarity, kind),
        } for kind, i in four + [("", i) for i in rest]],
        "people": [person_row(p) for p in matches],
        "directors": [{"name": name[d], "start": [card(i["film"]) for i in items[:3]]}
                      for _, d, items in new_directors if name.get(d)],
        "lists": [{"title": l["title"], "link": l["link"], "by": by, "liked": [card(f) for f in hits],
                   "picks": [card(f) for f in near]} for _, l, by, hits, near in lists],
    }
