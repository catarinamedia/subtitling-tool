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

OTHER_DUB_MIN = 0.8     # how close a line from another dub's lyrics must be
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


def wikitext_lyrics(text):
    """Lyrics out of a wiki page's raw source (Fandom and other MediaWiki
    sites): templates, links, formatting and tags stripped; the largest run of
    short lines wins, as with web pages."""
    t = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    for _ in range(3):                                   # nested {{templates}}
        t = re.sub(r"\{\{[^{}]*\}\}", "", t)
    t = re.sub(r"\{\|.*?\|\}", "", t, flags=re.S)        # tables
    t = re.sub(r"\[\[(?:File|Ficheiro|Arquivo|Imagem|Image|Category|Categoria):[^\]]*\]\]", "", t, flags=re.I)
    t = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"\[https?://\S+ ([^\]]*)\]", r"\1", t)
    t = re.sub(r"'{2,}", "", t)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    blocks, cur = [], []
    for line in t.splitlines():
        line = html.unescape(line).strip()
        if not line or re.match(r"^=+.*=+$", line) or line.startswith(("*", "#", "|", "!")):
            if cur:
                blocks.append(cur)
            cur = []
            continue
        cur.append(line)
    if cur:
        blocks.append(cur)
    best, best_score = None, 0
    for lines in blocks:
        short = [l for l in lines if 1 <= len(l.split()) <= 14 and len(l) <= 90]
        score = len(short) - 2 * (len(lines) - len(short))
        if score > best_score and len(lines) >= 4:
            best, best_score = lines, score
    if not best:
        raise ValueError("no lyrics found in the wiki page")
    return best


def download(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "pt-PT,pt;q=0.9,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        charset = r.headers.get_content_charset() or "utf-8"
        return r.read().decode(charset, errors="replace")


def fetch(url):
    """Download a lyrics page and save its lyrics as lyrics/<page-name>.txt.
    Returns None, with a note, if the page can't be had."""
    try:
        lines = extract_lyrics(download(url))
    except Exception as e:
        lines = None
        first = e
        # Wikis (Fandom and the like) often refuse scripts on their pages but
        # serve the page's raw source: /wiki/Title -> /index.php?title=Title&action=raw
        m = re.match(r"^(https?://[^/]+(?:/[a-z]{2}(?:-[a-z]{2})?)?)/wiki/([^?#]+)", url)
        if m:
            try:
                raw = "%s/index.php?title=%s&action=raw" % (m.group(1), m.group(2))
                lines = wikitext_lyrics(download(raw))
            except Exception:
                pass
        if lines is None:
            print("      couldn't get lyrics from %s (%s) — skipping this song. "
                  "Copy the lyrics into a .txt file in lyrics/ and pass that instead."
                  % (url, first))
            return None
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
        src = fetch(src)                    # None if the page couldn't be had
    return src, rng


def clock(t):
    secs = 0.0
    for part in t.split(":"):
        secs = secs * 60 + float(part)
    return secs


CLUTTER = re.compile(r"^(you might also like|\d*\s*embed|\d+\s*contributors?.*|"
                     r"translations?|.*lyrics$|see .* live|get tickets.*)$", re.I)


def read_lines(path):
    lines = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        # a lyrics site's page title glued onto the first line: "Song LyricsPois…"
        line = re.sub(r"^.*?Lyrics(?=[A-ZÀ-Ý¿¡])", "", line)
        line = re.sub(r"\d*Embed$", "", line).strip()
        if (not line or re.match(r"^[\[(].*[\])]$", line)     # [Refrão], (x2)
                or CLUTTER.match(line)):
            continue
        lines.append(line)
    if not lines:
        raise ValueError("no lyrics in %s" % path)
    return lines


def norm(text):
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9 ]+", " ", text).split()


def locate(segments, lines, pad=0.5):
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


