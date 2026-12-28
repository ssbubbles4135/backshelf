import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import zipfile
from http.server import ThreadingHTTPServer
from unittest import mock

import add_key
import server
from finder import engine, letterboxd, mix, tmdb, wikidata
from finder.store import Store

FEED = """<?xml version='1.0' encoding='utf-8'?>
<rss version="2.0" xmlns:letterboxd="https://letterboxd.com" xmlns:tmdb="https://themoviedb.org"><channel>
<title>Letterboxd - Sam</title>
<item><title>Heat</title><link>https://letterboxd.com/sam/film/heat-1995/1/</link><guid>letterboxd-watch-2</guid>
<pubDate>Sat, 26 Dec 2026 12:04:50 +1300</pubDate><letterboxd:filmTitle>Heat</letterboxd:filmTitle>
<letterboxd:filmYear>1995</letterboxd:filmYear><letterboxd:memberLike>No</letterboxd:memberLike><tmdb:movieId>949</tmdb:movieId></item>
<item><title>Heat</title><link>https://letterboxd.com/sam/film/heat-1995/</link><guid>letterboxd-review-1</guid>
<pubDate>Sat, 26 Dec 2020 12:04:50 +1300</pubDate><letterboxd:filmTitle>Heat</letterboxd:filmTitle>
<letterboxd:filmYear>1995</letterboxd:filmYear><letterboxd:memberRating>4.5</letterboxd:memberRating>
<letterboxd:memberLike>Yes</letterboxd:memberLike><tmdb:movieId>949</tmdb:movieId></item>
<item><title>Best of all time</title><link>https://letterboxd.com/sam/list/best/</link><guid>letterboxd-list-3</guid>
<description>&lt;a href="https://letterboxd.com/film/ran/"&gt;Ran&lt;/a&gt;</description></item>
</channel></rss>""".encode()


def film(qid, director, genre="G1", year=2000, **extra):
    return dict({"qid": qid, "title": "Film " + qid, "year": year, "slug": qid.lower(), "tmdb": qid[1:], "runtime": 100, "fame": 20,
                 "awards": 1, "directors": [director], "writers": [], "cinematographers": [], "composers": [],
                 "cast": [], "genres": [genre], "countries": [], "series": []}, **extra)


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


class LetterboxdTests(unittest.TestCase):
    def test_usernames(self):
        for text in ("Dave", " @dave ", "https://letterboxd.com/dave/films/", "letterboxd.com/dave"):
            self.assertEqual(letterboxd.clean_username(text), "dave")
        for text in ("", "a", "../etc", "two words", None):
            with self.assertRaises(letterboxd.LetterboxdError):
                letterboxd.clean_username(text)

    def test_feed(self):
        feed = letterboxd.parse_feed(FEED)
        self.assertEqual(feed["name"], "Sam")
        self.assertEqual(feed["lists"][0]["slugs"], ["ran"])
        self.assertEqual([f["slug"] for f in feed["films"]], ["heat-1995"] * 2)

    def test_rewatch_keeps_earlier_rating(self):
        films = letterboxd.latest_per_film(letterboxd.parse_feed(FEED)["films"])
        self.assertEqual(len(films), 1)
        self.assertEqual((films[0]["rating"], films[0]["liked"]), (4.5, True))

    def test_favourites_lists(self):
        self.assertTrue(letterboxd.is_favourites_list("My all-time favourites"))
        for title in ("Oscars best picture winners", "Films seen in 2026", None):
            self.assertFalse(letterboxd.is_favourites_list(title))

    def test_diary_accumulates(self):
        store = Store(":memory:")
        store.add_diary("sam", [{"guid": "a"}, {"guid": "b"}])
        store.add_diary("sam", [{"guid": "b"}, {"guid": "c"}])
        self.assertEqual(len(store.diary("sam")), 3)

    def test_export(self):
        head = "Date,Name,Year,Letterboxd URI"
        out = letterboxd.parse_export(make_zip({
            "watched.csv": f"{head}\n2020-01-01,Heat,1995,https://boxd.it/a\n2020-01-01,Ran,1985,https://boxd.it/b\n",
            "ratings.csv": f"{head},Rating\n2020-01-01,Heat,1995,https://boxd.it/a,4.5\n",
            "likes/films.csv": f"{head}\n2020-01-01,Ran,1985,https://boxd.it/b\n",
            "watchlist.csv": f"{head}\n2020-01-01,Alien,1979,https://boxd.it/c\n",
            "profile.csv": 'Username,Favorite Films\nSam,"https://boxd.it/b, https://boxd.it/zz"\n'}))
        heat, ran = out["films"]
        self.assertEqual((heat["rating"], heat["favourite"]), (4.5, False))
        self.assertTrue(ran["liked"] and ran["favourite"])
        self.assertEqual(out["watchlist"], [{"title": "Alien", "year": 1979}])
        self.assertEqual(out["username"], "sam")

    def test_single_csv_files(self):
        head = b"Date,Name,Year,Letterboxd URI"
        rows = b'\n2020-01-01,Heat,1995,https://boxd.it/a\n2020-01-01,"Paris, Texas",1984,https://boxd.it/b\n'
        watched = letterboxd.parse_csv(b"\xef\xbb\xbf" + head + rows, "watched.csv")
        self.assertEqual([(f["title"], f["year"], f["rating"]) for f in watched["films"]], [("Heat", 1995, None), ("Paris, Texas", 1984, None)])
        rated = letterboxd.parse_csv(head + b",Rating\n2020-01-01,Heat,1995,x,4.5\n2021-01-01,Heat,1995,y,\n", "ratings (1).csv")
        self.assertEqual([(f["title"], f["rating"]) for f in rated["films"]], [("Heat", 4.5)])
        self.assertTrue(letterboxd.parse_csv(head + rows, "films.csv")["films"][0]["liked"])
        wanted = letterboxd.parse_csv(head + rows, "watchlist.csv")  # same columns as watched.csv
        self.assertEqual((wanted["films"], len(wanted["watchlist"])), ([], 2))
        for junk in (b"", b"a,b\n1,2\n", b"PK\x03\x04\0\0"):
            with self.assertRaises(letterboxd.LetterboxdError):
                letterboxd.parse_csv(junk, "watched.csv")

    def test_bad_exports(self):
        for data in (b"nope", make_zip({"other.txt": "x"})):
            with self.assertRaises(letterboxd.LetterboxdError):
                letterboxd.parse_export(data)


