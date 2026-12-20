#!/usr/bin/env python3
"""midisnap - browse, audition, analyse and tag a folder of MIDI files.

    python3 midisnap.py [LIBRARY_FOLDER] [--port 8765] [--no-open]

LIBRARY_FOLDER defaults to the current directory.

Standard library only. Serves a local page on 127.0.0.1 and stores your tags
in LIBRARY_FOLDER/midisnap-tags.json. MIDI files are only ever read.
"""
import argparse
import bisect
import csv
import io
import json
import math
import os
import base64
import collections
import re
import secrets
import struct
import sys
import threading
import unicodedata
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
TAGS_FILE = "midisnap-tags.json"
MAX_FILE_BYTES = 8_000_000

# ----------------------------------------------------------------------------
# MIDI parsing
# ----------------------------------------------------------------------------


def _varlen(data, p):
    v = 0
    while True:
        b = data[p]
        p += 1
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            return v, p


def parse_midi(data):
    """Return dict(div, notes, tempos, timesigs, names, end).

    notes are [start_tick, end_tick, pitch, velocity, channel, track].
    """
    if data[:4] != b"MThd":
        raise ValueError("not a MIDI file")
    hlen, _fmt, ntrk, div = struct.unpack(">IHHH", data[4:14])
    if div & 0x8000 or div == 0:
        raise ValueError("SMPTE-timed MIDI is not supported")
    pos = 8 + hlen
    notes, tempos, timesigs, names = [], [], [], []
    end_tick = 0
    for ti in range(ntrk):
        clen = None
        while pos + 8 <= len(data):
            cid = data[pos:pos + 4]
            clen = struct.unpack(">I", data[pos + 4:pos + 8])[0]
            pos += 8
            if cid == b"MTrk":
                break
            pos += clen
            clen = None
        if clen is None:
            break
        end = min(pos + clen, len(data))
        p, tick, status, on = pos, 0, 0, {}
        try:
            while p < end:
                delta, p = _varlen(data, p)
                tick += delta
                b = data[p]
                if b == 0xFF:
                    typ = data[p + 1]
                    ln, p = _varlen(data, p + 2)
                    payload = data[p:p + ln]
                    p += ln
                    if typ == 0x51 and ln == 3:
                        tempos.append((tick, int.from_bytes(payload, "big")))
                    elif typ == 0x58 and ln >= 2:
                        timesigs.append((tick, payload[0] or 4, 1 << min(payload[1], 6)))
                    elif typ == 0x03:
                        names.append(payload.decode("utf-8", "replace").strip())
                    elif typ == 0x2F:
                        break
                elif b in (0xF0, 0xF7):
                    ln, p = _varlen(data, p + 1)
                    p += ln
                else:
                    if b & 0x80:
                        status = b
                        p += 1
                    hi, ch = status & 0xF0, status & 0x0F
                    if hi in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
                        d1, d2 = data[p], data[p + 1]
                        p += 2
                        if hi == 0x90 and d2 > 0:
                            on.setdefault((ch, d1), []).append((tick, d2))
                        elif hi in (0x80, 0x90):
                            st = on.get((ch, d1))
                            if st:
                                t0, v = st.pop(0)
                                if tick > t0:
                                    notes.append([t0, tick, d1, v, ch, ti])
                    elif hi in (0xC0, 0xD0):
                        p += 1
                    else:
                        raise ValueError("corrupt track data")
        except IndexError:
            pass  # truncated track: keep what was read
        for (ch, n), st in on.items():
            for t0, v in st:
                if tick > t0:
                    notes.append([t0, tick, n, v, ch, ti])
        end_tick = max(end_tick, tick)
        pos = end
    notes.sort(key=lambda n: (n[0], n[2]))
    if notes:
        end_tick = max(end_tick, max(n[1] for n in notes))
    tempos.sort()
    timesigs.sort()
    return dict(div=div, notes=notes, tempos=tempos, timesigs=timesigs,
                names=[n for n in names if n], end=end_tick)


class TempoMap:
    def __init__(self, div, tempos):
        pts = [(0, 500000)]
        for tick, us in tempos:
            if us <= 0:
                continue
            if tick == pts[-1][0]:
                pts[-1] = (tick, us)
            elif us != pts[-1][1]:
                pts.append((tick, us))
        self.div = div
        self.ticks = [p[0] for p in pts]
        self.us = [p[1] for p in pts]
        self.secs = [0.0]
        for i in range(1, len(pts)):
            self.secs.append(self.secs[-1] + (pts[i][0] - pts[i - 1][0]) * pts[i - 1][1] / 1e6 / div)

    def sec(self, tick):
        i = bisect.bisect_right(self.ticks, tick) - 1
        return self.secs[i] + (tick - self.ticks[i]) * self.us[i] / 1e6 / self.div


