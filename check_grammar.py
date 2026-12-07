#!/usr/bin/env python3
"""Find and fix lines that are broken rather than merely misheard.

A wrong word is tolerable if the sentence still reads as Portuguese. A line
like "em troca de abrir contra o frio" is not — it teaches a learner a phrase
that does not exist. This fixes the ones that can be fixed mechanically and
lists the rest for a person to judge.

    python3 check_grammar.py in.srt out.srt      fix and report
    python3 check_grammar.py in.srt --report     report only
    ... --fixes films/beauty-and-the-beast.tsv   add one film's own fixes
"""
import re, sys


def load_fixes(path):
    """regex<TAB>replacement per line; # starts a comment.

    A line starting @M:SS (or @H:MM:SS) and a TAB applies only to the
    subtitle that starts at that moment, give or take two seconds:
        @4:41<TAB>^Dama\\.$<TAB>
    An empty replacement that leaves a subtitle empty removes it."""
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#") or "\t" not in line:
            continue
        at = None
        if line.startswith("@"):
            stamp, line = line[1:].split("\t", 1)
            at = 0.0
            for part in stamp.split(":"):
                at = at * 60 + float(part)
            if "\t" not in line:
                continue
        pat, rep = line.split("\t", 1)
        out.append((pat, rep, at))
    return out


def secs(stamp):
    h, m, r = stamp.split(" --> ")[0].strip().split(":")
    return int(h) * 3600 + int(m) * 60 + float(r.replace(",", "."))

# Confusions Whisper makes between words that sound alike, where only one
# reading is grammatical. Each is a whole phrase so context decides.
FIXES = [
    (r"\bem troca de abrir contra o frio\b", "em troca de abrigo contra o frio"),
    (r"\bde abrir contra o (frio|vento|tempo)\b", r"de abrigo contra o \1"),
    (r"\bem troca de abrir\b(?!\s+a\b)", "em troca de abrigo"),
    # gerund where the noun is meant
    (r"\buma velha pedindo\b", "uma velha pedinte"),
    (r"\bvelha pedindo\b", "velha pedinte"),
    # wrong gender/number on a noun
    (r"\bduelas de espadas?\b", "duelos de espadas"),
]
# Character names and other one-film fixes live in films/<film>.tsv and are
# passed with --fixes, so one film's names never touch another's subtitles.

SUSPECT = [
    # preposition then a bare infinitive then another preposition
    (r"\b(de|em|para|com|por)\s+(abrir|fechar|correr|andar|ver|dar|pôr)\s+(contra|sobre|entre|dentro)\b",
     "preposition + infinitive where a noun belongs"),
    # article disagreeing with the following noun is usually a mishearing
    (r"\b(o)\s+(uma|umas)\b", "article disagreement"),   # "a um" is usually the preposition
    # gerund immediately after a noun, where Portugal uses a+infinitive or an
    # agent noun — a real grammar fault rather than a missing full stop
    (r"\b(um|uma|o|a)\s+\w+\s+\w+ndo\b(?!\s+(para|que|e))", "gerund after a noun"),
    # three or more repeats of the same short word
    (r"\b(\w{2,})(\s+\1){2,}\b", "word repeated three or more times"),
]


def blocks_of(path):
    return [b.split("\n") for b in open(path, encoding="utf-8").read().strip().split("\n\n")]


def tidy(out):
    """House style across lines: one kind of speaker dash, no empty dash lines,
    and a capital letter where a new sentence starts. Lyrics are left alone."""
    changed = 0
    prev_end = "."
    for b in out:
        body = b[2]
        if "♪" in body:
            prev_end = "."
            continue
        lines = [re.sub(r"^[–—]\s*", "- ", l) for l in body.split("\n")]
        lines = [l for l in lines if l.strip() not in ("-", "")]
        if len(lines) == 1 and lines[0].startswith("- "):
            lines[0] = lines[0][2:]             # a lone dash means nothing
        new = "\n".join(lines)
        if re.search(r"[.!?…]$", prev_end) and not new.startswith("..."):
            new = re.sub(r"^(- )?([a-zà-ú])", lambda m: (m.group(1) or "") + m.group(2).upper(), new)
        if new != body:
            b[2] = new
            changed += 1
        prev_end = new.rstrip()[-1:] if new.strip() else prev_end
    return changed


def main():
    src = sys.argv[1]
    report_only = "--report" in sys.argv
    dst = None if report_only else sys.argv[2]
    fixes = [(p, r, None) for p, r in FIXES]
    if "--fixes" in sys.argv:
        fixes += load_fixes(sys.argv[sys.argv.index("--fixes") + 1])

    out, fixed, flagged = [], 0, []
    for b in blocks_of(src):
        if len(b) < 3:
            continue
        stamp, body = b[1], "\n".join(b[2:])
        new = body
        t = secs(stamp)
        for pat, rep, at in fixes:
            if at is not None and abs(t - at) > 2.0:
                continue
            new = re.sub(pat, rep, new, flags=re.I)
        if new != body:
            fixed += 1
        if not new.strip():
            continue                         # a fix removed this subtitle
        for pat, why in SUSPECT:
            if re.search(pat, new, re.I | re.M):
                flagged.append((stamp.split(" --> ")[0], new, why))
                break
        out.append([b[0], stamp, new])

    fixed += tidy(out)
    print(f"  {fixed} line(s) corrected automatically")
    print(f"  {len(flagged)} line(s) need a human ear:\n")
    for t, txt, why in flagged[:40]:
        print(f"    {t}  [{why}]")
        print(f"       {txt[:100]}")
    if dst:
        open(dst, "w", encoding="utf-8").write(
            "\n\n".join("\n".join([str(n)] + b[1:]) for n, b in enumerate(out, 1)) + "\n")
        print(f"\n  written to {dst}")


if __name__ == "__main__":
    main()
