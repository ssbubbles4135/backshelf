"use strict";
const $ = (id) => document.getElementById(id);

/** Build an element. Text always goes in as text, never as HTML. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k in node ? (node[k] = v) : node.setAttribute(k, v);
  node.append(...children.filter((c) => c != null));
  return node;
}

/** Things remembered in this browser only. */
const saved = {
  read(key, fallback) {
    try { return JSON.parse(localStorage.getItem("backshelf:" + key)) ?? fallback; } catch { return fallback; }
  },
  write(key, value) {
    try { localStorage.setItem("backshelf:" + key, JSON.stringify(value)); return true; } catch { return false; }
  },
  forget(key) {
    try { localStorage.removeItem("backshelf:" + key); } catch { /* nothing was saved */ }
  },
};

const state = {
  favourites: saved.read("favourites", [null, null, null, null]), compare: saved.read("compare", []),
  export: null, exportFor: "", picks: [], user: "", genre: "", selected: "", passed: [],
};
let latest = 0;

async function api(path, options) {
  let res;
  try { res = await fetch(path, options); } catch { throw new Error("Can’t reach Backshelf. Check your connection and try again."); }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || "Something went wrong. Try again.");
  return body;
}

function say(id, text, isError = false) {
  $(id).textContent = text;
  $(id).classList.toggle("error", isError);
}

/** Capitals for labels: "coming of age" becomes "Coming of Age". Sentences keep their own. */
const titleCase = (text) => text.replace(/[A-Za-z][A-Za-z’']*/g, (w, at) =>
  at && /^(a|an|and|for|in|of|on|or|the|to|with)$/i.test(w) ? w.toLowerCase() : w[0].toUpperCase() + w.slice(1));
/** Run the loading bar above one status message, or above none. */
function working(id) {
  document.querySelectorAll(".progress").forEach((p) => p.classList.toggle("working", p.id === id));
}

const listOf = (items) => new Intl.ListFormat("en").format(items);
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const filmLink = (slug) => `https://letterboxd.com/film/${encodeURIComponent(slug)}/`;
const image = (path, size) => `https://image.tmdb.org/t/p/${size}${path}`;
const external = (href, ...content) => el("a", { href, target: "_blank", rel: "noopener" }, ...content);
const cleanName = (text) => text.trim().toLowerCase().replace(/^.*letterboxd\.com\//, "").replace(/^@|\/.*$/g, "");
const onPhone = matchMedia("(max-width: 60rem)");
const calm = matchMedia("(prefers-reduced-motion: reduce)");

/** Rearrange the page with a smooth transition where the browser can do that. */
function rearrange(change) {
  if (document.startViewTransition && !calm.matches && !document.hidden) {
    const move = document.startViewTransition(change);
    move.ready.catch(() => {}); // a newer change cut this one short
    move.finished.catch(() => {});
  } else change();
}

/* Posters */

/** A steady number per title, so a film without a poster always gets the same colour. */
const hash = (text) => [...text].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7);

function art(film, size) {
  const blank = () => {
    const tile = el("span", { className: "blank" }, film.title);
    tile.style.setProperty("--own", hash(film.title) % 360);
    return tile;
  };
  const frame = el("span", { className: "art" });
  if (film.poster) {
    const img = el("img", { alt: "", loading: "lazy", decoding: "async", src: image(film.poster, size) });
    img.addEventListener("error", () => img.replaceWith(blank()));
    frame.append(img);
  } else {
    frame.append(blank());
  }
  return frame;
}

/**
 * Tint the whole page with the strongest colour in a poster.
 * Works in OKLab, where equal steps look equal, so every tint stays readable.
 */
function lightRoom(film) {
  if (!film?.poster) return;
  const img = new Image();
  img.crossOrigin = "anonymous";
  img.addEventListener("load", () => {
    if (state.selected !== film.slug || !document.body.classList.contains("has-results")) return;
    const canvas = el("canvas", { width: 24, height: 36 });
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, 24, 36);
    const { data } = ctx.getImageData(0, 0, 24, 36);
    const bins = Array.from({ length: 24 }, () => ({ a: 0, b: 0, weight: 0 }));
    for (let i = 0; i < data.length; i += 4) {
      const [r, g, b] = [data[i], data[i + 1], data[i + 2]].map((v) => (v / 255) ** 2.2);
      const l = Math.cbrt(0.4122 * r + 0.5363 * g + 0.0515 * b);
      const m = Math.cbrt(0.2119 * r + 0.6807 * g + 0.1074 * b);
      const s = Math.cbrt(0.0883 * r + 0.2817 * g + 0.63 * b);
      const A = 1.978 * l - 2.4286 * m + 0.4506 * s, B = 0.0259 * l + 0.7828 * m - 0.8087 * s;
      const chroma = Math.hypot(A, B);
      if (chroma < 0.03) continue;
      const bin = bins[Math.floor(((Math.atan2(B, A) / Math.PI + 1) / 2) * 24) % 24];
      bin.a += A * chroma; bin.b += B * chroma; bin.weight += chroma;
    }
    const best = bins.reduce((x, y) => (y.weight > x.weight ? y : x));
    const root = document.documentElement.style;
    const before = parseFloat(root.getPropertyValue("--hue")) || 28;
    let hue = (Math.atan2(best.b, best.a) * 180) / Math.PI;
    hue += Math.round((before - hue) / 360) * 360; // turn the short way round
    if (best.weight) root.setProperty("--hue", hue.toFixed(1));
    root.setProperty("--tint", Math.min(1, best.weight / 12).toFixed(2)); // black and white posters give a grey room
  });
  img.src = image(film.poster, "w92");
}

