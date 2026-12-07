#!/usr/bin/env python3
"""Replace Whisper's guesses at song lyrics with the real ones.

Singing is where Whisper is weakest: stretched vowels, harmonies and an
orchestra underneath. If you have the lyrics, save them as a plain text file —
one sung line per line, blank lines and [Chorus]-style labels are ignored —
and pass it with --lyrics — or pass the link to a lyrics page instead, and
the tool fetches the page, pulls out the lyrics and saves them as
lyrics/<page-name>.txt, where you can look them over and fix them. For each
song the tool:

  1. finds the song in the film, by matching the lyrics against what Whisper
     heard (or uses the time range you give, e.g. 31:24-33:25=gatos.txt)
  2. removes Whisper's lines from that stretch
  3. pins every word of your lyrics to the singing with forced alignment
  4. makes each lyric line its own subtitle, marked as a song

Lyrics files stay on your computer and are never part of the repo:
lyrics/ is in .gitignore.

    python3 subtitle.py film.mkv --lyrics lyrics/gatos.txt --lyrics lyrics/bella-notte.txt
    python3 subtitle.py film.mkv --lyrics 31:24-33:25=lyrics/gatos.txt
    python3 subtitle.py film.mkv --lyrics "https://…/a-dama-e-o-vagabundo-gatos-siameses"
"""
import difflib, html, os, re, unicodedata, urllib.request
from html.parser import HTMLParser

LYRICS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lyrics")


class _Blocks(HTMLParser):
    """Collects the text of each element, keeping <br> and block breaks as
    line breaks, so the lyrics come out one sung line per line."""
    SKIP = {"script", "style", "noscript", "head", "nav", "header", "footer",
            "aside", "form", "button", "svg", "iframe"}
    BREAK = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "pre", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.skip, self.blocks = [], 0, []
        # Genius marks its lyrics, split across several containers
        self.marked, self.depths, self.depth = [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag not in ("br", "img", "meta", "link", "input", "hr"):
            self.depth += 1
            if dict(attrs).get("data-lyrics-container") == "true":
                self.depths.append(self.depth)
                self.marked.append([])
        if tag == "br":
            if self.stack:
                self.stack[-1].append("\n")
            if self.depths:
                self.marked[-1].append("\n")
            return
        if tag in self.BREAK:
            self.stack.append([])

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag not in ("br", "img", "meta", "link", "input", "hr"):
            if self.depths and self.depth == self.depths[-1]:
                self.depths.pop()
            self.depth -= 1
        if tag in self.BREAK and tag != "br" and self.stack:
            text = "".join(self.stack.pop())
            self.blocks.append(text)
            if self.stack:                  # parents see their children too
                self.stack[-1].append("\n" + text + "\n")

    def handle_data(self, data):
        if not self.skip and self.stack:
            self.stack[-1].append(data)
        if self.depths and not self.skip:
            self.marked[-1].append(data)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def extract_lyrics(page):
    """The block of a page that looks most like lyrics: many short lines,
    few links' worth of words per line, nothing like a paragraph of prose."""
    p = _Blocks()
    p.feed(page)
    if p.marked:                            # a site that labels its lyrics
        lines = [l.strip() for block in p.marked
                 for l in "".join(block).splitlines() if l.strip()]
        if len(lines) >= 4:
            return [html.unescape(l) for l in lines]
    best, best_score = None, 0
    for block in p.blocks:
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        if len(lines) < 4:
            continue
        short = [l for l in lines if 2 <= len(l.split()) <= 14 and len(l) <= 90]
        # reward short sung lines, punish blocks padded with prose or menus
        score = len(short) - 2 * (len(lines) - len(short))
        if score > best_score:
            best, best_score = lines, score
    if not best:
        raise ValueError("couldn't find lyrics on that page — save them as a .txt instead")
    return [html.unescape(l) for l in best]


def fetch(url):
    """Download a lyrics page and save its lyrics as lyrics/<page-name>.txt."""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "pt-PT,pt;q=0.9,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        charset = r.headers.get_content_charset() or "utf-8"
        page = r.read().decode(charset, errors="replace")
    lines = extract_lyrics(page)
    name = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    name = re.sub(r"\.(html?|php|aspx?)$", "", name.lower())
    slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
    os.makedirs(LYRICS_DIR, exist_ok=True)
    path = os.path.join(LYRICS_DIR, (slug or "song") + ".txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print("      lyrics from the link saved to %s (%d lines) — check them there"
          % (os.path.relpath(path), len(lines)))
    return path


def parse_spec(spec):
    """'gatos.txt', a link, or '31:24-33:25=' before either
    -> (path, (a, z) or None). Links are fetched and saved first."""
    m = re.match(r"^([\d:.]+)-([\d:.]+)=(.+)$", spec)
    if m:
        src, rng = m.group(3), (clock(m.group(1)), clock(m.group(2)))
    else:
        src, rng = spec, None
    if re.match(r"^https?://", src):
        src = fetch(src)
    return src, rng


def clock(t):
    secs = 0.0
    for part in t.split(":"):
        secs = secs * 60 + float(part)
    return secs


def read_lines(path):
    lines = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or re.match(r"^[\[(].*[\])]$", line):   # [Refrão], (x2)
            continue
        lines.append(line)
    if not lines:
        raise ValueError("no lyrics in %s" % path)
    return lines


def norm(text):
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9 ]+", " ", text).split()


