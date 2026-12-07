#!/usr/bin/env python3
"""Time subtitles the way professional subtitlers do.

The cues arrive timed to the words: each starts when its first word is
spoken and ends when its last word finishes. That is the floor — a subtitle
never leaves the screen while its line is still being said. On top of it:

  lead-in      appear a beat (0.12s) before the voice, so the eye is there
  lead-out     stay half a second after the voice stops
  reading      stay long enough to read — 13 characters a second, the rate
               Netflix sets for children's programmes, which suits a learner
  duration     at least 1 second, at most 7, unless the speech itself is longer
  gaps         either 2 frames or at least half a second: a shorter gap
               makes the text flicker, so it is closed instead
  shot changes with --shots, a subtitle ending just before a cut is held to
               the cut, and one starting just after a cut starts on it

Nothing ever overlaps: the next subtitle always wins.

    python3 fix_timing.py in.srt out.srt [--cps 13] [--shots shots.txt]
"""
import argparse, bisect

FRAME = 1 / 25          # PAL; two frames is the minimum gap
GAP = 2 * FRAME
LEAD_IN = 0.12
LEAD_OUT = 0.5
MAX_HOLD = 1.2          # longest a line stays after its words, for reading
MIN_DUR = 1.0
MAX_DUR = 7.0
CLOSE_GAP = 0.5         # gaps shorter than this are closed
SHOT_SNAP = 0.5         # how close to a cut counts as "at" the cut


def s(t):
    h, m, r = t.split(":")
    sec, ms = r.split(",")
    return int(h) * 3600 + int(m) * 60 + int(sec) + int(ms) / 1000


def f(x):
    x = max(0, x)
    ms = int(round(x * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    sec, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, sec, ms)


def load(path):
    cues = []
    for b in open(path, encoding="utf-8").read().strip().split("\n\n"):
        l = b.split("\n")
        if len(l) < 3:
            continue
        a, z = [x.strip() for x in l[1].split(" --> ")]
        cues.append({"a": s(a), "z": s(z), "spoken": s(z), "text": l[2:]})
    return cues


def retime(cues, cps=13.0, shots=None):
    shots = sorted(shots or [])

    def next_shot(t):
        i = bisect.bisect_right(shots, t)
        return shots[i] if i < len(shots) else None

    def prev_shot(t):
        i = bisect.bisect_left(shots, t)
        return shots[i - 1] if i > 0 else None

    # starts: a beat early, or on a cut just before
    for i, c in enumerate(cues):
        a = c["a"] - LEAD_IN
        ps = prev_shot(c["a"])
        if ps is not None and 0 <= c["a"] - ps <= SHOT_SNAP:
            a = ps
        floor = cues[i - 1]["spoken"] + GAP if i else 0.0
        c["a"] = max(a, floor, 0.0)

    # ends: never before the words finish; then reading time and lead-out
    for i, c in enumerate(cues):
        chars = sum(len(t) for t in c["text"])
        # reading time may hold a line past its words, but not for long: a
        # subtitle hanging on in silence feels like it is waiting for nothing
        want = max(c["spoken"] + LEAD_OUT,
                   min(c["a"] + max(MIN_DUR, chars / cps), c["spoken"] + MAX_HOLD))
        want = min(want, max(c["spoken"], c["a"] + MAX_DUR))
        nxt = cues[i + 1]["a"] - GAP if i + 1 < len(cues) else None
        ns = next_shot(c["spoken"])
        if ns is not None:
            if want < ns <= want + SHOT_SNAP:
                want = ns - GAP                 # hold to the cut
            elif c["spoken"] <= ns < want and want - ns < SHOT_SNAP:
                want = ns - GAP                 # don't linger across a cut
        if nxt is not None:
            if nxt - want < CLOSE_GAP:          # close a flickering gap
                want = nxt
            want = min(want, nxt)
        c["z"] = max(want, c["a"] + 0.3)
    return cues


def main():
    p = argparse.ArgumentParser(description="Time subtitles to speech, reading speed and cuts.")
    p.add_argument("src")
    p.add_argument("dst")
    p.add_argument("--cps", type=float, default=13.0,
                   help="reading speed, characters a second (13 children/learners, 17 adults)")
    p.add_argument("--shots", help="shot-change times, one per line (see subtitle.py)")
    a = p.parse_args()

    cues = load(a.src)
    shots = None
    if a.shots:
        shots = [float(x) for x in open(a.shots) if x.strip()]
    cues = retime(cues, a.cps, shots)

    out = ["%d\n%s --> %s\n%s" % (i, f(c["a"]), f(c["z"]), "\n".join(c["text"]))
           for i, c in enumerate(cues, 1)]
    open(a.dst, "w", encoding="utf-8").write("\n\n".join(out) + "\n")

    durs = [c["z"] - c["a"] for c in cues]
    cut = sum(1 for c in cues if c["z"] < c["spoken"] - 0.01)
    print("  %d cues; average %.1fs on screen, longest %.1fs" % (
        len(cues), sum(durs) / len(durs), max(durs)))
    print("  %d end before their words do (only where the next line starts)" % cut)
    if shots:
        print("  timed around %d shot changes" % len(shots))


if __name__ == "__main__":
    main()