/* Picks */

const recommended = () => state.picks.filter((p) => p.kind);
const others = () => state.picks.filter((p) => !p.kind && (!state.genre || p.genres.includes(state.genre)));
const shownPicks = () => [...recommended(), ...others()];
const CHOSEN_FOR = {
  everything: () => ["Best Match Overall"],
  director: (who) => ["Director", who],
  actor: (who) => ["Actor", who],
  vibe: (mood) => ["Vibe", titleCase(mood)],
};

function drawGenres() {
  const counts = new Map();
  state.picks.filter((p) => !p.kind).forEach((p) => p.genres.forEach((g) => counts.set(g, (counts.get(g) || 0) + 1)));
  const names = [...counts].filter(([, n]) => n > 1).sort((a, b) => b[1] - a[1]).slice(0, 9).map(([g]) => g);
  if (!names.includes(state.genre)) state.genre = "";
  $("genres").replaceChildren(...["", ...names].map((g) => {
    const chip = el("button", { type: "button", "aria-pressed": String(g === state.genre) }, titleCase(g || "All"));
    chip.addEventListener("click", () => {
      state.genre = g;
      [...$("genres").children].forEach((c) => c.setAttribute("aria-pressed", c === chip));
      rearrange(() => {
        drawPicks();
        if (!onPhone.matches && !shownPicks().some((p) => p.slug === state.selected)) select(others()[0]);
      });
    });
    return chip;
  }));
}

function pickCard(film, i) {
  const [label, detail] = film.kind ? CHOSEN_FOR[film.kind](film.because) : [];
  const node = el("button", { type: "button", className: "pick", "aria-pressed": String(film.slug === state.selected) },
    art(film, film.kind ? "w500" : "w342"),
    el("span", {}, el("strong", {}, film.title), el("small", {}, String(film.year)),
      label ? el("span", { className: "chosen" }, detail ? `${label}: ` : label, detail ? el("b", {}, detail) : null) : null));
  node.dataset.slug = film.slug;
  node.style.setProperty("--i", i);
  node.style.viewTransitionName = "film-" + film.slug;
  node.addEventListener("click", () => { select(film); openSheet(node); });
  return node;
}

function drawPicks() {
  $("four").replaceChildren(...recommended().map(pickCard));
  $("grid").replaceChildren(...others().map((film, i) => pickCard(film, i + 4)));
}

function runtime(minutes) {
  if (!minutes) return null;
  const h = Math.floor(minutes / 60), m = minutes % 60;
  return [h && `${h} h`, m && `${m} min`].filter(Boolean).join(" ");
}