def locate(segments, lines, pad=1.0):
    """The run of consecutive segments that sounds most like the lyrics.

    Whisper mangles sung words, but enough of them survive for the song to
    stand out from the dialogue around it."""
    target = norm(" ".join(lines))
    words = [norm(s["text"]) for s in segments]
    best, best_score = None, 0.0
    for i in range(len(segments)):
        got = []
        for j in range(i, len(segments)):
            got += words[j]
            if len(got) > len(target) * 1.6:
                break
            if len(got) < len(target) * 0.4:
                continue
            sm = difflib.SequenceMatcher(None, target, got, autojunk=False)
            # matched words, in order, against the longer of the two
            score = sum(b.size for b in sm.get_matching_blocks()) / max(len(target), len(got))
            if score > best_score:
                best, best_score = (i, j), score
    if best is None or best_score < 0.2:
        return None, best_score
    i, j = best
    return (max(0.0, segments[i]["start"] - pad), segments[j]["end"] + pad), best_score


def align_lines(lines, a, z, audio, lang, model, meta):
    """Time each lyric line inside [a, z]; returns one segment per line."""
    import whisperx
    block = " ".join(lines)
    r = whisperx.align([{"start": a, "end": z, "text": block}], model, meta, audio,
                       "cpu", return_char_alignments=False)
    words = [w for s in r["segments"] for w in s.get("words", [])]
    tokens = block.split()
    if len(words) != len(tokens):
        # the aligner tokenised differently; fall back to spreading evenly
        words = [{"word": t} for t in tokens]
    # fill in words it could not place from their neighbours
    times = [(w.get("start"), w.get("end")) for w in words]
    for k, (s, e) in enumerate(times):
        if s is None:
            prev = next((times[m][1] for m in range(k - 1, -1, -1) if times[m][1] is not None), a)
            nxt = next((times[m][0] for m in range(k + 1, len(times)) if times[m][0] is not None), z)
            times[k] = (prev, max(prev + 0.1, min(nxt, prev + 0.6)))
    out, k = [], 0
    for line in lines:
        n = len(line.split())
        ws = [{"word": t, "start": times[k + m][0], "end": times[k + m][1]}
              for m, t in enumerate(line.split())]
        k += n
        out.append({"start": ws[0]["start"], "end": ws[-1]["end"], "text": line,
                    "words": ws, "avg_logprob": 0.0, "no_speech_prob": 0.0,
                    "lyrics": True})
    return out


def apply(segments, specs, audio, lang):
    """Swap Whisper's lines for the lyrics; returns (segments, song ranges)."""
    import whisperx
    model, meta = whisperx.load_align_model(language_code=lang, device="cpu")
    songs = []
    for spec in specs:
        path, rng = parse_spec(spec)
        lines = read_lines(path)
        if rng is None:
            rng, score = locate(segments, lines)
            if rng is None:
                print("      %s: could not find this song (best match %.0f%%) — "
                      "give its time, e.g. 31:24-33:25=%s" % (path, score * 100, path))
                continue
            print("      %s: found at %d:%02d–%d:%02d (%.0f%% match)" % (
                path, rng[0] // 60, rng[0] % 60, rng[1] // 60, rng[1] % 60, score * 100))
        a, z = rng
        new = align_lines(lines, a, z, audio, lang, model, meta)
        segments = [s for s in segments if s["end"] <= a or s["start"] >= z] + new
        segments.sort(key=lambda s: s["start"])
        songs.append((a, z))
    return segments, songs
