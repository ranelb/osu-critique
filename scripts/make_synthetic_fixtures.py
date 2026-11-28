#!/usr/bin/env python3
"""Generate synthetic .osu/.osr fixture pairs for edge-case tests, and
anonymize real replay fixtures.

Ground truth is known (we write the play), so tests can assert exact counts.

Usage:
    python scripts/make_synthetic_fixtures.py            # (re)generate synth_* fixtures
    python scripts/make_synthetic_fixtures.py --anonymize   # rename player in real .osr fixtures

The .osr binary layout mirrors slider's parser (see src/osu_critique/io/replay.py):
header fields, osu!-strings (0x0b + uleb length + bytes), and LZMA-compressed
CSV actions "delta_ms|x|y|mask" (delta relative to previous action; K1=5, K2=10).
"""
from __future__ import annotations

import hashlib
import lzma
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"

# mod bits (osu! standard)
NF, EZ, TD, HD, HR, SD, DT, RX, HT, NC, FL, AT, SO, AP, PF = (
    1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384)


# ------------------------------------------------------------- binary ------

def uleb(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def ostring(s: str) -> bytes:
    if not s:
        return b"\x00"
    b = s.encode("utf-8")
    return b"\x0b" + uleb(len(b)) + b


def i16(n): return struct.pack("<h", n)
def i32(n): return struct.pack("<i", n)
def i64(n): return struct.pack("<q", n)


def make_osr(player, beatmap_md5, counts, score, combo, perfect, mods, actions):
    """actions: list of (delta_ms, x, y, mask); delta relative to previous action."""
    body = ",".join(f"{dt}|{x:.3f}|{y:.3f}|{mask}" for dt, x, y, mask in actions)
    compressed = lzma.compress(body.encode("utf-8"))
    buf = bytearray()
    buf += b"\x00"                                       # mode: osu!
    buf += i32(20260804)                                 # game version
    buf += ostring(beatmap_md5)
    buf += ostring(player)
    buf += ostring("0" * 32)                             # replay md5 (unused)
    buf += i16(counts[0]) + i16(counts[1]) + i16(counts[2]) + i16(0) + i16(0) + i16(counts[3])
    buf += i32(score)
    buf += i16(combo)
    buf += b"\x01" if perfect else b"\x00"
    buf += i32(mods)
    buf += ostring("0|100")                              # life bar graph (non-empty)
    buf += i64(0)                                        # timestamp
    buf += i32(len(compressed))
    buf += compressed
    buf += i32(0) + i32(0)                               # seed, online score id
    return bytes(buf)


def anonymize_osr(data: bytes, new_name: str) -> bytes:
    """Replace the player-name string in an .osr (keeps all other data)."""
    i = 1 + 4  # mode + version

    def parse_string(i):
        """Returns (content, start_index_incl_prefix, end_index_excl_content)."""
        start = i
        m = data[i]
        i += 1
        if m == 0:
            return None, start, i
        length = 0
        shift = 0
        while True:
            b = data[i]
            i += 1
            length |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        return data[i:i + length].decode("utf-8"), start, i + length

    _, _, i = parse_string(i)        # beatmap md5 -> i = end of its content
    _, name_start, name_end = parse_string(i)  # player name span (incl. prefix)
    return data[:name_start] + ostring(new_name) + data[name_end:]


# -------------------------------------------------------------- maps -------

def make_osu(title, circles, first_t=1000, interval=500):
    lines = [
        "osu file format v14", "",
        "[General]", "AudioFilename: dummy.mp3", "AudioLeadIn: 0", "PreviewTime: -1",
        "Countdown: 0", "SampleSet: Soft", "StackLeniency: 0.7", "Mode: 0", "",
        "[Metadata]", f"Title:{title}", f"TitleUnicode:{title}", "Artist:synthetic",
        "ArtistUnicode:synthetic", "Creator:osu-critique", "Version:test", "",
        "[Difficulty]", "HPDrainRate:5", "CircleSize:4", "OverallDifficulty:8",
        "ApproachRate:9", "SliderMultiplier:1.4", "SliderTickRate:1", "",
        "[TimingPoints]", "0,500,4,2,1,25,1,0", "",
        "[HitObjects]",
    ]
    t = first_t
    for (x, y) in circles:
        lines.append(f"{x},{y},{t},1,0")
        t += interval
    text = "\n".join(lines) + "\n"
    return text, hashlib.md5(text.encode("utf-8")).hexdigest()


def rx_actions(waypoints):
    """Cursor-only frames for a Relax (RX) replay: no key masks ever set.

    ``waypoints`` is a list of ``(t_ms, x, y)``; the cursor is at that position at
    that time and moves linearly between them, which is exactly what the aim
    block interpolates. This is the aim-mode reference fixture.
    """
    actions = []
    prev_t = 0.0
    for t, x, y in waypoints:
        actions.append((int(round(t - prev_t)), x, y, 0))
        prev_t = t
    return actions


def play_actions(times, errors, scale=1.0, positions=None, trailing=None):
    """Press/release frames. scale maps map-time -> real-time (mods).
    trailing: optional (t_ms, x, y) frame appended out of order (out-of-order frame artifact)."""
    actions = []
    prev_t = 0.0

    def emit(t, x, y, mask):
        nonlocal prev_t
        actions.append((int(round(t - prev_t)), x, y, mask))
        prev_t = t

    for i, (mt, err, (x, y)) in enumerate(zip(times, errors, positions)):
        pt = mt * scale + err
        mask = 5 if i % 2 == 0 else 10  # alternate K1/K2
        emit(pt, x, y, mask)
        emit(pt + 1, x, y, 0)           # release
    if trailing:
        emit(*trailing)
    return actions


# -------------------------------------------------------------- main -------

def gen_circles(n, first_t=1000, interval=500):
    xs = [100.0 if i % 2 == 0 else 400.0 for i in range(n)]
    ys = [192.0] * n
    return list(zip(xs, ys)), [first_t + i * interval for i in range(n)]


# known result: 17x300 / 2x100 / 1x50 / 0 miss — errors must fall inside the
# *scaled* OD-8 windows: clean w300=32/w100=76/w50=120, HT x4/3, DT x2/3
def clean_errors(n, err100=40.0, err50=90.0):
    errs = [0.0] * n
    errs[7] = err100
    errs[13] = err100
    errs[19] = err50
    return errs


def generate():
    FIX.mkdir(parents=True, exist_ok=True)

    circles, times = gen_circles(20)
    for name, mods, scale, errs in (
        ("synth_clean", 0, 1.0, clean_errors(20)),
        ("synth_htm", HT, 4.0 / 3.0, clean_errors(20, 60.0, 120.0)),
        ("synth_dt", DT, 2.0 / 3.0, clean_errors(20, 35.0, 70.0)),
    ):
        text, md5 = make_osu(name, circles)
        (FIX / f"{name}.osu").write_text(text)
        acts = play_actions(times, errs, scale=scale, positions=circles)
        (FIX / f"{name}.osr").write_bytes(make_osr("TestPlayer", md5, (17, 2, 1, 0), 123456, 20, False, mods, acts))

    # map-version mismatch / failed play: 40-circle map, play covers first 20
    circles2, times2 = gen_circles(40)
    text, md5 = make_osu("synth_mismatch", circles2)
    (FIX / "synth_mismatch.osu").write_text(text)
    acts = play_actions(times[:20], clean_errors(20), positions=circles[:20])
    (FIX / "synth_mismatch.osr").write_bytes(make_osr("TestPlayer", md5, (17, 2, 1, 0), 123456, 20, False, 0, acts))

    # drift-only: the play is clean (17/2/1/0 against the map) but the recorded
    # counts say 12/2/1/5, as when the game scored presses the frame stream
    # cannot reproduce. Not a failed play, no version mismatch: the judge gate
    # must refuse it on the count delta alone (trustworthy: false).
    text, md5 = make_osu("synth_drift", circles)
    (FIX / "synth_drift.osu").write_text(text)
    acts = play_actions(times, clean_errors(20), positions=circles)
    (FIX / "synth_drift.osr").write_bytes(make_osr("TestPlayer", md5, (12, 2, 1, 5), 123456, 20, False, 0, acts))

    # out-of-order trailing frame (out-of-order frame artifact): must not break detection
    text, md5 = make_osu("synth_oooframes", circles)
    (FIX / "synth_oooframes.osu").write_text(text)
    acts = play_actions(times, clean_errors(20), positions=circles, trailing=(5100.0, 250.0, 192.0, 0))
    (FIX / "synth_oooframes.osr").write_bytes(make_osr("TestPlayer", md5, (17, 2, 1, 0), 123456, 20, False, 0, acts))

    # Relax (RX) aim-mode reference: 60 objects at 500 ms alternating x=100/400
    # (gap 300 px = 8.22 r at CS4), the cursor reaching each object exactly
    # LATE_MS = 100 ms after the note. At every note instant it has covered 4/5 of
    # the leg, so it is 60 px (1.64 r) short -- and closest approach is a clean 0
    # at +100 ms. Everything the aim block reports is therefore known exactly.
    n, LATE = 60, 100.0
    circles_rx, times_rx = gen_circles(n)
    text, md5 = make_osu("synth_rx", circles_rx)
    (FIX / "synth_rx.osu").write_text(text)
    start = (400.0, 192.0)                      # the mirrored point 300 px from object 0
    waypoints = [(times_rx[0] - (500.0 - LATE), *start)]
    waypoints += [(t + LATE, x, y) for t, (x, y) in zip(times_rx, circles_rx)]
    acts = rx_actions(waypoints)
    (FIX / "synth_rx.osr").write_bytes(make_osr("TestPlayer", md5, (0, 0, 0, n), 0, 0, False, RX, acts))

    print(f"wrote synthetic fixtures to {FIX}")


def anonymize_fixtures():
    for name in ("aaaaa", "domino", "deafheaven"):
        p = FIX / f"{name}.osr"
        data = p.read_bytes()
        new = anonymize_osr(data, "TestPlayer")
        p.write_bytes(new)
        print(f"anonymized {name}.osr ({len(data)} -> {len(new)} bytes)")


def make_library_map(title, objects, *, mode=0, bpm=180.0, cs=4.0, ar=9.0,
                     od=8.0, hp=5.0, version="test"):
    """A minimal, valid ``.osu`` for the library-scan fixtures (no replay).

    ``objects`` is a list of ``(kind, t_ms, x, y, extra)``; ``extra`` is the
    slider tail point for ``"slider"`` and ignored otherwise. Deliberately
    separate from :func:`make_osu`: the replay fixtures' md5s are baked into
    committed ``.osr`` files, so that text must not move.
    """
    beat_ms = 60000.0 / bpm
    lines = [
        "osu file format v14", "",
        "[General]", "AudioFilename: dummy.mp3", "AudioLeadIn: 0",
        "PreviewTime: -1", "Countdown: 0", "SampleSet: Soft",
        "StackLeniency: 0.7", f"Mode: {mode}", "",
        "[Metadata]", f"Title:{title}", f"TitleUnicode:{title}",
        "Artist:synthetic", "ArtistUnicode:synthetic",
        "Creator:osu-critique", f"Version:{version}", "",
        "[Difficulty]", f"HPDrainRate:{hp}", f"CircleSize:{cs}",
        f"OverallDifficulty:{od}", f"ApproachRate:{ar}",
        "SliderMultiplier:1.4", "SliderTickRate:1", "",
        "[TimingPoints]", f"0,{beat_ms:.6f},4,2,1,25,1,0", "",
        "[HitObjects]",
    ]
    for kind, t, x, y, extra in objects:
        if kind == "slider":
            x2, y2 = extra
            lines.append(f"{x},{y},{int(t)},2,0,L|{x2}:{y2},1,100")
        else:
            lines.append(f"{x},{y},{int(t)},1,0")
    text = "\n".join(lines) + "\n"
    return text, hashlib.md5(text.encode("utf-8")).hexdigest()


def _cycle(n, step, cx, cy, radius, start=0.0):
    """``n`` points on a ring, visited ``step`` positions at a time.

    A polygon walked ``step`` positions per object gives a constant chord and a
    constant turn, which is what makes a fixture's spacing/angle bucket known:
    chord ``2R sin(step*pi/n)``, turn ``180 - 360*step/n`` degrees.
    """
    import math
    pts = []
    for i in range(n):
        a = start + i * 2 * math.pi / n
        pts.append((round(cx + radius * math.cos(a), 1),
                    round(cy + radius * math.sin(a), 1)))
    return [pts[(i * step) % n] for i in range(10 ** 6)]


def generate_library():
    """Write ``tests/fixtures/library/``: maps whose features are known.

    No replays, so nothing needs anonymising: these describe the map side only.
    """
    out = FIX / "library"
    out.mkdir(parents=True, exist_ok=True)
    beat = 60000.0 / 180.0                       # 333.3 ms; 1/4 = 83.3 ms

    # jumps: 160 notes, 1/2 apart, chord 4.65 r (jump bucket), 90 deg turns
    seq = _cycle(8, 2, 256.0, 192.0, 120.0)
    objs = [("circle", 1000 + i * beat / 2, x, y, None)
            for i, (x, y) in enumerate(seq[:160])]
    text, _ = make_library_map("lib_jumps", objs)
    (out / "lib_jumps.osu").write_text(text)

    # stream: 160 notes, 1/4 apart, chord 2.3 r (stream bucket), steady speed
    seq = _cycle(8, 2, 256.0, 192.0, 60.0)
    objs = [("circle", 1000 + i * beat / 4, x, y, None)
            for i, (x, y) in enumerate(seq[:160])]
    text, _ = make_library_map("lib_stream", objs)
    (out / "lib_stream.osu").write_text(text)

    # anti-flow: every step reverses (~180 deg turn), ~4.7 r jumps
    pts = [(100.0, 142.0), (240.0, 242.0)]
    objs = [("circle", 1000 + i * beat / 2, *pts[i % 2], None) for i in range(160)]
    text, _ = make_library_map("lib_antiflow", objs)
    (out / "lib_antiflow.osu").write_text(text)

    # slider-heavy: 120 objects, 90 of them sliders, 1/1 apart
    objs = []
    for i in range(120):
        t = 1000 + i * beat
        x, y = (120.0, 96.0) if i % 2 == 0 else (392.0, 288.0)
        if i % 4 != 3:
            objs.append(("slider", t, int(x), int(y),
                         (int(x + 60), int(y + 40))))
        else:
            objs.append(("circle", t, int(x), int(y), None))
    text, _ = make_library_map("lib_sliders", objs)
    (out / "lib_sliders.osu").write_text(text)

    # mania: must be stored, and excluded by the gate (mode != 0)
    objs = [("circle", 1000 + i * (beat / 4), 64 + 128 * (i % 4), 192, None)
            for i in range(48)]
    text, _ = make_library_map("lib_mania", objs, mode=3, cs=4.0)
    (out / "lib_mania.osu").write_text(text)

    # short: 12 notes over ~6.7 s, below the recommendation length gate
    objs = [("circle", 1000 + i * beat / 2, *pts[i % 2], None) for i in range(12)]
    text, _ = make_library_map("lib_short", objs)
    (out / "lib_short.osu").write_text(text)

    print(f"wrote {len(list(out.glob('*.osu')))} library fixtures to {out}")


if __name__ == "__main__":
    if "--anonymize" in sys.argv:
        anonymize_fixtures()
    elif "--library" in sys.argv:
        generate_library()
    else:
        generate()