function select(film) {
  const panel = $("detail");
  state.selected = film?.slug || "";
  document.querySelectorAll(".pick").forEach((n) => n.setAttribute("aria-pressed", n.dataset.slug === state.selected));
  panel.hidden = !film;
  if (!film) return;
  lightRoom(film);
  const seen = el("button", { type: "button", className: "primary" }, "I’ve Seen It");
  seen.addEventListener("click", () => markSeen(film));
  const close = el("button", { type: "button", className: "close" }, "Close");
  close.addEventListener("click", closeSheet);
  const still = film.backdrop && el("div", { className: "still" }, el("img", { alt: "", src: image(film.backdrop, "w780") }));
  if (still) still.firstChild.addEventListener("error", () => still.remove());
  panel.replaceChildren(...[close, still, el("div", { className: "about" },
    el("h3", {}, film.title),
    el("p", { className: "facts" }, film.directors.length ? `Directed by ${listOf(film.directors)}` : "", el("br"),
      [film.year, runtime(film.runtime), film.genres.map(titleCase).join(", ")].filter(Boolean).join(", ")),
    film.overview ? el("p", { className: "overview" }, film.overview) : null,
    el("p", { className: "label" }, "Why It’s Here"),
    el("ul", {}, ...(film.why.length ? film.why : ["Close to the films you rate highly"]).map((w) => el("li", {}, w))),
    el("div", { className: "actions" }, seen, external(filmLink(film.slug), "Open on Letterboxd")))].filter(Boolean));
  panel.scrollTop = 0;
}

/* On small screens the selected film opens as a sheet over the wall. */
let sheetFrom = null;
function openSheet(from) {
  if (!onPhone.matches) return;
  sheetFrom = from;
  $("detail").classList.add("open");
  $("scrim").hidden = false;
  $("detail").querySelector(".close").focus({ preventScroll: true });
}
function closeSheet() {
  if (!$("detail").classList.contains("open")) return;
  $("detail").classList.remove("open");
  $("scrim").hidden = true;
  sheetFrom?.focus({ preventScroll: true });
}
$("scrim").addEventListener("click", closeSheet);
addEventListener("keydown", (e) => { if (e.key === "Escape") closeSheet(); });
onPhone.addEventListener("change", closeSheet);

document.querySelector(".wallside").addEventListener("keydown", (e) => {
  const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key], here = e.target.closest(".pick");
  const cards = [...document.querySelectorAll(".pick")], next = step && here && cards[cards.indexOf(here) + step];
  if (!next) return;
  e.preventDefault();
  next.focus();
  if (!onPhone.matches) next.click();
});

function markSeen(film) {
  const key = "seen:" + state.user, visible = shownPicks(), at = visible.indexOf(film);
  saved.write(key, [...new Set([...saved.read(key, []), film.slug])]);
  closeSheet();
  find({ keep: (visible[at + 1] || visible[at - 1])?.slug || "", passed: state.passed });
}

/* Results */
function headline({ taste }) {
  const lean = taste.genres.map((g) => (g === "LGBTQ" || g === "Christmas" ? g : g.toLowerCase())).slice(0, 3);
  if (!lean.length) return "We’re still learning what you like. Add your top four to get closer.";
  let text = `You go for ${listOf(lean)} films`;
  if (taste.directors.length) text += `, especially by ${listOf(taste.directors.slice(0, 2))}`;
  return text + ".";
}

function miniFilm(film, ...notes) {
  const link = external(filmLink(film.slug), art(film, "w185"), ...notes);
  link.className = "mini";
  link.title = film.title;
  if (!notes.length) link.setAttribute("aria-label", film.title);
  return link;
}

function personEntry(p) {
  const name = external(`https://letterboxd.com/${p.username}/`, p.name);
  name.className = "name";
  const entry = el("div", { className: "entry" }, name,
    el("p", {}, p.common.length ? `You both like ${listOf(p.common.map((c, i) => (/^[A-Z][a-z-]+( [a-z]+)*$/.test(c) && c !== "Christmas" ? c.toLowerCase() : c)))}` : "No shared favourites yet"));
  if (p.both.length) {
    entry.append(el("div", { className: "minis" }, ...p.both.map((b) => miniFilm(b,
      b.you && b.them ? el("span", {}, `You ${b.you}`) : null, b.them ? el("span", {}, `Them ${b.them}`) : null))));
  } else {
    entry.append(el("p", {}, "No films in common in their recent diary"));
  }
  if (p.added) {
    const remove = el("button", { type: "button" }, `Remove ${p.username}`);
    remove.addEventListener("click", () => {
      state.compare = state.compare.filter((u) => u !== p.username);
      saved.write("compare", state.compare);
      find({ keep: state.selected, passed: state.passed });
    });
    entry.append(remove);
  }
  return entry;
}

function directorEntry(d) {
  return el("div", { className: "entry" }, el("p", { className: "name" }, d.name),
    el("div", { className: "minis" }, ...d.start.map((f) => miniFilm(f, f.title))));
}