def similarity(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return 2 * sum(m.size for m in sm.get_matching_blocks()) / (len(a) + len(b))


def correct(segments, lines, rng, min_score=0.5):
    """Match lyric lines to what Whisper heard, one segment at a time.

    Films often sing a shorter version than the full lyrics, so lyrics are
    never stretched over a stretch of film: each Whisper segment inside the
    song's range is compared with one to three consecutive lyric lines, and
    replaced only when it clearly is them. Lines the film doesn't sing are
    skipped; anything that isn't a match — dialogue — is left alone."""
    a, z = rng
    used, out, replaced = set(), [], 0
    pos = 0
    for s in segments:
        if s["end"] <= a or s["start"] >= z or s.get("lyrics"):
            out.append(s)
            continue
        best, best_score = None, min_score
        # look ahead from where the song has got to, then anywhere (choruses)
        order = list(range(pos, min(pos + 10, len(lines)))) + list(range(len(lines)))
        for i in order:
            for n in (1, 2, 3):
                if i + n > len(lines):
                    break
                cand = lines[i:i + n]
                sc = similarity(s["text"], " ".join(cand))
                if sc > best_score + 0.02:
                    best, best_score = (i, n), sc
        if best is None:
            out.append(s)
            continue
        i, n = best
        pos = i + n
        replaced += 1
        out.append({**s, "text": " ".join(lines[i:i + n]), "lyric_lines": lines[i:i + n],
                    "lyrics": True})
    return out, replaced


def apply(segments, specs, audio, lang, min_score=0.5):
    """Correct Whisper's song lines with the lyrics; returns (segments, ranges)."""
    import whisperx
    model, meta = whisperx.load_align_model(language_code=lang, device="cpu")
    songs = []
    for spec in specs:
        need = min_score
        if spec.startswith("other-dub:"):    # another dub's lyrics: near-identical only
            spec, need = spec[len("other-dub:"):], max(min_score, OTHER_DUB_MIN)
        path, rng = parse_spec(spec)
        given = rng is not None
        if path is None:
            continue
        try:
            lines = read_lines(path)
        except (OSError, ValueError) as e:
            print("      skipping %s: %s" % (path, e))
            continue
        if rng is None:
            rng, score = locate(segments, lines)
            if rng is None:
                print("      %s: could not find this song (best match %.0f%%) — "
                      "give its time, e.g. 31:24-33:25=%s" % (path, score * 100, path))
                continue
        if given:
            # You said exactly where the song is: the lyrics fill that range,
            # timed to the singing, replacing whatever Whisper made of it — the
            # way to cover a choir nobody transcribed, or lines Whisper missed.
            # Edit the lyrics file to match what the film actually sings.
            new = align_lines(lines, rng[0], rng[1], audio, lang, model, meta)
            for t in new:
                t["timed"] = True
            kept = [sg for sg in segments if sg["end"] <= rng[0] or sg["start"] >= rng[1]]
            segments = sorted(kept + new, key=lambda x: x["start"])
            print("      %s: %d line(s) placed in %d:%02d–%d:%02d" % (
                path, len(new), rng[0] // 60, rng[0] % 60, rng[1] // 60, rng[1] % 60))
            songs.append(rng)
            continue
        segments, n = correct(segments, lines, rng, need)
        # time each corrected line to the singing inside Whisper's own span
        timed = []
        for sg in segments:
            if sg.get("lyric_lines") and not sg.get("timed"):
                for t in align_lines(sg["lyric_lines"], sg["start"], sg["end"],
                                     audio, lang, model, meta):
                    t["timed"] = True
                    t["lyric_lines"] = [t["text"]]
                    timed.append(t)
            else:
                timed.append(sg)
        segments = timed
        hit = [s for s in segments if s.get("lyric_lines") and rng[0] <= s["start"] < rng[1]]
        if not hit:
            print("      %s: nothing matched closely enough — left as Whisper heard it "
                  "(these may be another dub's lyrics)" % path)
            continue
        a, z = hit[0]["start"], hit[-1]["end"]
        print("      %s: %d sung line(s) corrected, %d:%02d–%d:%02d" % (
            path, n, a // 60, a % 60, z // 60, z % 60))
        songs.append((a, z + 0.5))
    return segments, songs
