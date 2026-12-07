#!/usr/bin/env python3
"""Extract word-level timings from a film's audio, for text you already have.

Use this when an .srt has been corrected by hand and only its timings are
wrong: the text is kept, and apply_times.py lays these timings underneath it.
For a new film, subtitle.py (or transcribe.py) does all of this already.

Timings now come from WhisperX forced alignment rather than Whisper's own
word timestamps, so they are accurate to a few hundredths of a second.

    python3 retime.py FILM [-o word_times.json] [--track N] [--model large-v3]
"""
import argparse, os, shutil, sys, tempfile


def main():
    p = argparse.ArgumentParser(description="Extract word-level timings from a film's audio.")
    p.add_argument("film")
    p.add_argument("-o", "--out", default="word_times.json")
    p.add_argument("--track", type=int, default=0)
    p.add_argument("--lang", default="pt")
    p.add_argument("--model", default="large-v3")
    p.add_argument("--isolate-vocals", action="store_true")
    a = p.parse_args()
    if not os.path.exists(a.film):
        sys.exit("no such file: %s" % a.film)

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import transcribe
    with tempfile.TemporaryDirectory() as tmp:
        r = transcribe.run(a.film, tmp, track=a.track, lang=a.lang,
                           model=a.model, vocals=a.isolate_vocals)
        shutil.copyfile(r["times"], a.out)
    print("  word timings -> %s" % a.out)


if __name__ == "__main__":
    main()