function listEntry(l) {
  const films = [...l.liked, ...l.picks].slice(0, 3);
  const fan = el("div", { className: "fan" }, ...films.map((f, n) => {
    const poster = art(f, "w185");
    poster.style.setProperty("--n", n);
    return poster;
  }));
  const name = external(l.link, l.title);
  name.className = "name";
  const titles = (films) => listOf(films.map((f) => f.title));
  return el("div", { className: "entry" }, fan, el("div", {}, name, el("p", {}, `By ${l.by}`),
    el("p", {}, l.liked.length ? `Has ${titles(l.liked)}, which you like` : `Has ${titles(l.picks)} from your picks`)));
}

function render(data, keep) {
  if (history.state?.home) history.pushState(null, ""); // Back returns to the front page
  document.body.classList.add("has-results");
  $("headline").textContent = state.headline = headline(data);
  const orNone = (nodes, text) => (nodes.length ? nodes : [el("p", { className: "hint" }, text)]);
  state.picks = data.picks; // before any animation, so a quick second click sees the new films
  const draw = () => {
    drawGenres();
    drawPicks();
    select(state.picks.find((p) => p.slug === keep) || shownPicks()[0]);
  };
  $("results").hidden = false;
  const wall = document.querySelector(".wallside");
  wall.classList.remove("arriving");
  $("four").classList.remove("arriving");
  if (keep == null) {
    draw();
    void wall.offsetWidth; // restart the entrance
    wall.classList.add("arriving");
  } else {
    rearrange(draw);
  }
  $("tmdb-credit").hidden = data.tmdb !== "on";
  $("tmdb-problem").hidden = data.tmdb !== "rejected";
  $("people").replaceChildren(...orNone(data.people.map(personEntry), "Nobody close yet. Compare with a friend, or add your top four."));
  $("directors").replaceChildren(...orNone(data.directors.map(directorEntry), "Add more films to see new directors here."));
  $("lists").replaceChildren(...orNone(data.lists.filter((l) => l.link.startsWith("https://letterboxd.com/")).map(listEntry), "No lists overlap with your films yet."));
}

/** Load posters before showing them, but don't hold the page up for a slow one. */
const loadPosters = (films) => Promise.race([new Promise((done) => setTimeout(done, 1200)),
  Promise.all(films.filter((f) => f.poster).map((f) => { const img = new Image(); img.src = image(f.poster, "w500"); return img.decode().catch(() => {}); }))]);

/** Deal in a new four. The wall below stays put, apart from films that moved up into the four. */
function dealFour(data) {
  const four = data.picks.filter((p) => p.kind), fresh = data.picks.filter((p) => !p.kind);
  const used = new Set(four.map((p) => p.slug));
  const kept = state.picks.filter((p) => !p.kind && !used.has(p.slug)), have = new Set(kept.map((p) => p.slug));
  state.picks = [...four, ...[...kept, ...fresh.filter((p) => !have.has(p.slug))].slice(0, fresh.length)];
  drawGenres();
  drawPicks();
  select(four[0]);
  $("four").classList.remove("arriving");
  document.querySelector(".wallside").classList.remove("arriving");
  void $("four").offsetWidth; // restart the entrance
  $("four").classList.add("arriving");
}

async function find({ keep, from = "message", passed = [], deal = false } = {}) {
  const username = $("username").value.trim();
  if (!username) { say("message", "Enter your Letterboxd username first.", true); $("username").focus(); return false; }
  const request = ++latest, user = cleanName(username);
  loadHistory(user);
  const button = document.querySelector("#lookup .primary");
  button.disabled = true;
  const waiting = deal ? $("four") : document.querySelector(".wallside");
  waiting.classList.add("busy");
  $("shuffle").disabled = true;
  working(from);
  say("shuffle-message", "");
  say(from, from === "shuffle-message" ? "" : "Reading your diary and finding films…");
  const slow = setTimeout(() => request === latest && say(from, "Still going. A first visit can take up to a minute."), 6000);
  try {
    const data = await api("/api/recommend", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, favourites: state.favourites.filter(Boolean).map((f) => f.qid),
        compare: state.compare, seen: saved.read("seen:" + user, []), export: state.export, passed }),
    });
    if (deal) await loadPosters(data.picks.filter((p) => p.kind));
    if (request !== latest) return true;
    state.user = data.member.username;
    state.passed = data.started_over ? [] : passed;
    saved.write("username", state.user);
    say(from, "");
    if (deal) dealFour(data);
    else render(data, keep);
    if (data.started_over) say("shuffle-message", "That’s every strong match, so here are your best four again.");
    return true;
  } catch (e) {
    if (request === latest) say(from, e.message, true);
    return false;
  } finally {
    clearTimeout(slow);
    waiting.classList.remove("busy");
    if (request === latest) { button.disabled = false; $("shuffle").disabled = false; working(""); }
  }
}

