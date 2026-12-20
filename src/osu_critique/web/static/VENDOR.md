# Vendored static assets

Everything here ships inside the wheel and is served locally: no CDN at runtime
(except map covers, which are fetched lazily and cached).

| file | version | licence | source |
|---|---|---|---|
| `htmx.min.js` | 2.0.4 | BSD 2-Clause | https://unpkg.com/htmx.org@2.0.4/dist/htmx.min.js |
| `fonts/outfit.woff2` | Outfit v15 (latin subset, variable 300–800) | SIL OFL 1.1 (`fonts/OFL-outfit.txt`) | https://fonts.googleapis.com/css2?family=Outfit:wght@300..800 |
| `fonts/michroma.woff2` | Michroma v21 (latin subset) | SIL OFL 1.1 (`fonts/OFL-michroma.txt`) | https://fonts.googleapis.com/css2?family=Michroma |
| `fonts/jetbrains-mono.woff2` | JetBrains Mono v24 (latin subset, variable 400–800) | SIL OFL 1.1 (`fonts/OFL-jetbrains-mono.txt`) | https://fonts.googleapis.com/css2?family=JetBrains+Mono |

Why Outfit and not Torus (the font osu! uses): `ppy/osu-resources` ships
`osu.Game.Resources/Fonts/Torus/LICENCE`, whose whole text is *"This font
requires a commercial licence for distribution."* The lazer **layout** is not
licensed; the typeface is. Outfit is the closest open geometric face: round,
narrow `o`, a compact x-height, the way Torus sets in lazer's overlays.

Michroma stands in for Venera, lazer's wide display face, and only on the big
result numbers (accuracy, the rank-ring figures). Its `%` glyph is poor, so a
`%` next to a Michroma number is set in Outfit.

Why a third face: every number in a table (accuracy, UR, star rating,
per-object ms) has to line up in its column. Outfit is proportional, so
`172.1` and `1119` in two stacked rows drift. JetBrains Mono carries the
digits in tables and the bar keys; Outfit carries the prose and the chrome.

Each font's licence file sits next to it, as the OFL requires; the copyright
lines differ per family.
