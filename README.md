# Backshelf

Enter a Letterboxd username and get films, directors and lists that suit your taste, each with the reason it was picked.

## Run it

Needs Python 3.9 or newer. There is nothing to install.

    python3 server.py

Then open http://localhost:8420. A first lookup takes about 7 seconds. Repeat lookups are close to instant.

### Posters and similar films

These come from TMDB and need a free key. Without one, everything else still works.

1. Create a TMDB account and request a key at https://www.themoviedb.org/settings/api
2. Copy the key, then run `python3 add_key.py` (Mac). Or copy `.env.example` to `.env` and paste the key after `TMDB_KEY=`
3. Search again. There's no need to restart.

`.env` is ignored by git, and the key is never sent to the browser.

Run the tests with `python3 -m unittest discover -s tests`.

## Where the data comes from

| Source | Used for |
| --- | --- |
| Public RSS feed (`letterboxd.com/<user>/rss/`) | Latest 10 or so diary entries with ratings and likes, plus recent lists |
| The member's own export ZIP, or single CSVs from it (optional) | Full ratings, likes, top four and watchlist |
| Top four typed into the page (optional) | The strongest taste signal, which the feed leaves out |
| Wikidata | Directors, writers, cast, genres, running times, awards |
| TMDB (optional) | Posters, stills, synopses, and films recommended alongside your favourites |

Letterboxd's terms prohibit scraping, and its API is closed to recommendation projects, so profile pages are never fetched. Diary entries are kept once seen, so a profile gets richer with each visit.

## How picks are made

1. Each film is weighted by how far it sits above or below that member's average rating. Likes add to this, and top four films count most.
2. Weights add up into an affinity for each director, writer, cinematographer, composer, actor, genre, country and decade.
3. Unseen films are scored on those affinities, plus TMDB's recommendations for the member's favourites. With a TMDB key, shared lead actors and moods (folded from TMDB keywords) count too. Well-rated and widely seen films move up. Series start at the beginning, and films that lead up to one already logged are skipped.
4. "Your Next Four" are each chosen a different way: best match overall, then by director, actor and vibe. They need at least 3,000 TMDB votes and can't be sequels to something logged, unless nothing else fits. Shuffle skips every film already offered, leans away from the same directors, actors and moods, and starts over once the strong matches run out.
5. The rest are added one at a time, marking down whatever repeats a director, actor, genre or kind of reason already showing. At most three are niche (under 1,500 votes).

The tuning numbers are at the top of `finder/engine.py` and `finder/mix.py`.

## Files

- `server.py`: web server and API
- `finder/letterboxd.py`: feed and export reading
- `finder/wikidata.py`: film facts
- `finder/tmdb.py`: posters, similar films, and the front page mix (half popular films from the last two years, half well-known ones from the 1970s to 2010s, redrawn daily)
- `finder/engine.py`: taste profile, scoring and reasons
- `finder/mix.py`: moods, "Your Next Four", and variety in the rest
- `finder/store.py`: SQLite cache in `data/`
- `seeds.json`: popular public accounts. Their lists fill "Lists Worth Browsing", and their diaries show which genres are common. Their ratings don't affect picks. Remove anyone who asks.
- `static/`: the page

## Notes

- Films in an export are matched by title and year, then by Letterboxd address, then through a TMDB title search, because databases spell titles differently.
- Marking a film watched only hides it. Ratings, likes, the top four and "favourites" lists are what shape taste.
- A TMDB suggestion counts for less when the film has won no awards (`NO_AWARDS` in `finder/engine.py`).
- An uploaded history is kept in the browser's local storage, and "Forget These Films" removes it.
- The page takes its colour from the selected film's poster (`lightRoom` in `static/app.js`).

## Before putting this online

- By default the server listens on this computer only. `render.yaml` holds the settings for hosting on Render, which adds HTTPS. Type the TMDB key into Render as `TMDB_KEY`; it never goes in the code.
- Visits are counted with GoatCounter (https://backshelf.goatcounter.com), plus totals of searches, uploads and shuffles (`count` in `static/app.js`). To use another account, change its name in `static/index.html` and in the security policy in `server.py`.
- Requests are limited per visitor and overall (`LIMITS` in `server.py`). Search engines are told not to list the site until `X-Robots-Tag` is removed.
- On Render's free plan the saved film data is lost whenever the site sleeps. With a paid disk, set `DATA_DIR` to where it is mounted.
- Matching people by taste was removed. Doing it properly needs Letterboxd's API or visitors who opt in. The old version is in the first commit.
- TMDB's free key covers non-commercial use only. Its terms also bar AI or machine-learning apps, require the logo and notice in the footer, and limit caching to six months.
- Letterboxd's terms should be reviewed, or permission requested, before running a public service on its feeds.