$("lookup").addEventListener("submit", (e) => { e.preventDefault(); find(); });

$("compare").addEventListener("submit", async (e) => {
  e.preventDefault();
  const friend = cleanName($("friend").value);
  if (!friend) return say("compare-message", "Enter a username to compare with.", true);
  const before = state.compare;
  state.compare = [...new Set([friend, ...before])].slice(0, 10);
  if (!(await find({ keep: state.selected, from: "compare-message", passed: state.passed }))) { state.compare = before; return; }
  if (!document.querySelector(`#people a[href="https://letterboxd.com/${CSS.escape(friend)}/"]`)) {
    state.compare = before;
    return say("compare-message", `Couldn’t find any public films for “${friend}”.`, true);
  }
  saved.write("compare", state.compare);
  $("friend").value = "";
});

/** Swap in four films that haven't been offered since the page loaded. */
$("shuffle").addEventListener("click", async () => {
  const offered = recommended().map((p) => p.slug);
  await find({ deal: true, from: "shuffle-message", passed: [...new Set([...state.passed, ...offered])] });
  $("shuffle").focus({ preventScroll: true });
});

/* Full history */
function loadHistory(user) {
  if (state.exportFor && state.exportFor !== user) state.export = null; // someone else's films
  state.export ||= saved.read("history:" + user, null);
  if (state.export) state.exportFor = user;
  describeHistory();
}

function describeHistory() {
  const films = state.export?.films || [], rated = films.filter((f) => f.rating != null).length;
  $("forget").hidden = !state.export;
  const four = state.favourites.filter(Boolean).length;
  if (!state.export) {
    $("improve-note").textContent = four === 4 ? "Add your full history" : "Add your top four and full history";
    return say("export-status", "");
  }
  const parts = [films.length && plural(films.length, "watched film"), state.export.watchlist.length && `${state.export.watchlist.length} from your watchlist`].filter(Boolean);
  const advice = films.length && !rated ? "They have no ratings, so add ratings.csv too." : `${rated} of them rated.`;
  $("improve-note").textContent = films.length && !rated ? `Using ${plural(films.length, "watched film")}. Add ratings.csv so it knows which you liked`
    : `Using ${listOf(parts)}${four < 4 ? ". Add your top four too" : ""}`;
  say("export-status", `Using ${listOf(parts)}. ${films.length ? advice : ""} Saved in this browser only.`);
}

$("export").addEventListener("change", async (e) => {
  const files = [...e.target.files];
  if (!files.length) return;
  say("export-status", files.length > 1 ? `Reading ${files.length} files…` : "Reading your films…");
  working("export-status");
  const loaded = state.export || { username: "", films: [], watchlist: [] };
  try {
    for (const file of files) {
      const csv = file.name.toLowerCase().endsWith(".csv");
      const part = await api("/api/export" + (csv ? "?name=" + encodeURIComponent(file.name) : ""), {
        method: "POST", headers: { "Content-Type": csv ? "text/csv" : "application/zip" }, body: file });
      loaded.username ||= part.username;
      loaded.films = addFilms(loaded.films, part.films);
      loaded.watchlist = addFilms(loaded.watchlist, part.watchlist);
      state.export = loaded;
    }
    if (!$("username").value) $("username").value = loaded.username;
    const user = cleanName($("username").value);
    state.exportFor = user;
    describeHistory();
    const kept = !user || saved.write("history:" + user, loaded);
    if (!user) working("");
    else if (!(await find({ from: "export-status" }))) return; // its error is already showing
    describeHistory();
    if (!kept) say("export-status", "Added, but it’s too big to save, so add it again next visit.");
  } catch (err) {
    say("export-status", err.message, true);
    working("");
  } finally {
    e.target.value = "";
  }
});

$("forget").addEventListener("click", () => {
  saved.forget("history:" + state.exportFor);
  state.export = null;
  state.exportFor = "";
  describeHistory();
  if (state.user) find();
});

