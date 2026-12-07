#!/usr/bin/env python3
"""Correct Brazilian spellings and obvious Whisper artefacts in a .srt.

Whisper's training data is heavily Brazilian, so even a European Portuguese
soundtrack comes back with Brazilian orthography in places — génio written
gênio, and so on. It also invents text over music and silence.

    python3 fix_pt.py in.srt out.srt [--silent-until SECONDS]

The word list lives in data/br_to_pt.tsv, so it can grow film by film without
touching the code.
"""
import os, re, sys

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "br_to_pt.tsv")


def load_words(path=DATA):
    """Brazilian -> European pairs, one per line, tab-separated. # comments."""
    words = {}
    for line in open(path, encoding="utf-8"):
        line = line.split("#", 1)[0].rstrip("\n")
        if "\t" in line:
            bad, good = line.split("\t", 1)
            if bad.strip() and good.strip():
                words[bad.strip()] = good.strip()
    return words


ACUTE = load_words()

# Lines Whisper produces over music, logos and silence.
JUNK = re.compile(
    r"^\s*(legendas?|subtitles?|transcri\w+|amara\.org|tradu\w+ por|"
    r"obrigad[oa] por (ver|assistir)|inscreva-se|www\.|http|"
    r"\[m[úu]sica\]|\(m[úu]sica\)|♪+\s*♪*|"
    r"a cidade no brasil|a cria[çc][ãa]o|o que [ée] isso\??)\s*$", re.I)


# Anything Whisper produces before this many seconds is dropped — useful when
# a film opens on a studio logo and music. Set per film with --silent-until;
# transcribe.py's speech detection makes this rarely necessary.
SILENT_UNTIL = 0.0


def fix(text):
    for bad, good in ACUTE.items():
        text = re.sub(r"\b" + re.escape(bad) + r"\b", good, text, flags=re.I)
        cap = bad.capitalize()
        text = re.sub(r"\b" + re.escape(cap) + r"\b", good.capitalize(), text)
    return text


def main():
    src, dst = sys.argv[1], sys.argv[2]
    silent_until = SILENT_UNTIL
    if "--silent-until" in sys.argv:
        silent_until = float(sys.argv[sys.argv.index("--silent-until") + 1])
    blocks = open(src, encoding="utf-8").read().strip().split("\n\n")
    out, dropped, changed = [], 0, 0
    last_text, last_secs = None, -99.0
    for b in blocks:
        lines = b.split("\n")
        if len(lines) < 3:
            continue
        body = "\n".join(lines[2:])
        start = lines[1].split(" --> ")[0]
        h, m, rest = start.split(":")
        secs = int(h) * 3600 + int(m) * 60 + float(rest.replace(",", "."))
        if secs < silent_until:
            dropped += 1
            continue
        if JUNK.match(body.strip()):
            dropped += 1
            continue
        # Whisper stuck in a loop repeats a line; once is enough on screen
        flat = " ".join(body.split()).lower()
        if flat == last_text and secs - last_secs < 4.0:
            dropped += 1
            last_secs = secs
            continue
        last_text, last_secs = flat, secs
        new = fix(body)
        if new != body:
            changed += 1
        out.append(lines[0] + "\n" + lines[1] + "\n" + new)
    # renumber after any removals
    final = []
    for n, b in enumerate(out, 1):
        l = b.split("\n")
        final.append("\n".join([str(n)] + l[1:]))
    open(dst, "w", encoding="utf-8").write("\n\n".join(final) + "\n")
    print(f"  {len(blocks)} cues in, {len(final)} out")
    print(f"  {changed} cue(s) corrected, {dropped} junk cue(s) removed")


if __name__ == "__main__":
    main()
