"""Reading Letterboxd data from the two places it is offered for reuse:

* the public RSS feed at letterboxd.com/<username>/rss/
* the ZIP a member downloads from Settings > Data

Profile pages are deliberately not fetched. Letterboxd's terms rule out scraping
and its site blocks it.
"""
import csv
import html
import io
import re
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from email.utils import parsedate_to_datetime

USER_AGENT = "backshelf/0.1 (feed reader)"
FEED_MAX_AGE = 3 * 3600
POOL_MAX_AGE = 24 * 3600  # the people everyone is compared with change little in a day
MAX_CSV_BYTES = 30 * 1024 * 1024
LB = "{https://letterboxd.com}"
TMDB = "{https://themoviedb.org}"
FAVOURITE_LIST = re.compile(r"\b(favou?rites?|best|top|all[- ]time|greatest)\b", re.I)
TRUE_FAVOURITES = re.compile(r"favou?rite|all[- ]time", re.I)
NOT_FAVOURITES = re.compile(r"\b(worst|least|oscars?|academy|best picture|nominees|winners|to watch|watchlist|unseen)\b", re.I)


class LetterboxdError(Exception):
    """A problem worth explaining to the person using the app."""


def clean_username(text):
    """Accept a username, an @username or a pasted profile link."""
    text = (text or "").strip()
    text = re.sub(r"^(https?://)?(www\.)?letterboxd\.com/", "", text, flags=re.I)
    name = text.lstrip("@").split("/")[0].lower()
    if not re.fullmatch(r"[a-z0-9_]{2,15}", name):
        raise LetterboxdError("Usernames are 2 to 15 letters, numbers or underscores. Check the spelling and try again.")
    return name


def is_favourites_list(title):
    return bool(FAVOURITE_LIST.search(title or "")) and not NOT_FAVOURITES.search(title or "")


def slug_from_link(link):
    m = re.search(r"/film/([a-z0-9-]+)", link or "")
    return m.group(1) if m else None


def parse_feed(data):
    if b"<!DOCTYPE" in data[:2000]:
        raise LetterboxdError("Letterboxd returned something other than a feed. Try again in a few minutes.")
    channel = ET.fromstring(data).find("channel")
    name = re.sub(r"^Letterboxd - ", "", channel.findtext("title") or "").strip()
    films, lists = [], []
    for item in channel.findall("item"):
        guid, link = item.findtext("guid") or "", (item.findtext("link") or "").strip()
        if guid.startswith("letterboxd-list"):
            slugs = re.findall(r'letterboxd\.com/film/([a-z0-9-]+)/', html.unescape(item.findtext("description") or ""))
            lists.append({"title": item.findtext("title"), "link": link, "slugs": list(dict.fromkeys(slugs))})
        elif item.find(LB + "filmTitle") is not None:
            if item.find(TMDB + "tvId") is not None:
                continue
            rating, year = item.findtext(LB + "memberRating"), item.findtext(LB + "filmYear")
            try:
                when = parsedate_to_datetime(item.findtext("pubDate")).timestamp()
            except (TypeError, ValueError):
                when = 0
            films.append({
                "guid": guid,
                "title": item.findtext(LB + "filmTitle"),
                "year": int(year) if year and year.isdigit() else None,
                "slug": slug_from_link(link),
                "tmdb": item.findtext(TMDB + "movieId"),
                "rating": float(rating) if rating else None,
                "liked": item.findtext(LB + "memberLike") == "Yes",
                "when": when,
            })
    return {"name": name, "films": films, "lists": lists}


def latest_per_film(entries):
    """Collapse rewatches, keeping the newest opinion and any earlier rating or like."""
    out = {}
    for e in sorted(entries, key=lambda e: e.get("when") or 0):
        key = e.get("slug") or (e["title"], e["year"])
        old = out.get(key)
        if old:
            e = dict(e, rating=e["rating"] if e["rating"] is not None else old["rating"], liked=e["liked"] or old["liked"])
        out[key] = e
    return list(out.values())


