"""Chooses which films to show: four picks, each made a different way, then a varied mix.

Everything here works on scored items from engine.py. Each item carries "lanes": how much
of its case rests on its director, its lead actors, its mood, similar members, or TMDB pairings.
"""
import math
import re
from collections import Counter, defaultdict

# TMDB keywords are folded into moods by how their words start: "nostalgi" covers nostalgia and nostalgic.
MOODS = {
    "wistful": ("nostalgi", "wistful", "memories", "memory", "reminisc", "regret", "bittersweet", "childhood friend",
                "childhood sweetheart", "childhood home", "lost love", "first love", "reflective", "fate"),
    "melancholy": ("grief", "sadness", "melanchol", "lonel", "depress", "tragic", "tragedy", "heartbreak", "loss",
                   "dying", "death of", "funeral", "suicide", "mourning", "dreary", "isolation", "terminal illness"),
    "tender": ("romantic", "romance", "love triangle", "intimate", "loving", "adoring", "soulmate", "falling in love", "affection", "tender",
               "unlikely friendship", "forbidden love", "love affair", "compassion", "empath"),
    "tense": ("suspense", "tense", "intense", "paranoi", "obsess", "stalk", "kidnap", "cat and mouse", "frighten", "revenge",
              "manhunt", "survival", "anxious", "claustrophob"),
    "mind-bending": ("surreal", "magic realism", "alter ego", "split personality", "dual identity", "time travel",
                     "time loop", "time-manip", "metaphysical", "dream world", "dreamlike", "lucid dream", "hallucinat", "parallel", "alternate reality",
                     "breaking the fourth wall", "plot twist", "amnesia", "existential", "simulat"),
    "dark": ("nihil", "dark comedy", "greed", "narciss", "self destruct", "harsh", "rage", "angry", "corrupt", "moral",
             "psychopath", "disturb", "cynical", "bleak", "serial killer"),
    "gritty": ("drug", "gangster", "mafia", "organized crime", "robbery", "neo-noir", "violence", "prison", "gritty", "undercover"),
    "cosy": ("christmas", "holiday", "heartwarming", "santa", "snowman", "family relationships", "cozy"),
    "playful": ("playful", "witty", "amused", "whimsic", "absurd", "satir", "romcom", "romantic comedy", "exuberant", "comedic",
                "farce", "irreverent", "quirky", "slapstick"),
    "hopeful": ("hopeful", "inspir", "uplift", "comfort", "joyful", "cheerful", "optimis", "feel good", "feel-good", "second chance",
                "redemption", "reconciliation", "perseverance"),
    "grand": ("awestruck", "epic", "space travel", "space opera", "chosen one", "prophecy", "spectac", "destiny", "heroic"),
    "thoughtful": ("talking", "walking", "conversation", "philosoph", "character study", "one night", "introspect", "contemplat",
                   "thoughtful"),
    "coming-of-age": ("coming of age", "growing up", "becoming an adult", "teenage", "high school", "youth", "adolescen"),
}
MOOD_WORDS = {mood: re.compile(r"\b(" + "|".join(map(re.escape, parts)) + ")", re.I) for mood, parts in MOODS.items()}
WELL_KNOWN = 3000  # TMDB votes. The four picks have at least this many when possible
NICHE = 1500  # below this a film counts as niche
NICHE_SHOWN = 3
REACH_WEIGHT = 1.5  # points for being widely seen
ACTOR_WEIGHT = 1.8
VIBE_WEIGHT = 2.2
FOUR = ("everything", "director", "actor", "vibe")
KEEP = 0.35  # how strong a shuffled film's own reason must be, next to the first four's
REPEAT = 1.2  # points off in a shuffled four for each time its director, actor or mood was already offered


def moods(keywords):
    found = Counter()
    for word in keywords:
        for mood, pattern in MOOD_WORDS.items():
            if pattern.search(word):
                found[mood] += 1
    return {m: math.sqrt(n) for m, n in found.items()}


def alike(a, b):
    """How close two sets of moods are, from 0 to 1. A film tagged with every mood is close to none of them."""
    size = math.sqrt(sum(v * v for v in a.values()) * sum(v * v for v in b.values()))
    return sum(v * b.get(m, 0) for m, v in a.items()) / size if size else 0.0


def votes(film, about, this_year):
    """How many people have seen it, roughly. Without TMDB, the number of Wikipedia editions stands in."""
    if about:
        return about["votes"] * (2 if film["year"] >= this_year - 1 else 1)  # new films are still gathering votes
    return film["fame"] ** 2 * 1.8


def reach(count):
    """0 for obscure, 1 for a film nearly everyone knows."""
    return max(0.0, min(1.0, (math.log10(count + 1) - 2.5) / 1.7))