class WikidataTests(unittest.TestCase):
    def reply(self, *outcomes):
        """Patch the network so each call gives the next outcome."""
        steps = [urllib.error.HTTPError("u", o, "x", {}, None) if isinstance(o, int) else io.BytesIO(o) for o in outcomes]
        return mock.patch.object(wikidata.urllib.request, "urlopen", side_effect=steps)

    def test_brief_outage_is_retried(self):
        with mock.patch.object(wikidata.time, "sleep"), self.reply(502, b'{"ok": 1}'):
            self.assertEqual(wikidata._open("https://x"), {"ok": 1})

    def test_gives_up(self):
        with mock.patch.object(wikidata.time, "sleep"), self.reply(502, 502, 502), self.assertRaises(wikidata.WikidataError):
            wikidata._open("https://x")
        with self.reply(400), self.assertRaises(wikidata.WikidataError):  # a bad query is not retried
            wikidata._open("https://x")

    def test_partial_facts_survive_a_failure(self):
        with mock.patch.object(wikidata, "sparql", side_effect=wikidata.WikidataError("down")), \
             mock.patch.object(wikidata.sys, "stderr", io.StringIO()):
            self.assertEqual(wikidata.film_facts(Store(":memory:"), ["Q1"], partial=True), {})
            with self.assertRaises(wikidata.WikidataError):
                wikidata.film_facts(Store(":memory:"), ["Q1"])

    def test_title_quotes_are_escaped(self):
        self.assertEqual(wikidata._literal('a"b\\'), '"a\\"b\\\\"')


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.Handler.store = Store(":memory:")
        cls.web = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.web.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.web.shutdown()
        cls.web.server_close()

    def call(self, method, path, body=None, kind="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.web.server_port, timeout=5)
        with mock.patch("traceback.print_exc"), mock.patch.object(server.Handler, "log_message"):
            conn.request(method, path, body, {"Content-Type": kind})
            res = conn.getresponse()
            data = res.read()
        conn.close()
        return res.status, data

    def test_bad_requests_get_an_explanation(self):
        for body in (b"[]", b"nope", b"{}", b'{"username": "../x"}', b'{"username": "sam", "export": {"films": 3}}'):
            status, data = self.call("POST", "/api/recommend", body)
            self.assertEqual(status, 400, body)
            self.assertIn(b"error", data)

    def test_csv_upload(self):
        status, data = self.call("POST", "/api/export?name=watched.csv", b"Name,Year\nHeat,1995\n", "text/csv")
        self.assertEqual((status, json.loads(data)["films"][0]["title"]), (200, "Heat"))
        self.assertEqual(self.call("POST", "/api/export?name=x.csv", b"nope", "text/csv")[0], 400)

    def test_wall(self):
        entry = lambda guid, rating: {"guid": guid, "tmdb": guid, "rating": rating, "when": 1}
        server.Handler.store.add_diary(server.SEEDS[0], [entry("11", 5), entry("12", 2), entry("13", None)])
        with mock.patch.object(tmdb, "key", lambda: "k"), mock.patch.object(tmdb, "_open", return_value={"poster_path": "/a.jpg"}):
            self.assertEqual(json.loads(self.call("GET", "/api/wall")[1]), ["/a.jpg"])
        with mock.patch.object(tmdb, "key", lambda: ""):
            self.assertEqual(json.loads(self.call("GET", "/api/wall")[1]), [])

    def test_safety_headers_and_odd_sizes(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.web.server_port, timeout=5)
        with mock.patch.object(server.Handler, "log_message"):
            conn.request("GET", "/")
            res = conn.getresponse()
        self.assertIn("frame-ancestors 'none'", res.getheader("Content-Security-Policy"))
        conn.close()
        for size, status in (("-1", 400), ("x", 400), (str(server.MAX_BODY + 1), 413)):
            conn = http.client.HTTPConnection("127.0.0.1", self.web.server_port, timeout=5)
            with mock.patch.object(server.Handler, "log_message"):
                conn.request("POST", "/api/export", headers={"Content-Length": size, "Content-Type": "application/zip"})
                self.assertEqual(conn.getresponse().status, status)
            conn.close()

    def test_limits(self):
        limiter = server.Limiter({"/a": (2, 3)})
        with mock.patch.object(server.time, "monotonic", side_effect=[1, 2, 3, 4, 5, 62]):
            self.assertEqual([limiter.allow("/a", v) for v in ("x", "x", "x", "y", "z", "x")], [True, True, False, True, False, True])
        self.assertTrue(limiter.allow("/", "x"))
        with mock.patch.object(server.Handler, "limiter", server.Limiter({"/api/wall": (0, 9)})):
            self.assertEqual(self.call("GET", "/api/wall")[0], 429)

    def test_only_page_files_are_served(self):
        self.assertEqual(self.call("GET", "/")[0], 200)
        for path in ("/server.py", "/../server.py", "/data/backshelf.db", "/seeds.json", "/static/../server.py"):
            self.assertEqual(self.call("GET", path)[0], 404, path)


class EngineTests(unittest.TestCase):
    def test_weights_are_relative_to_the_member(self):
        self.assertGreater(engine.film_weight({"rating": 3.5}, 2.5), 0)
        self.assertLess(engine.film_weight({"rating": 3.5}, 4.2), 0)
        self.assertEqual(engine.film_weight({"rating": 2, "favourite": True}, 4), engine.FAVOURITE_WEIGHT)

    def test_watching_is_not_liking(self):
        self.assertEqual(engine.film_weight({"rating": None, "liked": False}, 3.5), 0)
        facts = {"Q1": film("Q1", "D1"), "Q2": film("Q2", "D1")}
        self.assertEqual(engine.affinities({"Q1": 1.5, "Q2": 0}, facts), engine.affinities({"Q1": 1.5}, facts))

    def test_favourites_list_survives_a_watched_file(self):
        """A film on the member's favourites list keeps its weight when a file also marks it watched."""
        listed = [{"title": "Favourite Movies", "link": "x", "slugs": ["q7"]}]
        watched = {"films": [{"title": "q7", "year": 2000, "rating": None, "liked": False, "favourite": False}], "watchlist": []}
        out = self.run_sample(lists=listed, export=watched, titles={("q7", 2000): "Q7"})
        self.assertIn("D4", out["taste"]["directors"])

    def test_loved_director_beats_disliked(self):
        facts = {"Q1": film("Q1", "D1"), "Q2": film("Q2", "D2")}
        aff = engine.affinities({"Q1": 1.5, "Q2": -1.5}, facts)
        good = engine.content_score(film("Q3", "D1"), aff, {})[0]
        bad = engine.content_score(film("Q4", "D2"), aff, {})[0]
        self.assertGreater(good, bad)

    def test_similarity_sign(self):
        a, b = {("directors", "D1"): 1.0}, {("directors", "D1"): -1.0}
        self.assertAlmostEqual(engine.similarity(a, a), 1)
        self.assertAlmostEqual(engine.similarity(a, b), -1)
        self.assertEqual(engine.similarity({}, a), 0)

    def test_genres_are_folded(self):
        self.assertEqual(engine.familiar_genres("science fiction film"), ["Science fiction"])
        self.assertEqual(engine.familiar_genres("romantic comedy"), ["Comedy", "Romance"])
        self.assertEqual(engine.familiar_genres("flashback film"), [])

    def test_series_order(self):
        facts = {"Q9": film("Q9", "D1", year=2026, series=["S1", "S2"])}
        cand = {q: film(q, "D1", year=y, series=[s]) for q, y, s in (
            ("Q1", 2021, "S1"), ("Q2", 1964, "S1"), ("Q3", 2028, "S1"), ("Q4", 2020, "S2"), ("Q5", 2020, "S3"), ("Q6", 2025, "S3"), ("Q7", 2039, "S1"), ("Q8", 2041, "S1"))}
        labels = {"S1": "Dune", "S2": "BBC's 100 Greatest Films", "S3": "Other"}
        with mock.patch.object(wikidata, "names", lambda *a: labels):
            self.assertEqual(engine._series(None, cand, facts, ["Q9"]), ({"Q1", "Q6", "Q7", "Q8"}, {"Q2", "Q3"}))

    def test_matches_favour_ordinary_members(self):
        person = lambda name, closeness: {"person": {"username": name}, "closeness": closeness}
        ranked = [person("friend", 0)] + [person(f"star{i}", 0.9) for i in range(5)] + \
                 [person(f"member{i}", 0.5) for i in range(9)] + [person("stranger", 0)]
        shown = [p["person"]["username"] for p in engine._match_list(ranked, ["friend"], {f"star{i}" for i in range(5)})]
        self.assertEqual(shown, ["friend", "star0", "star1", "member0", "member1", "member2", "member3", "member4"])

    def test_quality(self):
        score = lambda rating, votes: engine.quality({"rating": rating, "votes": votes})
        self.assertGreater(score(8, 900), score(6.8, 900))
        self.assertGreater(score(6.8, 900), score(5, 900))
        self.assertEqual((score(2, 10), engine.quality(None)), (0, 0))

    def item(self, qid, by, votes=9000, score=5, star="", genres=("Drama",), **lanes):
        return {"film": dict(film(qid, by), genres=list(genres)), "votes": votes, "score": score, "actor": (0.5, star, []), "vibe": (0.5, [], []),
                "lanes": dict(dict.fromkeys(("director", "actor", "vibe", "people", "similar"), 0), **lanes)}

    def test_four_picks_each_have_their_own_reason(self):
        items = [self.item("Q1", "D1", score=9, director=2, vibe=1, people=1), self.item("Q2", "D1", score=8, director=2),
                 self.item("Q3", "D3", director=1.5), self.item("Q4", "D4", star="Ann"), self.item("Q5", "D5", vibe=1.5),
                 self.item("Q6", "D6", votes=40, score=9, director=2)]
        items[3]["lanes"]["actor"] = 1.5
        four = mix.choose_four(items)
        self.assertEqual([(k, i["film"]["qid"]) for k, i in four],
                         [("everything", "Q1"), ("director", "Q3"), ("actor", "Q4"), ("vibe", "Q5")])  # Q6 is too obscure
        self.assertEqual([k for k, _ in mix.choose_four(items[:1])], ["everything"])

    def test_shuffled_four(self):
        lanes = {"director": 1, "actor": 1, "vibe": 1}
        items = [self.item(f"Q{i}", f"D{i // 2}", star=f"A{i}", score=20 - i, **lanes) for i in range(12)]
        slugs = lambda four: {i["film"]["slug"] for _, i in four}
        first, over = mix.shuffle_four(items, set())
        self.assertFalse(over)
        second, over = mix.shuffle_four(items, slugs(first))
        self.assertEqual(([k for k, _ in second], over), (list(mix.FOUR), False))
        self.assertFalse(slugs(first) & slugs(second))
        self.assertEqual(mix.shuffle_four(items, slugs([("", i) for i in items[:10]])), (first, True))  # ran out
        for i in items:
            i["lanes"]["vibe"] = 1 if i["film"]["slug"] in slugs(first) else 0.32
        self.assertTrue(mix.shuffle_four(items, slugs(first))[1])  # a vibe that hardly fits isn't worth offering
        for i in items[4:]:
            i["votes"], i["lanes"]["vibe"] = 10, 1
        for i in items[:4]:
            i["lanes"]["vibe"] = 1
        self.assertTrue(mix.shuffle_four(items, slugs([("", i) for i in items[:4]]))[1])  # only obscure ones left

    def test_shuffle_prefers_new_directors(self):
        items = [self.item("Q1", "D1", score=9, director=2), self.item("Q2", "D1", score=6.5, director=1),
                 self.item("Q3", "D2", score=6, director=1)]
        self.assertEqual(mix.choose_four(items, {"q1"})[0][1]["film"]["qid"], "Q3")

    def test_the_rest_is_varied(self):
        items = [self.item(f"Q{i}", "D1", score=9) for i in range(4)] + [self.item(f"N{i}", f"N{i}", votes=50, score=8) for i in range(6)] \
            + [self.item(f"P{i}", f"P{i}", score=4) for i in range(6)]
        rest = [i["film"]["qid"] for i in mix.choose_rest(items, [], 8)]
        self.assertEqual((len(rest), sum(q[0] == "Q" for q in rest), sum(q[0] == "N" for q in rest)), (8, 1, mix.NICHE_SHOWN))
        self.assertEqual(len(mix.choose_rest(items, [], 16)), 14)  # limits relax before the page looks empty

    def test_titles_spelled_differently(self):
        self.assertEqual(letterboxd.slugs("Kill Bill: Vol. 1", 2003), ["kill-bill-vol-1-2003", "kill-bill-vol-1"])
        self.assertEqual(letterboxd.slugs("Cléo from 5 to 7", None), ["cleo-from-5-to-7"])
        facts = {"Q1": film("Q1", "D1", year=2003), "Q2": film("Q2", "D1", year=1950)}
        titles = {("Kill Bill: Vol. 1", 2003), ("The Hunt", 2012), ("Odd One", 2020)}
        with mock.patch.multiple(wikidata, resolve_slugs=lambda s, x: {"kill-bill-vol-1": "Q1", "the-hunt": "Q2"},
                                 film_facts=lambda *a: facts, resolve_tmdb=lambda s, ids: {i: "Q" + i for i in ids}), \
             mock.patch.object(tmdb, "key", lambda: "k"), \
             mock.patch.object(tmdb, "_open", side_effect=lambda path, query, year: {"results": [
                 {"id": 8, "title": query + " II", "release_date": f"{year}-01-01"}, {"id": 7, "title": query, "release_date": "1950-01-01"},
                 {"id": 9, "title": query, "release_date": f"{year}-05-01"}]} if query == "Odd One" else {}):
            found = engine._other_spellings(Store(":memory:"), titles)
        self.assertEqual(found, {("Kill Bill: Vol. 1", 2003): "Q1", ("Odd One", 2020): "Q9"})  # another film is at "the-hunt"

    def test_watched_file_hides_other_spellings(self):
        seen = {"films": [{"title": "Q3", "year": 2000, "rating": None, "liked": False, "favourite": False}], "watchlist": []}
        with mock.patch.object(engine, "_other_spellings", lambda *a: {}):
            self.assertNotIn("q3", {p["slug"] for p in self.run_sample(export=seen)["picks"]})

    def test_no_actor_takes_over(self):
        items = [self.item(f"Q{i}", f"D{i}", star="Ann", score=9) for i in range(6)] + [self.item(f"P{i}", f"P{i}") for i in range(6)]
        self.assertEqual(sum(i["actor"][1] == "Ann" for i in mix.choose_rest(items, [], 6)), 2)

    def test_moods(self):
        self.assertEqual(set(mix.moods(["nostalgia", "first love", "witty"])), {"wistful", "playful"})
        self.assertEqual(mix.moods(["tragedy of the commons", "empire state building", "american dream"]).keys(), {"melancholy"})
        about = lambda words, cast: {"keywords": words, "cast": cast}
        taste = mix.Taste([(3, "Past Lives", "1"), (1, "Heat", "2")], {
            "1": about(["nostalgia", "grief"], [[1, "Ann"], [2, "Bo"]]), "2": about(["revenge"], [[1, "Ann"]])})
        strength, words, titles = taste.vibe(about(["wistful", "loneliness"], []))
        self.assertEqual((set(words), titles), ({"wistful", "melancholy"}, ["Past Lives"]))
        self.assertGreater(strength, taste.vibe(about(["revenge"], []))[0])
        self.assertEqual(taste.actor(about([], [[2, "Bo"], [1, "Ann"]]))[1:], ("Ann", ["Past Lives", "Heat"]))
        self.assertEqual((taste.vibe(about([], [])), taste.actor(about([], []))), ((0.0, [], []), (0.0, "", [])))

    def test_reach(self):
        self.assertEqual((mix.reach(0), mix.reach(10 ** 6)), (0, 1))
        about = {"votes": 900}
        self.assertEqual((mix.votes({"year": 2020}, about, 2026), mix.votes({"year": 2026}, about, 2026)), (900, 1800))

    def run_sample(self, key="", similar=None, lists=(), titles=None, **options):
        facts = {f["qid"]: f for f in [
            film("Q1", "D1"), film("Q2", "D2", "G2"), film("Q3", "D1"), film("Q4", "D1", year=2999),
            film("Q5", "D1", runtime=12), film("Q6", "D3"), film("Q7", "D4")]}
        entry = lambda slug, rating: {"guid": slug, "title": slug, "year": 2000, "slug": slug, "tmdb": None,
                                      "rating": rating, "liked": False, "when": 1}
        members = {
            "me": {"username": "me", "name": "Me", "films": [entry("q1", 5.0), entry("q2", 1.0)], "lists": list(lists)},
            "pal": {"username": "pal", "name": "Pal", "films": [entry("q1", 5.0), entry("q6", 5.0)],
                    "lists": [{"title": "L", "link": "https://letterboxd.com/pal/list/l/", "slugs": ["q1"]}]}}
        with mock.patch.object(letterboxd, "fetch_member", lambda s, u, age=0: members[u]), \
             mock.patch.multiple(
                 wikidata,
                 resolve_slugs=lambda s, slugs: {x: x.upper() for x in slugs if x},
                 resolve_tmdb=lambda s, ids: {i: "Q" + i for i in ids if i}, resolve_titles=lambda s, films: titles or {},
                 film_facts=lambda s, ids, partial=False: {q: facts[q] for q in ids if q in facts},
                 films_by_people=lambda *a: ["Q1", "Q2", "Q3", "Q4", "Q5", "Q6"], films_by_genres=lambda *a: [],
                 names=lambda s, films, fields=None: {"D1": "D1", "D2": "D2", "D3": "D3", "D4": "D4", "G1": "horror film", "G2": "war film"}):
            with mock.patch.object(tmdb, "key", lambda: key), mock.patch.object(tmdb, "_open", side_effect=similar) as net:
                self.tmdb_calls = net
                return engine.recommend(Store(":memory:"), "me", compare=["pal"], **options)

    def test_recommend_end_to_end(self):
        """Seen, unreleased and short films stay out. A close match's favourite gets in, with the reason."""
        out, after = self.run_sample(), self.run_sample(seen=["q3"])
        self.assertEqual(out["tmdb"], "off")
        self.tmdb_calls.assert_not_called()
        self.assertEqual([p["slug"] for p in after["picks"]], ["q6"])
        self.assertEqual(out["taste"]["genres"], ["Horror"])
        self.assertEqual({p["slug"] for p in out["picks"]}, {"q3", "q6"})
        self.assertEqual((out["picks"][0]["kind"], out["started_over"]), ("everything", False))
        self.assertTrue(self.run_sample(passed=["q3", "q6"])["started_over"])  # nothing else to offer
        why = {p["slug"]: p["why"] for p in out["picks"]}
        self.assertIn("Directed by D1, and you gave Film Q1 ★★★★★", why["q3"])
        self.assertIn("Pal gave it ★★★★★", why["q6"])
        self.assertEqual(out["people"][0]["shared"], 1)
        self.assertEqual([f["title"] for f in out["lists"][0]["liked"]], ["Film Q1"])
        self.assertEqual([(b["title"], b["you"], b["them"]) for b in out["people"][0]["both"]], [("Film Q1", "★★★★★", "★★★★★")])

    def test_similar_films_and_posters(self):
        def answer(path, **_):
            if path == "/movie/1/recommendations":
                return {"results": [{"id": 7, "poster_path": "/seven.jpg", "vote_count": 900, "vote_average": 8},
                                    {"id": 3, "poster_path": "/other.jpg", "vote_count": 900, "vote_average": 8}]}
            return {"poster_path": "/other.jpg"} if path == "/movie/3" else {}
        out = self.run_sample(key="k", similar=answer)
        picks = {p["slug"]: p for p in out["picks"]}
        self.assertEqual(out["tmdb"], "on")
        self.assertIn("TMDB recommends it to people who like Film Q1", picks["q7"]["why"])
        self.assertFalse([w for w in picks["q3"]["why"] if w.startswith("TMDB")])  # same director as Q1
        self.assertEqual((picks["q7"]["poster"], picks["q3"]["poster"], picks["q6"]["poster"]), ("/seven.jpg", "/other.jpg", ""))

    def test_tmdb_trouble_never_blocks_picks(self):
        for error, state in ((tmdb.KeyRejected("no"), "rejected"), (tmdb.TmdbError("down"), "on")):
            with mock.patch.object(tmdb.sys, "stderr", io.StringIO()):
                out = self.run_sample(key="k", similar=error)
            self.assertEqual(out["tmdb"], state)
            self.assertEqual({p["slug"] for p in out["picks"]}, {"q3", "q6"})


class TmdbTests(unittest.TestCase):
    def test_key_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, ".env")
            with open(path, "w") as f:
                f.write("# note\nTMDB_KEY = 'from-file'\n")
            with mock.patch.object(tmdb, "ENV_FILE", path), mock.patch.dict(os.environ, clear=True):
                self.assertEqual(tmdb.key(), "from-file")
                os.environ["TMDB_KEY"] = "from-env"
                self.assertEqual(tmdb.key(), "from-env")
            with mock.patch.object(tmdb, "ENV_FILE", path + "x"), mock.patch.dict(os.environ, clear=True):
                self.assertEqual(tmdb.key(), "")

    def test_add_key(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, clear=True), \
             mock.patch.object(tmdb, "ENV_FILE", os.path.join(folder, ".env")), mock.patch.object(tmdb, "_open") as net:
            for junk in ("", "python3 add_key.py", "a" * 31, "a" * 32 + "\nOTHER=1"):
                self.assertFalse(add_key.save(junk)[0])
            self.assertFalse(os.path.exists(tmdb.ENV_FILE))
            for good in ("a1" * 16, "eyJab.cd-e.f_g"):
                ok, message = add_key.save(good + "\n")
                self.assertTrue(ok)
                self.assertNotIn(good, message)
                self.assertEqual(tmdb.key(), good)
            net.side_effect = tmdb.KeyRejected("no")
            self.assertFalse(add_key.save("b2" * 16)[0])

    def test_token_goes_in_header_and_short_key_in_address(self):
        for secret in ("t" * 200, "a" * 32):
            with mock.patch.object(tmdb, "key", lambda: secret), \
                 mock.patch.object(tmdb.urllib.request, "urlopen", return_value=io.BytesIO(b"{}")) as net:
                tmdb._open("/movie/1")
            req = net.call_args[0][0]
            self.assertEqual("api_key=" in req.full_url, len(secret) == 32)
            self.assertEqual(req.has_header("Authorization"), len(secret) == 200)

    def test_rejected_key(self):
        error = urllib.error.HTTPError("u", 401, "x", {}, None)
        with mock.patch.object(tmdb.urllib.request, "urlopen", side_effect=error), self.assertRaises(tmdb.KeyRejected):
            tmdb._open("/movie/1")

    def test_poorly_rated_films_and_odd_paths_are_dropped(self):
        results = [{"id": 1, "vote_count": 500, "vote_average": 3}, {"id": 2, "poster_path": "/x.jpg?<b>", "vote_count": 9}]
        store = Store(":memory:")
        with mock.patch.object(tmdb, "_open", return_value={"results": results}):
            self.assertEqual(tmdb.similar(store, ["5"]), {"5": ["2"]})
        self.assertEqual(store.get("movie2:2", 60),
                         {"poster": "", "backdrop": "", "overview": "", "rating": 0, "votes": 9})


if __name__ == "__main__":
    unittest.main()