/** Combine files, so ratings.csv fills in the ratings missing from watched.csv. */
function addFilms(old, more) {
  const films = new Map(old.map((f) => [`${f.title}|${f.year}`, f]));
  for (const f of more) {
    const key = `${f.title}|${f.year}`, had = films.get(key);
    films.set(key, had ? { ...had, rating: f.rating ?? had.rating, liked: f.liked || had.liked, favourite: f.favourite || had.favourite } : f);
  }
  return [...films.values()];
}

/* Top four pickers */
function slot(i) {
  const label = (f) => (f ? `${f.title} (${f.year})` : "");
  const input = el("input", { type: "text", role: "combobox", autocomplete: "off", "aria-expanded": "false", "aria-controls": `options-${i}`,
    "aria-label": `Top four, film ${i + 1}`, placeholder: "Film title" });
  const options = el("ul", { className: "options", id: `options-${i}`, role: "listbox", hidden: true });
  const root = el("div", { className: "slot" }, input, options);
  let timer, found = [], active = -1, asked = 0;

  const show = () => { input.value = label(state.favourites[i]); root.classList.toggle("filled", !!state.favourites[i]); };
  const close = () => { options.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
  const set = (film) => { state.favourites[i] = film; saved.write("favourites", state.favourites); describeHistory(); };
  const choose = (film) => { asked++; set(film); show(); close(); };
  const highlight = (n) => {
    active = n;
    [...options.children].forEach((o, k) => o.setAttribute("aria-selected", k === n));
    input.setAttribute("aria-activedescendant", `option-${i}-${n}`);
  };
  const list = (...nodes) => { options.replaceChildren(...nodes); options.hidden = false; input.setAttribute("aria-expanded", "true"); };

  input.addEventListener("input", () => {
    clearTimeout(timer);
    const mine = ++asked, text = input.value.trim();
    if (state.favourites[i]) { set(null); root.classList.remove("filled"); }
    if (text.length < 2) return close();
    timer = setTimeout(async () => {
      try { found = await api("/api/search?q=" + encodeURIComponent(text)); } catch (e) { found = []; if (mine === asked) list(el("li", { className: "none" }, e.message)); return; }
      if (mine !== asked) return;
      if (!found.length) return list(el("li", { className: "none" }, "No film by that title. Try the original title."));
      list(...found.map((film, n) => {
        const option = el("li", { role: "option", id: `option-${i}-${n}` }, label(film));
        option.addEventListener("mousedown", (e) => { e.preventDefault(); choose(film); });
        return option;
      }));
      highlight(0);
    }, 300);
  });
  input.addEventListener("keydown", (e) => {
    if (options.hidden || !found.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      highlight((active + (e.key === "ArrowDown" ? 1 : -1) + found.length) % found.length);
    } else if (e.key === "Enter") { e.preventDefault(); choose(found[active]); }
    else if (e.key === "Escape") close();
  });
  input.addEventListener("blur", () => { clearTimeout(timer); asked++; close(); show(); });
  show();
  return root;
}
$("slots").append(...[0, 1, 2, 3].map(slot));

/* Front page */
api("/api/wall").then((paths) => {
  $("wall").replaceChildren(...paths.map((p) => el("img", { alt: "", src: image(p, "w342") })));
}).catch(() => { /* the wall is decoration */ });

const welcome = $("headline").textContent;

function showHome() {
  latest++; // drop a search that is still running
  working("");
  document.querySelector("#lookup .primary").disabled = false;
  $("shuffle").disabled = false;
  say("message", "");
  closeSheet();
  document.body.classList.remove("has-results");
  $("results").hidden = true;
  $("improve").open = false;
  $("headline").textContent = welcome;
  document.documentElement.style.removeProperty("--hue");
  document.documentElement.style.removeProperty("--tint");
  scrollTo(0, 0);
}

function showResults() {
  document.body.classList.add("has-results");
  $("results").hidden = false;
  $("headline").textContent = state.headline;
  $("username").value = state.user;
  select(state.picks.find((p) => p.slug === state.selected) || shownPicks()[0]);
}

$("home").addEventListener("click", (e) => {
  if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return; // let a new tab open
  e.preventDefault();
  if (document.body.classList.contains("has-results")) {
    history.pushState({ home: true }, "");
    showHome();
  }
  scrollTo(0, 0);
});
addEventListener("popstate", (e) => {
  if (e.state?.home) showHome();
  else if (state.picks.length) showResults();
  else if ($("username").value) find();
});

$("username").value = saved.read("username", "");
if ($("username").value) history.state?.home ? loadHistory(cleanName($("username").value)) : find();
