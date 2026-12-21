"""The glossary: the one place the site's vocabulary is written down.

The dashboard prints terms that mean something specific here — "band-corrected
miss rate", "excess", "improver", "comfort SR". A reader who does not know them
cannot check the page, and a tool that measures things owes the reader the
definitions. So every term is defined once, here, and everything else links to
these anchors:

- ``/learn`` renders the whole list (one page, no JavaScript, stable anchors),
- ``partials/gloss.html`` turns a label into a link with the one-liner as its
  ``title``, so hovering or long-pressing explains a number in place.

``docs/`` remains the authority for *formulas and internals*; each entry links
there rather than restating a derivation. This file is the authority for the
wording, which is why the page and the tooltips cannot disagree.
"""
from __future__ import annotations

#: fields: id (anchor), group, term, short (one line, used as a tooltip),
#: long (a paragraph), how (bullets: how the number is produced), doc.
GROUPS = (
    ("numbers", "the numbers"),
    ("profile", "the profile"),
    ("recommend", "the recommendations"),
    ("patterns", "pattern names"),
)

TERMS = (
    {
        "id": "accuracy",
        "group": "numbers",
        "term": "accuracy",
        "short": "weighted hit quality: 300 = 100%, 100 = 1/3, 50 = 1/6, miss = 0",
        "long": "The classic (osu!stable) weighted score over every object in the "
                "play. It punishes a miss far more than a mistimed hit, which is why "
                "it is quoted next to the miss rate and not instead of it. osu!lazer "
                "shows a different accuracy: it also weighs slider ticks and slider "
                "ends, so the number here typically reads one or two points below the "
                "game's results screen for a lazer play. Compare runs here with each "
                "other, not with the in-game figure.",
        "how": ["read from the replay's recorded counts, not from our judgement",
                "the stable formula for every play, lazer ones included, so all runs "
                "share one scale",
                "a failed play only counts the part that was played; its pattern tables "
                "and hit error chart also count the objects never reached as misses",
                "the rank letter is the game's own when the replay carries it "
                "(osu!lazer replays read since that block is stored); an outlined "
                "letter is estimated from the classic number and can be one grade "
                "lower than in the game"],
        "doc": "../metrics.md",
    },
    {
        "id": "ur",
        "group": "numbers",
        "term": "unstable rate",
        "short": "spread of hit errors, times ten: lower is steadier",
        "long": "The standard deviation of your hit errors (ms) multiplied by 10. "
                "It says nothing about whether you are early or late — a perfectly "
                "consistent +20 ms player has a UR near zero — so it is read "
                "alongside the signed hit error.",
        "how": ["std of the judged press errors, x10",
                "median per window, because a single bad map should not move it"],
        "doc": "../metrics.md",
    },
    {
        "id": "pp",
        "group": "numbers",
        "term": "pp",
        "short": "performance points, from the cached pp run (needs the [stars] extra)",
        "long": "Performance points as computed by rosu-pp for the replay's mods. "
                "It is only present for plays you have run `osu-critique pp` over, "
                "so a sum here is a sum of the cached plays, not of everything.",
        "how": ["joined from out/pp_by_replay.json",
                "Relax/Autopilot are unranked and get no pp"],
        "doc": "../metrics.md",
    },
    {
        "id": "band-corrected-miss-rate",
        "group": "profile",
        "term": "band-corrected miss rate",
        "short": "your miss rate minus your own median miss rate at the same star rating",
        "long": "The raw miss rate mostly says how hard the map is, not what it is "
                "made of: a 7-star map costs everyone misses. Every play is "
                "therefore compared with your own median miss rate in the same "
                "half-star band. What is left is the part that is about the "
                "material rather than the difficulty.",
        "how": ["bands are 0.5 stars wide and need 8 runs before they get a median",
                "plays in a band with no median are left out of the profile"],
        "doc": "../recommend.md",
    },
    {
        "id": "median-split",
        "group": "profile",
        "term": "median split",
        "short": "your plays, cut in two at the middle value of one material dimension",
        "long": "For each material dimension the plays are sorted by that number "
                "and cut at the median. The two halves are then compared: same "
                "player, same corpus, only the material differs. The split value "
                "is printed so the comparison can be checked, and the halves are "
                "yours, so the thresholds are not someone else's idea of hard.",
        "how": ["cut at the median of your plays, not at a fixed number",
                "at least 20 runs must end up on each side"],
        "doc": "../recommend.md",
    },
    {
        "id": "excess",
        "group": "profile",
        "term": "excess",
        "short": "the band-corrected miss rate of one half, in percentage points",
        "long": "Positive means you miss more than your own baseline at that star "
                "rating; zero means the material costs you nothing extra; negative "
                "means you do better than usual on it. A weakness needs the worse "
                "half at least 0.5 pp above the better half and 1.5x its excess.",
        "how": ["excess = miss rate - band median miss rate",
                "the gate also needs 20 runs per side"],
        "doc": "../recommend.md",
    },
    {
        "id": "aim-weight",
        "group": "profile",
        "term": "aim weight",
        "short": "how much of the map's difficulty is aim rather than speed",
        "long": "rosu-pp rates a map's aim and speed difficulty separately. This is aim / (aim + speed): high means a map that is about cursor movement, low means one that is about tapping rate.",
        "how": ["rosu-pp aim and speed attributes, the same engine that gives the star rating"],
        "doc": "../recommend.md",
    },
    {
        "id": "speed-notes",
        "group": "profile",
        "term": "speed-note share",
        "short": "share of the map's objects that rosu-pp counts as speed-relevant",
        "long": "rosu-pp's speed_note_count is the weighted number of notes that carry the speed difficulty. Divided by the object count it says how much of the map is sustained tapping.",
        "how": ["speed_note_count / objects"],
        "doc": "../recommend.md",
    },
    {
        "id": "slider-factor",
        "group": "profile",
        "term": "slider factor",
        "short": "how much sliders lower the map's aim difficulty",
        "long": "rosu-pp's slider factor is aim difficulty with sliders over aim difficulty without them. Near 1 means sliders add little; lower means they are easy to hold through or dominate the map.",
        "how": ["rosu-pp slider_factor"],
        "doc": "../recommend.md",
    },
    {
        "id": "curvy-paths",
        "group": "profile",
        "term": "curvy paths",
        "short": "share of objects on a curved path (arc, circle, curvy stream)",
        "long": "The geometry labels fit runs of objects to arcs and circles; this is the share of the map that sits on one. Unlabelled is a valid answer, so most maps are low.",
        "how": ["metrics/classes.py curve class, share of all objects"],
        "doc": "../recommend.md",
    },
    {
        "id": "polygon-walks",
        "group": "profile",
        "term": "polygon and star walks",
        "short": "share of objects on a one-lap polygon or star walk",
        "long": "Triangles, squares, pentagons, hexagons and stars walked once around: the cursor returns to where it started. Detected from turn angles and equal legs, not from a corner count.",
        "how": ["metrics/classes.py walk class, share of all objects"],
        "doc": "../recommend.md",
    },
    {
        "id": "wide-snaps",
        "group": "profile",
        "term": "wide snaps",
        "short": "share of legs that are wide and tempo-snapped",
        "long": "A leg of the wide-distance class at a snapped fast tempo: the classic hard jump. Counted per leg, so it is share of objects.",
        "how": ["metrics/legs.py wide / snap descriptor"],
        "doc": "../recommend.md",
    },
    {
        "id": "comfort-sr",
        "group": "recommend",
        "term": "comfort SR",
        "short": "the star rating you replay and clear comfortably",
        "long": "Your own level, measured rather than guessed: the median star "
                "rating of the maps you replayed five or more times (all "
                "history), minus a quarter star. Candidates sit from one star "
                "below it to half a star above it, so a pick is a map to "
                "replay and clear, never the ceiling you have already shown.",
        "how": ["median star of maps replayed 5+ times, minus 0.25",
                "candidates are gated to comfort -1.0 .. +0.5 star"],
        "doc": "../recommend.md",
    },
    {
        "id": "stretch",
        "group": "recommend",
        "term": "stretch",
        "short": "how far above your comfort SR to aim (0 = comfort, 1 = a step up)",
        "long": "The difficulty fit is a smooth curve that peaks slightly above "
                "your comfort rating: sitting exactly at your level trains nothing. "
                "The setting moves that peak between +0 and +0.6 stars and widens "
                "the tolerance as it goes. There is deliberately no weight slider — "
                "one difficulty knob is enough to explain and to test.",
        "how": ["peak = comfort + 0.6 x stretch, sigma = 0.35 + 0.5 x stretch",
                "the hard band stays +/- 1.0 star"],
        "doc": "../recommend.md",
    },
    {
        "id": "candidate-gates",
        "group": "recommend",
        "term": "candidate gates",
        "short": "std only, 1:00-4:30, >= 120 objects, ranked or loved, no packs, within a star of comfort",
        "long": "What a map must clear before it can be suggested at all: osu! "
                "standard charts only, a drain length between a minute and 4:30, "
                "at least 120 objects, a star rating (a map without one cannot be "
                "ranked), a ranked, approved or loved status, not a training pack, "
                "inside the comfort band, and not blacklisted. One "
                "difficulty per beatmapset per list, so a set cannot take every "
                "slot.",
        "how": ["short maps and mania are excluded, not down-weighted",
                "the page prints how many maps each gate removed"],
        "doc": "../recommend.md",
    },
    {
        "id": "new-bucket",
        "group": "recommend",
        "term": "new",
        "short": "a map you have never played",
        "long": "Never played by this player — not merely never analysed. A map "
                "you played only in Relax is not 'new': it is counted separately, "
                "because the claim would be false.",
        "how": ["checked against every run for the player, Relax included"],
        "doc": "../recommend.md",
    },
    {
        "id": "improver",
        "group": "recommend",
        "term": "improver",
        "short": "a map you played, did worse on than your level, and can beat",
        "long": "At least two attempts, and the latest one is below the median "
                "of your runs in the same star band (or the play failed). The card carries the proof: your best on this map, that "
                "band median, and the last attempt. The point is that you have "
                "already shown you can do better here.",
        "how": ["band median needs 5 runs, on 0.25-star bands",
                "a bigger share of the headroom missed scores higher; no cut-off"],
        "doc": "../recommend.md",
    },
    {
        "id": "blacklist",
        "group": "recommend",
        "term": "blacklist",
        "short": "maps or whole beatmapsets the recommender must never suggest",
        "long": "Written to out/blacklist.json by \"never this map\" (or \"or its "
                "set\") on a recommendation card, the map page's buttons, or the x "
                "on a /maps card. A difficulty or a whole set. The dashboard offers "
                "an undo right after; settings lists every entry with its own "
                "unblock — a list you cannot undo is a trap.",
        "how": ["set entries match on the candidate's set id, including future imports"],
        "doc": "../recommend.md",
    },
    {
        "id": "queue",
        "group": "recommend",
        "term": "play-next queue",
        "short": "maps you picked to play, kept past the next rebuild",
        "long": "\"+ queue\" on a recommendation or a map page appends the map to "
                "out/queue.json. The top unplayed entry gets the play button. Once you "
                "have played an entry it shows your best completed no-mod accuracy "
                "since you queued it, against your best before: retry restarts that "
                "clock, done takes it off.",
        "how": ["at most 50 entries; a longer list is a backlog, not a plan",
                "\"played\" = any play of the map after it was queued, fails included",
                "the before/after accuracy ignores Relax, fails and mods"],
        "doc": "../web.md",
    },
    {
        "id": "weekly-goal",
        "group": "profile",
        "term": "weekly goal",
        "short": "attempts this week, and how many of them were on your top weak spot",
        "long": "Weeks run Monday to Sunday in local time. An attempt is any play "
                "without Relax, fails included: the goal is about sitting down to "
                "play. The weak-spot count is attempts on maps on the worse side of "
                "your top weak spot's split, the same split the trend uses, so the "
                "two can be read together: practice there, then watch the gap. Past "
                "weeks are judged against today's goal.",
        "how": ["set both numbers in settings; 0 switches a half off",
                "a map the library scan has no features for counts as neither side"],
        "doc": "../web.md",
    },
    {
        "id": "library-scan",
        "group": "recommend",
        "term": "library scan",
        "short": "the one-off pass that measures every installed map",
        "long": "Recommendations need to know what maps you own but have not "
                "played, so `osu-critique library scan` parses every .osu on disk "
                "once and stores its features in the derived index. It is not run "
                "on server boot: a cold scan takes a couple of minutes, and a stale "
                "candidate list is better than a frozen page. The dashboard reports "
                "how old the scan is.",
        "how": ["~150 s cold on 5.6k maps, under a second when nothing changed",
                "deleting the index loses it — rescan, the page says so"],
        "doc": "../library.md",
    },
    {
        "id": "weakness-trend",
        "group": "profile",
        "term": "weak-spot trend",
        "short": "per week: how many more misses you take on the worse half than the other half",
        "long": "For each weak spot, every run of each week is put on its side of the "
                "split (the same median the weakness was found at) and its "
                "band-corrected miss rate is averaged per side. The trend is the gap "
                "between the halves, week by week; a gap shrinking towards zero is the "
                "weakness closing. Runs on the same map are not independent (a map "
                "explains about 40 % of the variance), so the interval is built from "
                "per-map averages, not per-run ones: it is wide on purpose.",
        "how": ["gap = mean residual on the worse half − mean residual on the other",
                "95 % interval from per-map means (each map counts once per week and side)",
                "a week needs ≥3 maps on each side to get a number",
                "the verdict compares the last 4 weeks with everything before them"],
        "doc": "../recommend.md",
    },
    {
        "id": "spacing-buckets",
        "group": "patterns",
        "term": "spacing buckets",
        "short": "distance to the previous object in circle radii (r): close ≤2, spaced 2–4, jump 4–7, big jump >7",
        "long": "The run report's pattern table groups objects by how far they sit "
                "from the previous one, measured in circle radii so it reads the same "
                "at every CS. It is a spacing cut only: \"spaced (2–4 r)\" was once "
                "called \"stream\", which it is not; rhythm is not part of it.",
        "how": ["close ≤2 r · spaced 2–4 r · jump 4–7 r · big jump >7 r",
                "the first object has no previous one"],
        "doc": "../metrics.md",
    },
    {
        "id": "pattern-family",
        "group": "patterns",
        "term": "pattern family",
        "short": "kind of object × gap to the previous one (osu! divisor) × spacing (close ≤2, spaced 2–4, far >4 r)",
        "long": "A family names what one object asks of you: a circle or slider, "
                "arriving a given divisor after the previous object (1/2, 1/4, or an "
                "explicit beat count when off-grid), at a given distance. \"circles "
                "at 1/2, far (>4 r)\" is the 1/2 jump. The run page's primary target "
                "and the map page's attempt comparison are written in families.",
        "how": ["divisor from the gap to the previous object's start",
                "spacing: close ≤2 r · spaced 2–4 r · far >4 r (note: not the bucket cut)",
                "a family is only reported with ≥10 objects"],
        "doc": "../metrics.md",
    },
    {
        "id": "map-classes",
        "group": "patterns",
        "term": "map classes",
        "short": "the geometry vocabulary the profile measures in: shapes, walks, curves and legs",
        "long": "The classes are what the recommender's curvy-path, polygon-walk and "
                "wide-snap shares are counted from. A leg is the move from one object "
                "to the next, classed by distance (overlapping <1 r, close 1–3 r, "
                "medium 3–6 r, wide >6 r) and by how sharply it turns (flowing ≤45°, "
                "angled 45–120°, snap >120°). Shapes and walks are repeated figures "
                "(triangles, squares, stars); unlabelled is a valid, large answer.",
        "how": ["one detector for plays and the library (metrics/classes.py)",
                "the profile's shares are per-map: share of objects in the class"],
        "doc": "../geometry.md",
    },
)

BY_ID = {t["id"]: t for t in TERMS}

#: section order on /learn
SECTIONS = tuple(
    (key, label, [t for t in TERMS if t["group"] == key]) for key, label in GROUPS
)


def get(term_id: str) -> dict | None:
    return BY_ID.get(term_id)


def missing(ids) -> list[str]:
    """Ids with no entry — the guard the dashboard test uses."""
    return [i for i in ids if i not in BY_ID]