def bar_ticks(div, timesigs, end):
    """Bar start ticks from 0 up to and including the bar line at/after end."""
    sigs = [(0, 4, 4)]
    for tick, num, den in timesigs:
        if tick == sigs[-1][0]:
            sigs[-1] = (tick, num, den)
        else:
            sigs.append((tick, num, den))
    bars, t, i = [], 0, 0
    while len(bars) < 4000:
        bars.append(t)
        if t >= end:
            break
        while i + 1 < len(sigs) and sigs[i + 1][0] <= t:
            i += 1
        t += max(1, div * 4 * sigs[i][1] // sigs[i][2])
    return bars, sigs


# ----------------------------------------------------------------------------
# Harmony
# ----------------------------------------------------------------------------

# id, intervals, chord suffix, roman suffix, minor-ish, family
QUALITIES = [
    ("maj", (0, 4, 7), "", "", False, "triad"),
    ("min", (0, 3, 7), "m", "", True, "triad"),
    ("7", (0, 4, 7, 10), "7", "7", False, "7th"),
    ("maj7", (0, 4, 7, 11), "maj7", "maj7", False, "7th"),
    ("m7", (0, 3, 7, 10), "m7", "7", True, "7th"),
    ("m7b5", (0, 3, 6, 10), "m7b5", "ø7", True, "7th"),
    ("dim7", (0, 3, 6, 9), "dim7", "°7", True, "dim"),
    ("dim", (0, 3, 6), "dim", "°", True, "dim"),
    ("aug", (0, 4, 8), "aug", "+", False, "aug"),
    ("sus4", (0, 5, 7), "sus4", "sus4", False, "sus"),
    ("sus2", (0, 2, 7), "sus2", "sus2", False, "sus"),
    ("7sus4", (0, 5, 7, 10), "7sus4", "7sus4", False, "sus"),
    ("9sus4", (0, 2, 5, 7, 10), "9sus4", "9sus4", False, "sus"),
    ("mMaj7", (0, 3, 7, 11), "m(maj7)", "(maj7)", True, "7th"),
    ("6", (0, 4, 7, 9), "6", "6", False, "6th"),
    ("m6", (0, 3, 7, 9), "m6", "6", True, "6th"),
    ("add9", (0, 2, 4, 7), "add9", "add9", False, "add9"),
    ("madd9", (0, 2, 3, 7), "m(add9)", "add9", True, "add9"),
    ("9", (0, 2, 4, 7, 10), "9", "9", False, "extended"),
    ("maj9", (0, 2, 4, 7, 11), "maj9", "maj9", False, "extended"),
    ("m9", (0, 2, 3, 7, 10), "m9", "9", True, "extended"),
    ("6/9", (0, 2, 4, 7, 9), "6/9", "6/9", False, "extended"),
    ("11", (0, 2, 4, 5, 7, 10), "11", "11", False, "extended"),
    ("m11", (0, 2, 3, 5, 7, 10), "m11", "11", True, "extended"),
    ("m11", (0, 3, 5, 7, 10), "m11", "11", True, "extended"),
    ("13", (0, 2, 4, 7, 9, 10), "13", "13", False, "extended"),
    ("maj13", (0, 2, 4, 7, 9, 11), "maj13", "maj13", False, "extended"),
    ("7b9", (0, 1, 4, 7, 10), "7b9", "7♭9", False, "altered"),
    ("7#9", (0, 3, 4, 7, 10), "7#9", "7♯9", False, "altered"),
    ("7#11", (0, 4, 6, 7, 10), "7#11", "7♯11", False, "altered"),
    ("maj7#11", (0, 4, 6, 7, 11), "maj7#11", "maj7♯11", False, "altered"),
    ("7#5", (0, 4, 8, 10), "7#5", "7♯5", False, "altered"),
    ("7b5", (0, 4, 6, 10), "7b5", "7♭5", False, "altered"),
    # voicings without the fifth
    ("7", (0, 4, 10), "7", "7", False, "7th"),
    ("maj7", (0, 4, 11), "maj7", "maj7", False, "7th"),
    ("m7", (0, 3, 10), "m7", "7", True, "7th"),
    ("9", (0, 2, 4, 10), "9", "9", False, "extended"),
    ("maj9", (0, 2, 4, 11), "maj9", "maj9", False, "extended"),
    ("m9", (0, 2, 3, 10), "m9", "9", True, "extended"),
    ("13", (0, 4, 9, 10), "13", "13", False, "extended"),
    # two-note shapes
    ("5", (0, 7), "5", "5", False, "power"),
    ("maj", (0, 4), "", "", False, "triad"),
    ("min", (0, 3), "m", "", True, "triad"),
]
_QSETS = [(q, frozenset(q[1])) for q in QUALITIES]


def match_chord(weights, bass_pc):
    """weights: {pitch class: weight}. Returns (root, quality tuple) or None."""
    if not weights:
        return None
    top = max(weights.values())
    w = {pc: v for pc, v in weights.items() if v >= 0.12 * top}
    pcs = set(w)
    if len(pcs) < 2:
        return None
    if bass_pc not in pcs:
        bass_pc = None
    exact = []
    for root in pcs:
        rel = frozenset((p - root) % 12 for p in pcs)
        for order, (q, qs) in enumerate(_QSETS):
            if rel == qs:
                exact.append((0 if root == bass_pc else 1, order, root, q))
    if exact:
        exact.sort(key=lambda e: e[:3])
        return exact[0][2], exact[0][3]
    total = sum(w.values())
    avg = total / len(w)
    best = None
    for root in range(12):
        for order, (q, qs) in enumerate(_QSETS):
            if len(qs) < 3:
                continue
            hit = sum(v for pc, v in w.items() if (pc - root) % 12 in qs)
            miss = total - hit
            absent = sum(1 for iv in qs if (root + iv) % 12 not in pcs)
            score = hit - 1.2 * miss - 0.6 * avg * absent
            if root not in pcs:
                score -= avg
            if root == bass_pc:
                score += 0.2 * total
            score -= 0.001 * order
            if best is None or score > best[0]:
                best = (score, root, q)
    if best is None or best[0] <= 0.3 * total:
        return None
    return best[1], best[2]


def find_chords(m, bars):
    """Return list of [t0_tick, t1_tick, root, quality, bass_pc] and a 'block chords' flag."""
    div = m["div"]
    notes = [n for n in m["notes"] if n[4] != 9]
    if not notes:
        return [], False
    end = max(n[1] for n in notes)
    q = max(1, div // 8)
    onsets = sorted({int(round(n[0] / q)) * q for n in notes})

    def segment_stats(bounds):
        out = []
        j0 = 0
        for a, b in zip(bounds, bounds[1:]):
            if b <= a:
                continue
            weights, low = {}, None
            while j0 < len(notes) and notes[j0][1] <= a and notes[j0][0] < a - 64 * div:
                j0 += 1
            for n in notes[j0:]:
                if n[0] >= b:
                    break
                ov = min(n[1], b) - max(n[0], a)
                if ov <= 0 or ov < 0.1 * min(b - a, n[1] - n[0]):
                    continue
                pc = n[2] % 12
                weights[pc] = weights.get(pc, 0) + ov
                if ov >= 0.25 * (b - a) and (low is None or n[2] < low):
                    low = n[2]
            out.append((a, b, weights, None if low is None else low % 12))
        return out

    segs = segment_stats(onsets + [end])
    span = sum(b - a for a, b, _, _ in segs) or 1
    blocky = sum(b - a for a, b, w, _ in segs if len(w) >= 3) / span
    block = blocky >= 0.6
    if not block:
        # melodic / arpeggiated material: read the harmony per half bar instead
        bounds = []
        for a, b in zip(bars, bars[1:]):
            bounds.append(a)
            if (b - a) % 2 == 0 and b - a >= 2 * div:
                bounds.append(a + (b - a) // 2)
        bounds.append(bars[-1])
        bounds = [t for t in bounds if t < end] + [end]
        segs = segment_stats(bounds)

    chords = []
    for a, b, weights, bass in segs:
        c = match_chord(weights, bass)
        if c is None:
            if chords and len(weights) <= 1 and chords[-1][1] == a:
                chords[-1][1] = b  # a lone held/passing note extends the chord
            continue
        root, qual = c
        if chords and chords[-1][1] == a and chords[-1][2] == root \
                and chords[-1][3][0] == qual[0] and chords[-1][4] == bass:
            chords[-1][1] = b
        else:
            chords.append([a, b, root, qual, bass])
    return chords, block


PROFILE_MAJ = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
PROFILE_MIN = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


def _pearson(a, b):
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return num / den if den else 0.0


_HINT_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_HINT_DIR = re.compile(r"^([A-G])([#b♯♭]?)\s*(major|minor|maj|min|m)?$")
_HINT_FILE = re.compile(r"(?<![A-Za-z])([A-G])([#b♯♭]?)[ _-]?(major|minor|maj|min)(?![a-z])")


def key_hint(rel):
    """A key named by the path, e.g. a folder called 'Ab' or a file called 'x_Cmin.mid'.

    Returns (tonic pc, mode or None), or None when the path names no key.
    """
    parts = rel.replace("\\", "/").split("/")
    found = None
    for part in reversed(parts[:-1]):
        g = _HINT_DIR.match(part.strip())
        if g:
            found = g
            break
    if not found:
        found = _HINT_FILE.search(parts[-1])
    if not found:
        return None
    pc = (_HINT_PC[found.group(1)] + {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(found.group(2), 0)) % 12
    word = found.group(3)
    mode = None if not word else "major" if word.startswith("maj") else "minor"
    return pc, mode


def find_key(hist, chords, hint=None):
    """Return (tonic pc, 'major'|'minor', confidence 0..1)."""
    if not any(hist):
        return None
    ctotal = sum(c[1] - c[0] for c in chords) or 1
    scores = []
    for tonic in range(12):
        rot = hist[tonic:] + hist[:tonic]
        for mode, prof in (("major", PROFILE_MAJ), ("minor", PROFILE_MIN)):
            s = _pearson(rot, prof)
            minor = mode == "minor"
            share = sum(c[1] - c[0] for c in chords if c[2] == tonic and c[3][4] == minor) / ctotal
            s += 0.5 * share
            if chords:
                first, last = chords[0], chords[-1]
                if first[2] == tonic and first[3][4] == minor:
                    s += 0.15
                if last[2] == tonic and last[3][4] == minor:
                    s += 0.1
                elif last[2] == (tonic + 7) % 12 and not last[3][4]:
                    s += 0.08  # ends on the dominant, ready to loop
            if hint and hint[0] == tonic:
                s += 1.0 + (1.0 if hint[1] == mode else 0.0)
            scores.append((s, tonic, mode))
    scores.sort(reverse=True)
    conf = max(0.0, min(1.0, (scores[0][0] - scores[1][0]) / 0.3))
    return scores[0][1], scores[0][2], conf


KEY_NAMES = {
    "major": ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"],
    "minor": ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"],
}
SIMPLE = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
LETTERS = "CDEFGAB"
NATURAL = [0, 2, 4, 5, 7, 9, 11]
NUMERALS = ["I", "♭II", "II", "♭III", "III", "IV", "♯IV", "V", "♭VI", "VI", "♭VII", "VII"]
DEGREE_STEP = [0, 1, 1, 2, 2, 3, 3, 4, 5, 5, 6, 6]


def spell(pc, tonic, tonic_name):
    """Spell a pitch class as a scale degree of the key, e.g. the bVII of C is Bb, not A#."""
    deg = (pc - tonic) % 12
    letter = (LETTERS.index(tonic_name[0]) + DEGREE_STEP[deg]) % 7
    acc = (pc - NATURAL[letter] + 6) % 12 - 6
    if abs(acc) > 1:
        return SIMPLE[pc]
    return LETTERS[letter] + ("#" if acc == 1 else "b" if acc == -1 else "")


def name_chords(chords, key):
    out = []
    for t0, t1, root, qual, bass in chords:
        if key:
            tonic, mode, _ = key
            tname = KEY_NAMES[mode][tonic]
            rname = spell(root, tonic, tname)
            bname = spell(bass, tonic, tname) if bass is not None else None
            num = NUMERALS[(root - tonic) % 12]
            roman = (num.lower() if qual[4] else num) + qual[3]
        else:
            rname, roman = SIMPLE[root], ""
            bname = SIMPLE[bass] if bass is not None else None
        name = rname + qual[2]
        if bass is not None and bass != root and len(qual[1]) > 2:
            name += "/" + bname
        out.append(dict(t0=t0, t1=t1, name=name, roman=roman, family=qual[5], root=root,
                        qid=qual[0], minor=qual[4], bass=root if bass is None else bass,
                        slash=bass is not None and bass != root and len(qual[1]) > 2))
    return out


NOTE_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]


def pitch_name(p):
    return "%s%d" % (NOTE_NAMES[p % 12], p // 12 - 1)


# ----------------------------------------------------------------------------
# Auto-tagging: what the harmony and the playing are doing
# ----------------------------------------------------------------------------

_M, _m = "M", "m"
# name, mode, chords as (semitones above the tonic, major-ish or minor-ish)
PROGRESSIONS = [
    ("axis progression", "major", [(0, _M), (7, _M), (9, _m), (5, _M)]),
    ("axis progression", "minor", [(0, _m), (8, _M), (3, _M), (10, _M)]),
    ("doo-wop changes", "major", [(0, _M), (9, _m), (5, _M), (7, _M)]),
    ("Pachelbel", "major", [(0, _M), (7, _M), (9, _m), (4, _m), (5, _M), (0, _M), (5, _M), (7, _M)]),
    ("royal road", "major", [(5, _M), (7, _M), (4, _m), (9, _m)]),
    ("Andalusian cadence", "minor", [(0, _m), (10, _M), (8, _M), (7, _M)]),
    ("aeolian vamp", "minor", [(0, _m), (10, _M), (8, _M), (10, _M)]),
    ("ii-V-I", "major", [(2, _m), (7, _M), (0, _M)]),
    ("ii-V-I", "minor", [(2, _m), (7, _M), (0, _m)]),
]
DIATONIC = {
    "major": {(0, _M), (2, _m), (4, _m), (5, _M), (7, _M), (9, _m), (11, _m)},
    "minor": {(0, _m), (2, _m), (3, _M), (5, _m), (7, _m), (7, _M), (8, _M), (10, _M)},
}
DOMINANT = {"7", "9", "13", "7b9", "7#9", "7#11", "7#5", "7b5"}


def _contains(seq, pat, loop):
    """True when pat occurs in seq; with loop, the end of seq runs on into its start."""
    if len(seq) < len(pat):
        return False
    s = seq + seq[:len(pat) - 1] if loop else seq
    return any(s[i:i + len(pat)] == pat for i in range(len(s) - len(pat) + 1))


def _longest_run(flags):
    best = cur = 0
    for f in flags:
        cur = cur + 1 if f else 0
        best = max(best, cur)
    return best


def harmony_tags(named, key, bars, nbars):
    """Tags read from the chord sequence: named progressions, borrowed colour, bass motion."""
    if not named or not key:
        return []
    tonic, mode = key[0], key[1]
    tags = []
    seq, ch = [], []          # consecutive repeats of the same chord function folded together
    for c in named:
        if c["family"] in ("sus", "power"):
            q = None          # no third: fits either quality
        else:
            q = _m if c["minor"] else _M
        d = ((c["root"] - tonic) % 12, q)
        if not seq or seq[-1] != d:
            seq.append(d)
            ch.append(c)
    if len(seq) > 1 and seq[0] == seq[-1]:
        loop, lch = seq[:-1], ch[:-1]
    else:
        loop, lch = seq, ch
    have = set(seq)

    for name, pmode, pat in PROGRESSIONS:
        # only these two keep their name whichever chord the loop starts on
        if pmode == mode and name not in tags and \
                _contains(loop, pat, name in ("axis progression", "ii-V-I")):
            tags.append(name)
    if mode == "major" and have == {(0, _M), (5, _M), (7, _M)}:
        tags.append("I-IV-V")

    # twelve-bar blues: the chord sounding at the top of each bar
    if nbars >= 12 and nbars % 12 == 0:
        degs = []
        for b in range(12):
            t = bars[b]
            hit = next((c for c in named if c["t0"] <= t < c["t1"]), None) or \
                next((c for c in named if t <= c["t0"] < bars[b + 1]), None)
            degs.append(None if hit is None else (hit["root"] - tonic) % 12)
        allowed = [(0,), (0, 5), (0,), (0, 7), (5,), (5, 6), (0,), (0, 9), (7, 2, 8), (5, 7), (0,), (0, 7)]
        if all(d in a for d, a in zip(degs, allowed)):
            tags.append("12-bar blues")

    roots = [d[0] for d in loop]
    if len(roots) >= 4:
        if _longest_run([(b - a) % 12 == 5 for a, b in zip(roots, roots[1:])]) >= 3:
            tags.append("circle of fifths")
        elif mode == "major" and _contains(roots, [0, 9, 2, 7], True):
            tags.append("turnaround")

    bass = [c["bass"] for c in lch]
    if _longest_run([(a - b) % 12 in (1, 2) for a, b in zip(bass, bass[1:])]) >= 2:
        tags.append("descending bass")
    if _longest_run([(b - a) % 12 in (1, 2) for a, b in zip(bass, bass[1:])]) >= 2:
        tags.append("ascending bass")
    # three or more different chords in a row over one bass note
    if _longest_run([a["bass"] == b["bass"] for a, b in zip(named, named[1:])]) >= 2:
        tags.append("pedal bass")

    after = list(zip(zip(seq, ch), seq[1:] + seq[:1]))
    plain = [(d, nxt) for (d, c), nxt in after if c["qid"] not in DOMINANT and c["family"] != "aug"]
    if mode == "major":
        if have & {(3, _M), (8, _M), (5, _m)}:
            tags.append("borrowed chords")
        elif (10, _M) in have:
            tags.append("mixolydian colour")
        if any(d == (2, _M) and nxt[0] != 7 for d, nxt in plain) or \
                any(d[0] == 0 and c["qid"] == "maj7#11" for d, c in zip(seq, ch)):
            tags.append("lydian colour")
    else:
        if (5, _M) in have:
            tags.append("dorian colour")
        if (7, _M) in have:
            tags.append("harmonic minor")
        if seq[-1] == (0, _M):
            tags.append("picardy third")
    flat2 = [nxt[0] for d, nxt in plain if d[0] == 1 and d[1] != _m]
    if 7 in flat2:
        tags.append("Neapolitan")
    if any(n != 7 for n in flat2):
        tags.append("phrygian colour")

    ring = list(zip(seq, ch)) + [(seq[0], ch[0])]
    for (d, c), (nd, _) in zip(ring, ring[1:]):
        if d[1] != _M or nd[0] != (d[0] + 5) % 12:
            if c["qid"] in DOMINANT and d[0] == 1 and nd[0] == 0 and "tritone substitution" not in tags:
                tags.append("tritone substitution")
            continue
        if d not in DIATONIC[mode] and d[0] != 7 and "secondary dominants" not in tags:
            tags.append("secondary dominants")

    last = seq[-1]
    if last[0] == 0:
        tags.append("ends on tonic")
    elif last[0] == 7 and last[1] != _m:
        tags.append("ends on dominant")

    rate = len(named) / float(max(1, nbars))
    if rate <= 0.5:
        tags.append("slow harmony")
    elif rate >= 2:
        tags.append("busy harmony")
    return tags


def texture_tags(pitched, div):
    """Tags read from how the notes are played: timing, dynamics, register, voicing."""
    if len(pitched) < 4:
        return []
    tags = []
    tol = max(1, div // 120)

    def off(t, unit):
        r = t % unit
        return min(r, unit - r) > tol

    groups = {}
    for n in pitched:
        groups.setdefault(n[0], []).append(n)
    total = float(len(pitched))

    loose = sum(1 for n in pitched if off(n[0], div / 4.0) and off(n[0], div / 6.0)) / total
    tags.append("quantised" if loose < 0.02 else "humanised timing")
    if loose < 0.02:
        trip = sum(1 for n in pitched if off(n[0], div / 4.0)) / total
        if trip >= 0.15:
            tags.append("triplets")
        # an off-beat attack with nothing struck on the beat that follows it
        beats = {int(round(t / float(div))) for t in groups if not off(t, div)}
        synco = sum(len(g) for t, g in groups.items()
                    if off(t, div) and int(t // div) + 1 not in beats) / total
        if synco >= 0.2:
            tags.append("syncopated")

    vels = [n[3] for n in pitched]
    mean = sum(vels) / total
    sd = math.sqrt(sum((v - mean) ** 2 for v in vels) / total)
    if sd < 0.5:
        tags.append("fixed velocity")
    elif sd >= 12:
        tags.append("dynamic")

    weight = sum(n[1] - n[0] for n in pitched) or 1
    centre = sum(n[2] * (n[1] - n[0]) for n in pitched) / float(weight)
    if centre < 50:
        tags.append("low register")
    elif centre > 70:
        tags.append("high register")

    spans = sorted(max(x[2] for x in g) - min(x[2] for x in g) for g in groups.values() if len(g) >= 3)
    if len(spans) >= 2:
        mid = spans[len(spans) // 2]
        if mid <= 12:
            tags.append("close voicings")
        elif mid >= 24:
            tags.append("wide voicings")
    return tags


# ----------------------------------------------------------------------------
# Whole-file analysis
# ----------------------------------------------------------------------------


def analyse(path, detail=False, rel=None):
    with open(path, "rb") as f:
        data = f.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("file is larger than 8 MB")
    m = parse_midi(data)
    div, notes = m["div"], m["notes"]
    tm = TempoMap(div, m["tempos"])
    pitched = [n for n in notes if n[4] != 9]
    drums = len(notes) - len(pitched)
    end = m["end"]
    bars, sigs = bar_ticks(div, m["timesigs"], max(end, 1))
    first = notes[0][0] if notes else 0
    last_end = max((n[1] for n in notes), default=0)
    nbars = max(1, bisect.bisect_left(bars, last_end)) if notes else 0

    hist = [0.0] * 12
    for n in pitched:
        hist[n[2] % 12] += n[1] - n[0]
    chords, block = find_chords(m, bars)
    hint = key_hint(rel) if rel else None
    key = find_key(hist, chords, hint) if pitched else None
    named = name_chords(chords, key)

    # polyphony
    ev = sorted([(n[0], 1) for n in pitched] + [(n[1], -1) for n in pitched])
    poly = cur = 0
    for _, d in ev:
        cur += d
        poly = max(poly, cur)

    bpm = 60e6 / tm.us[0]
    tempo_changes = len(set(tm.us)) > 1
    num, den = sigs[0][1], sigs[0][2]
    dur = tm.sec(last_end)

    auto = []
    if key:
        tonic, mode, conf = key
        key_name = "%s %s" % (KEY_NAMES[mode][tonic], mode)
        auto += [key_name, mode]
        scale = {0, 2, 4, 5, 7, 9, 11} if mode == "major" else {0, 2, 3, 5, 7, 8, 10, 11}
        total = sum(hist) or 1
        outside = sum(v for pc, v in enumerate(hist) if (pc - tonic) % 12 not in scale) / total
        auto.append("diatonic" if outside < 0.03 else "chromatic")
    else:
        key_name, conf = "", 0.0
    if notes:
        auto.append("%d bpm" % round(bpm))
        auto.append("slow" if bpm < 76 else "mid-tempo" if bpm <= 118 else "fast")
        if tempo_changes:
            auto.append("tempo changes")
        if (num, den) != (4, 4):
            auto.append("%d/%d" % (num, den))
        auto.append("%d bar%s" % (nbars, "" if nbars == 1 else "s"))
    fams = {c["family"] for c in named}
    labels = dict(triad="triads", power="power chords", sus="sus chords", dim="diminished",
                  aug="augmented", extended="extended chords", altered="altered chords",
                  add9="add9")
    labels["7th"] = "7th chords"
    labels["6th"] = "6th chords"
    for fam in ("triad", "7th", "6th", "add9", "extended", "altered", "sus", "dim", "aug", "power"):
        if fam in fams:
            auto.append(labels[fam])
    if any(c["slash"] for c in named):
        auto.append("slash chords")
    uniq = len({c["name"] for c in named})
    if named:
        auto.append("2-chord vamp" if uniq == 2 else "%d chord%s" % (uniq, "" if uniq == 1 else "s"))
        auto.append("block chords" if block else "melodic")
    elif pitched:
        auto.append("melodic")
    auto += harmony_tags(named, key, bars, nbars)
    auto += texture_tags(pitched, div)
    if drums:
        auto.append("drums")
    if not notes:
        auto.append("empty")

    summary = dict(
        key=key_name, conf=round(conf, 2), keysrc="name" if hint and key else "notes", bpm=round(bpm, 1), sig="%d/%d" % (num, den),
        bars=nbars, dur=round(dur, 2), notes=len(notes),
        chords=[c["name"] for c in named[:64]], roman=[c["roman"] for c in named[:64]],
        auto=auto,
    )
    if not detail:
        return summary
    summary.update(
        notelist=[[round(tm.sec(n[0]), 4), round(tm.sec(n[1]) - tm.sec(n[0]), 4), n[2], n[3], n[4]]
                  for n in notes[:20000]],
        barsec=[round(tm.sec(t), 4) for t in bars[:nbars + 1]],
        chordlist=[dict(t0=round(tm.sec(c["t0"]), 4), t1=round(tm.sec(c["t1"]), 4),
                        name=c["name"], roman=c["roman"]) for c in named[:400]],
        first=round(tm.sec(first), 4),
        range=[min(n[2] for n in pitched), max(n[2] for n in pitched)] if pitched else None,
        rangename=("%s – %s" % (pitch_name(min(n[2] for n in pitched)),
                                pitch_name(max(n[2] for n in pitched)))) if pitched else "",
        poly=poly, drums=drums, tracks=m["names"][:8], tempo_changes=tempo_changes,
        channels=sorted({n[4] + 1 for n in notes}),
    )
    return summary


# ----------------------------------------------------------------------------
# Library + tag store
# ----------------------------------------------------------------------------


class Library:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.lock = threading.Lock()
        self.files = []  # dicts: rel, key (normalised rel), summary...
        self.store_path = os.path.join(self.root, TAGS_FILE)
        self.store = {"version": 1, "files": {}}
        if os.path.exists(self.store_path):
            with open(self.store_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict) and isinstance(loaded.get("files"), dict):
                self.store = loaded

    def scan(self):
        paths = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith((".", "_")))
            for fn in sorted(filenames):
                if fn.lower().endswith((".mid", ".midi")) and not fn.startswith("."):
                    paths.append(os.path.join(dirpath, fn))
        for i, p in enumerate(paths):
            rel = os.path.relpath(p, self.root)
            parts = rel.split(os.sep)
            item = dict(id=i, rel=rel, k=unicodedata.normalize("NFC", rel.replace(os.sep, "/")),
                        pack=parts[0] if len(parts) > 1 else "",
                        sub="/".join(parts[1:-1]),
                        name=os.path.splitext(parts[-1])[0])
            try:
                item.update(analyse(p, rel=rel))
            except Exception as e:  # unreadable file: list it, flag it
                item.update(key="", conf=0, bpm=0, sig="", bars=0, dur=0, notes=0,
                            chords=[], roman=[], auto=["unreadable"], err=str(e))
            self.files.append(item)
            if (i + 1) % 500 == 0:
                print("  analysed %d / %d" % (i + 1, len(paths)), flush=True)
        return len(paths)

    def public(self, item):
        meta = self.store["files"].get(item["k"], {})
        out = {k: v for k, v in item.items() if k != "k"}
        out["tags"] = meta.get("tags", [])
        out["note"] = meta.get("note", "")
        out["fav"] = bool(meta.get("fav"))
        return out

    def _save(self):
        tmp = self.store_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.store, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, self.store_path)

    @staticmethod
    def clean_tags(tags):
        seen, out = set(), []
        for t in tags:
            t = " ".join(str(t).split())[:60]
            if t and t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
        return out[:50]

    def set_meta(self, fid, tags, note, fav):
        with self.lock:
            item = self.files[fid]
            meta = dict(tags=self.clean_tags(tags), note=str(note)[:2000], fav=bool(fav))
            if meta["tags"] or meta["note"] or meta["fav"]:
                self.store["files"][item["k"]] = meta
            else:
                self.store["files"].pop(item["k"], None)
            self._save()
            return self.public(item)

    def bulk_add(self, ids, add):
        add = self.clean_tags(add)
        with self.lock:
            for fid in ids:
                item = self.files[fid]
                meta = self.store["files"].setdefault(item["k"], dict(tags=[], note="", fav=False))
                meta["tags"] = self.clean_tags(list(meta.get("tags", [])) + add)
            self._save()
        return len(ids)


LIB = None
STASH = collections.OrderedDict()  # token -> (file name, bytes): generated files waiting to be dragged out
STASH_LOCK = threading.Lock()


def _midi_headers(name):
    return {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe="")}


class Handler(BaseHTTPRequestHandler):
    server_version = "midisnap"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _local(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self._local():
            return self._send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        try:
            if u.path == "/":
                with open(os.path.join(HERE, "midisnap.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if u.path == "/api/library":
                return self._send(200, dict(root=LIB.root, files=[LIB.public(f) for f in LIB.files]))
            if u.path == "/api/file":
                fid = int(parse_qs(u.query).get("id", ["-1"])[0])
                if not 0 <= fid < len(LIB.files):
                    return self._send(404, {"error": "no such file"})
                item = LIB.files[fid]
                out = LIB.public(item)
                try:
                    out.update(analyse(os.path.join(LIB.root, item["rel"]), detail=True, rel=item["rel"]))
                except Exception as e:
                    out["err"] = str(e)
                return self._send(200, out)
            if u.path == "/api/raw":
                fid = int(parse_qs(u.query).get("id", ["-1"])[0])
                if not 0 <= fid < len(LIB.files):
                    return self._send(404, {"error": "no such file"})
                item = LIB.files[fid]
                with open(os.path.join(LIB.root, item["rel"]), "rb") as f:
                    data = f.read(MAX_FILE_BYTES)
                return self._send(200, data, "audio/midi", _midi_headers(os.path.basename(item["rel"])))
            if u.path.startswith("/api/stash/"):
                with STASH_LOCK:
                    hit = STASH.get(u.path.split("/")[3])
                if not hit:
                    return self._send(404, {"error": "expired"})
                return self._send(200, hit[1], "audio/midi", _midi_headers(hit[0]))
            if u.path == "/api/export.csv":
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["path", "pack", "key", "bpm", "time_sig", "bars", "seconds", "chords",
                            "roman", "auto_tags", "tags", "note", "favorite"])
                for f in LIB.files:
                    p = LIB.public(f)
                    w.writerow([p["rel"], p["pack"], p["key"], p["bpm"], p["sig"], p["bars"], p["dur"],
                                " ".join(p["chords"]), " ".join(p["roman"]), "; ".join(p["auto"]),
                                "; ".join(p["tags"]), p["note"], "yes" if p["fav"] else ""])
                return self._send(200, buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8",
                                  {"Content-Disposition": 'attachment; filename="midisnap.csv"'})
            return self._send(404, {"error": "not found"})
        except Exception as e:
            return self._send(500, {"error": str(e)})

    def do_POST(self):
        # the custom header cannot be sent cross-site without a CORS preflight, which is never granted
        if not self._local() or self.headers.get("X-MidiSnap") != "1":
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self._send(413, {"error": "too large"})
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/tags":
                fid = int(body["id"])
                if not 0 <= fid < len(LIB.files):
                    return self._send(404, {"error": "no such file"})
                return self._send(200, LIB.set_meta(fid, body.get("tags", []), body.get("note", ""),
                                                    body.get("fav", False)))
            if self.path == "/api/stash":
                data = base64.b64decode(body.get("data", ""))
                if data[:4] != b"MThd" or len(data) > 1_000_000:
                    return self._send(400, {"error": "not a MIDI file"})
                name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", str(body.get("name", "ostinato")))[:150] + ".mid"
                token = secrets.token_urlsafe(12)
                with STASH_LOCK:
                    STASH[token] = (name, data)
                    while len(STASH) > 32:
                        STASH.popitem(last=False)
                return self._send(200, {"url": "/api/stash/%s/%s" % (token, quote(name, safe="")), "name": name})
            if self.path == "/api/bulk":
                ids = [int(i) for i in body.get("ids", []) if 0 <= int(i) < len(LIB.files)]
                return self._send(200, {"changed": LIB.bulk_add(ids, body.get("add", []))})
            return self._send(404, {"error": "not found"})
        except Exception as e:
            return self._send(500, {"error": str(e)})


def main():
    global LIB
    ap = argparse.ArgumentParser(description="Browse, audition, analyse and tag MIDI files.")
    ap.add_argument("library", nargs="?", default=os.getcwd(),
                    help="folder of MIDI files (default: the current directory)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true", help="do not open the browser")
    args = ap.parse_args()
    if not os.path.isdir(args.library):
        sys.exit("Not a folder: %s" % args.library)
    LIB = Library(args.library)
    print("Scanning %s ..." % LIB.root, flush=True)
    n = LIB.scan()
    print("%d MIDI files analysed." % n, flush=True)
    srv = None
    for port in range(args.port, args.port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        sys.exit("No free port near %d" % args.port)
    url = "http://127.0.0.1:%d/" % srv.server_address[1]
    print("midisnap is running at %s  (Ctrl-C to quit)" % url, flush=True)
    if not args.no_open:
        threading.Timer(0.4, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