def fetch_member(store, username, max_age=FEED_MAX_AGE):
    """Return {username, name, films, lists}, using every entry seen so far."""
    feed = store.get("feed:" + username, max_age)
    if feed is None:
        req = urllib.request.Request(f"https://letterboxd.com/{username}/rss/", headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                feed = parse_feed(res.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise LetterboxdError(f"Letterboxd has no public profile called “{username}”. Check the spelling.")
            raise LetterboxdError(f"Letterboxd refused the request (code {e.code}). Try again in a few minutes.")
        except (OSError, ET.ParseError, AttributeError):
            raise LetterboxdError("Couldn’t read that feed from Letterboxd. Check your connection and try again.")
        store.add_diary(username, feed["films"])
        store.put_many({"feed:" + username: feed})
    return {
        "username": username,
        "name": feed["name"] or username,
        "films": latest_per_film(store.diary(username)),
        "lists": feed["lists"],
    }


def _rows(archive, name):
    try:
        info = archive.getinfo(name)
    except KeyError:
        return []
    if info.file_size > MAX_CSV_BYTES:
        raise LetterboxdError(f"{name} in that ZIP is too large to read.")
    return list(csv.DictReader(io.StringIO(archive.read(info).decode("utf-8-sig", "replace"))))


def _entry(row):
    year = (row.get("Year") or "").strip()
    return {"title": (row.get("Name") or row.get("Title") or "").strip(), "year": int(year) if year.isdigit() else None,
            "rating": None, "liked": False, "favourite": False}


def slugs(title, year):
    """The addresses Letterboxd would give a film: its title, with the year added when the title is taken."""
    plain = unicodedata.normalize("NFKD", title.replace("½", " half")).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[\s/–-]+", "-", re.sub(r"[^a-z0-9\s/–-]", "", plain)).strip("-")
    return [f"{base}-{year}", base] if year else [base]


def parse_csv(data, filename):
    """Read one CSV from an export: watched, ratings, diary, likes (films.csv) or watchlist.

    Several of these share the same columns, so the filename says which one it is.
    """
    if b"\0" in data:
        raise LetterboxdError("That isn’t a readable CSV. Upload the file from Letterboxd exactly as it downloaded.")
    try:
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig", "replace"))))
    except csv.Error:
        raise LetterboxdError("That isn’t a readable CSV. Upload the file from Letterboxd exactly as it downloaded.")
    if not rows or not ({"Name", "Title"} & set(rows[0])):
        raise LetterboxdError("That CSV has no film names in it. Use watched.csv or ratings.csv from your Letterboxd export.")
    name, films = filename.lower(), {}
    for row in rows:
        film = _entry(row)
        if not film["title"]:
            continue
        film = films.setdefault((film["title"], film["year"]), film)  # a diary lists rewatches separately
        try:
            film["rating"] = float(row["Rating"])
        except (KeyError, ValueError, TypeError):
            pass
        film["liked"] = name.startswith("films")
    if name.startswith("watchlist"):
        return {"username": "", "films": [], "watchlist": [{"title": t, "year": y} for t, y in films]}
    return {"username": "", "films": list(films.values()), "watchlist": []}


def parse_export(data):
    """Read a Letterboxd data export. Nothing from it is written to disk."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        watched, ratings = _rows(archive, "watched.csv"), _rows(archive, "ratings.csv")
        likes, watchlist = _rows(archive, "likes/films.csv"), _rows(archive, "watchlist.csv")
        profile = _rows(archive, "profile.csv")
    except (zipfile.BadZipFile, csv.Error, RuntimeError, NotImplementedError):
        raise LetterboxdError("That isn’t a readable ZIP. Upload the file from Letterboxd exactly as it downloaded.")
    if not watched and not ratings:
        raise LetterboxdError("That ZIP has no watched.csv or ratings.csv. Download it from Letterboxd, Settings, Data.")

    films = {}
    for row in watched + ratings + likes:
        uri = row.get("Letterboxd URI")
        if uri and row.get("Name"):
            films.setdefault(uri, _entry(row))
    for row in ratings:
        try:
            films[row["Letterboxd URI"]]["rating"] = float(row["Rating"])
        except (KeyError, ValueError, TypeError):
            pass
    for row in likes:
        if row.get("Letterboxd URI") in films:
            films[row["Letterboxd URI"]]["liked"] = True
    if profile:
        for uri in (profile[0].get("Favorite Films") or "").split(","):
            if uri.strip() in films:
                films[uri.strip()]["favourite"] = True
    return {
        "username": (profile[0].get("Username") or "").lower() if profile else "",
        "films": list(films.values()),
        "watchlist": [{"title": e["title"], "year": e["year"]} for e in map(_entry, watchlist) if e["title"]],
    }