class Taste:
    """What the member's best-liked films share in lead actors and mood."""

    def __init__(self, loved, about):
        """loved is [(weight, title, tmdb id), ...] and about is TMDB's details by id."""
        self.films = [(w, title, about[i]) for w, title, i in loved if about.get(i)]
        self.actors, self.mood, self.mood_films = defaultdict(list), Counter(), []
        # A mood most films share, usually melancholy, says less than a rare one
        self.common = Counter(m for a in about.values() for m in moods(a["keywords"]))
        self.total = len(about)
        for w, title, a in self.films:
            for place, (person, _) in enumerate(a["cast"][:5]):
                self.actors[person].append((w * (1 - 0.12 * place), title))
            found = moods(a["keywords"])
            self.mood_films.append((w, title, found))
            for m, amount in found.items():
                self.mood[m] += w * amount * self._rare(m)

    def _rare(self, mood):
        return math.log(1 + self.total / (self.common[mood] + 1))

    def actor(self, about):
        """(strength 0 to 1, name, [titles they were in]) for the lead who matters most to the member."""
        best = (0.0, "", [])
        for place, (person, name) in enumerate(about["cast"][:4]):
            roles = sorted(self.actors.get(person, ()), reverse=True)
            if roles:
                total = sum(w for w, _ in roles) / math.sqrt(len(roles) + 1) * (1 - 0.15 * place)
                best = max(best, (math.tanh(total / 1.6), name, [t for _, t in roles[:2]]))
        return best

    def vibe(self, about):
        """(strength 0 to 1, [mood, ...], [titles with the same feel])."""
        found = moods(about["keywords"])
        size = math.sqrt(sum(v * v for v in self.mood.values()))
        if not found or not size:
            return 0.0, [], []
        mine = {m: v * self._rare(m) for m, v in found.items()}
        dot = sum(v * self.mood[m] for m, v in mine.items())
        strength = dot / (size * math.sqrt(sum(v * v for v in mine.values()) + 3))  # one lone mood word isn't proof
        words = sorted((m for m in found if self.mood[m] > 0), key=lambda m: -mine[m] * self.mood[m])[:2]
        if not any(all(m in f for m in words) for *_, f in self.mood_films):
            words = words[:1]  # only claim what a film they like really shares
        near = sorted(((math.sqrt(w) * alike(found, f), t) for w, t, f in self.mood_films
                       if words and all(m in f for m in words)), reverse=True)
        return strength, words, [t for _, t in near[:2]]


def lead(item):
    """The kind of evidence that counts most for a film."""
    return max(item["lanes"], key=lambda k: item["lanes"][k])


def well_known(item):
    return item["votes"] >= WELL_KNOWN and not item.get("sequel")


def shuffle_four(items, passed):
    """A four without the films already offered. Returns (four, whether it had to start over).

    It starts over once a reason has only obscure films left, or ones that fit it far less than the first did.
    """
    best = choose_four(items)
    if not passed:
        return best, False
    four = choose_four(items, passed)
    strength = lambda kind, i: i["score"] if kind == "everything" else i["lanes"][kind]
    for (kind, first), (other, item) in zip(best, four):
        if (kind != other or (well_known(first) and not well_known(item)) or (first["vibe"][1] and not item["vibe"][1] and kind == "vibe")
                or strength(kind, item) < KEEP * strength(kind, first)):
            return best, True
    if len(four) < len(best):
        return best, True
    return four, False


def choose_four(items, passed=()):
    """One film for everything together, then one each for a director, an actor and a mood.

    Films whose slug is in `passed` are left out, and what they stood for counts against the others.
    """
    chosen = []
    before = [i for i in items if i["film"]["slug"] in passed]
    items = [i for i in items if i["film"]["slug"] not in passed]
    directors = Counter(d for i in before for d in i["film"]["directors"])
    leads = Counter(i["actor"][1] for i in before if i["actor"][1])
    feels = Counter(m for i in before for m in i["vibe"][1])
    repeats = {
        "everything": lambda i: sum(directors[d] for d in i["film"]["directors"]),
        "director": lambda i: sum(directors[d] for d in i["film"]["directors"]),
        "actor": lambda i: leads[i["actor"][1]],
        "vibe": lambda i: sum(feels[m] for m in i["vibe"][1]) / 2,
    }

    def value(item, kind):
        lanes = item["lanes"]
        if kind == "everything":  # reward several kinds of evidence over one strong one
            return item["score"] - 0.6 * max(lanes.values()) + 0.5 * sum(v > 0.35 for v in lanes.values())
        others = sum(v for k, v in lanes.items() if k in ("director", "actor", "vibe") and k != kind)
        return 2.5 * lanes[kind] + 0.5 * item["score"] - 0.5 * others

    for kind in FOUR:
        taken = {d for _, i in chosen for d in i["film"]["directors"]}
        actors = {i["actor"][1] for k, i in chosen if k == "actor" or i["lanes"]["actor"] > 0.6}
        fits = [i for i in items if not taken & set(i["film"]["directors"]) and i not in [c for _, c in chosen]
                and (kind == "everything" or i["lanes"][kind] > 0.3)
                and (kind != "actor" or i["actor"][1] not in actors)]
        pool = [i for i in fits if well_known(i)] or fits
        if pool:
            chosen.append((kind, max(pool, key=lambda i: (value(i, kind) - REPEAT * repeats[kind](i), i["film"]["qid"]))))
    return chosen


def choose_rest(items, chosen, limit):
    """Fill the wall one at a time, marking down whatever repeats what is already there."""
    picks, left = [], [i for i in items if i not in [c for _, c in chosen]]
    shown = [i for _, i in chosen]
    for most, niche in ((1, NICHE_SHOWN), (2, NICHE_SHOWN), (2, limit)):  # relax the limits only if films run out
        while left and len(picks) < limit:
            directors = Counter(d for i in shown for d in i["film"]["directors"])
            lanes, genres = Counter(map(lead, shown)), Counter(g for i in shown for g in i["film"]["genres"])
            actors = Counter(i["actor"][1] for i in shown if i["actor"][1])
            full = sum(i["votes"] < NICHE for i in shown) >= niche

            def value(i):
                same = [genres[g] for g in i["film"]["genres"] if g != "Drama"]
                return (i["score"] - 0.3 * lanes[lead(i)] - 0.6 * actors[i["actor"][1]]
                        - 0.12 * (sum(same) / len(same) if same else genres["Drama"] / 2), i["film"]["qid"])

            fits = [i for i in left if all(directors[d] < most for d in i["film"]["directors"])
                    and (not i["actor"][1] or actors[i["actor"][1]] <= most) and not (full and i["votes"] < NICHE)]
            if not fits:
                break
            best = max(fits, key=value)
            left.remove(best)
            shown.append(best)
            picks.append(best)
    return picks
