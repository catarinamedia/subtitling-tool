#!/usr/bin/env python3
"""Transcribe a film into subtitle-sized cues with real timings.

This replaces "run Whisper, then fix what it got wrong" with a pipeline that
avoids most of the damage in the first place:

  1. audio      the chosen audio track (a download often carries several dubs)
                is pulled out with ffmpeg as 16 kHz mono
  2. vocals     optional (--isolate-vocals): Demucs separates the voices from
                the music, so Whisper hears dialogue instead of an orchestra.
                This is also how songs are found (see songs.txt below)
  3. speech     Silero VAD maps where someone is actually talking
  4. words      Whisper large-v3 transcribes — mlx-whisper on Apple Silicon
                (runs on the Mac's GPU), faster-whisper everywhere else
  5. alignment  WhisperX forced alignment with a Portuguese wav2vec2 model
                places every word to within a few hundredths of a second
  6. cues       words are cut into subtitles at sentence ends, commas and
                pauses — never longer than two 42-character lines or 6 seconds

Anything Whisper wrote where VAD heard no speech is thrown away; that is where
invented lines come from.

Writes into OUTDIR:
  raw.srt          subtitles, one cue per readable line, word-accurate timings
  word_times.json  segment timings (the format apply_times.py reads)
  review.txt       the lines Whisper was least sure of, worst first
  songs.txt        songs located from --lyrics (and by ear with --detect-songs)

    python3 transcribe.py FILM [-o OUTDIR] [--track N] [--isolate-vocals]
    python3 transcribe.py FILM --list-tracks
"""
import argparse, json, os, platform, re, shutil, subprocess, sys

SR = 16000
MAX_CHARS = 84          # two lines of 42
MAX_DUR = 6.0
PAUSE = 0.6             # a silence this long always ends a cue
MIN_SPEECH_OVERLAP = 0.25
ABBREV = re.compile(r"^(Dr|Dra|Sr|Sra|Srs|Mr|Mrs|Ms|St|D)\.$")   # not sentence ends

# Whisper continues in the register of its prompt. A prompt written in European
# Portuguese — with its spellings and its "tu" and "vocês" — pulls the
# transcription toward Portugal and away from Brazil before fix_pt.py has to.
PROMPT_PT = ("Olá. Estás bem? Vamos apanhar o comboio, depois tomamos o "
             "pequeno-almoço. Que génio! Ele está a falar com a equipa.")

MLX_MODELS = {
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
}


# ---------------------------------------------------------------- audio

def ffprobe_tracks(film):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=index:stream_tags=language,title",
         "-of", "json", film], capture_output=True, text=True, check=True).stdout
    return json.loads(out).get("streams", [])


def list_tracks(film):
    tracks = ffprobe_tracks(film)
    if not tracks:
        sys.exit("no audio tracks in %s" % film)
    for n, t in enumerate(tracks):
        tags = t.get("tags", {})
        print("  --track %d   %-5s %s" % (n, tags.get("language", "?"),
                                          tags.get("title", "")))


def extract_audio(film, track, dst, hq=False):
    """16 kHz mono for Whisper; full-quality stereo (hq) for Demucs, which
    separates far better when it hears the original mix."""
    fmt = ["-ac", "2", "-ar", "44100"] if hq else ["-ac", "1", "-ar", str(SR)]
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", film,
                    "-map", "0:a:%d" % track, *fmt, dst], check=True)


def isolate_vocals(wav, workdir, chunk=300):
    """Split voices from music with Demucs; returns (vocals, music) paths.

    A whole film at once needs more memory than most machines have, so the
    audio is separated in chunks of `chunk` seconds and stitched back."""
    done = [os.path.join(workdir, k + ".wav") for k in ("vocals", "no_vocals")]
    if all(os.path.exists(d) for d in done):
        return done[0], done[1]             # separated on an earlier run
    parts = os.path.join(workdir, "parts")
    os.makedirs(parts, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", wav, "-f", "segment",
                    "-segment_time", str(chunk), "-c", "copy",
                    os.path.join(parts, "p%03d.wav")], check=True)
    names = sorted(f for f in os.listdir(parts) if re.match(r"p\d{3}\.wav$", f))
    for n, name in enumerate(names, 1):
        stem = os.path.join(workdir, "htdemucs", name[:-4])
        if os.path.exists(os.path.join(stem, "no_vocals.wav")):
            continue                        # resumable after an interruption
        print("      chunk %d/%d" % (n, len(names)), flush=True)
        subprocess.run([sys.executable, "-m", "demucs.separate", "-n", "htdemucs",
                        "--two-stems", "vocals", "-o", workdir,
                        os.path.join(parts, name)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out = []
    for kind in ("vocals", "no_vocals"):
        lst = os.path.join(workdir, kind + ".txt")
        with open(lst, "w") as fh:
            for name in names:
                fh.write("file '%s'\n" % os.path.abspath(
                    os.path.join(workdir, "htdemucs", name[:-4], kind + ".wav")))
        dst = os.path.join(workdir, kind + ".wav")
        # back to 16 kHz mono for everything downstream
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                        "-i", lst, "-ac", "1", "-ar", str(SR), dst], check=True)
        out.append(dst)
    return out[0], out[1]


def load(path):
    import whisperx
    return whisperx.load_audio(path)        # float32 numpy, 16 kHz mono


# ---------------------------------------------------------------- speech map

def speech_regions(audio):
    import torch
    from silero_vad import load_silero_vad, get_speech_timestamps
    model = load_silero_vad()
    ts = get_speech_timestamps(torch.from_numpy(audio), model, sampling_rate=SR,
                               min_silence_duration_ms=200, speech_pad_ms=150,
                               return_seconds=True)
    return [(t["start"], t["end"]) for t in ts]


def speech_windows(regions, total, target=600.0):
    """Cut the film into windows of about `target` seconds, each ending in a
    pause, so a whole film never has to sit in Whisper's memory at once and
    no line is cut in half."""
    if not regions:
        return [(0.0, total)]
    windows, start = [], 0.0
    for (s0, e0), (s1, _) in zip(regions, regions[1:] + [(total, total)]):
        if e0 - start >= target:
            cut = (e0 + s1) / 2             # middle of the silence after this
            windows.append((start, cut))
            start = cut
    windows.append((start, total))
    return windows


def overlap(a, z, regions):
    got = sum(max(0.0, min(z, e) - max(a, s)) for s, e in regions)
    return got / max(z - a, 1e-6)


def find_songs(regions, music, min_len=12.0):
    """Voice over sustained loud music is singing, more often than not."""
    import numpy as np
    hop = SR // 2                                   # half-second frames
    frames = len(music) // hop
    rms = np.array([np.sqrt(np.mean(music[i * hop:(i + 1) * hop] ** 2))
                    for i in range(frames)])
    loud = rms > np.percentile(rms, 80)          # relative: mixes vary a lot
    songs, start = [], None
    for i in range(frames + 1):
        t = i * 0.5
        voiced = i < frames and loud[i] and overlap(t, t + 0.5, regions) > 0.5
        # tolerate short breaths between sung lines
        if voiced and start is None:
            start, last = t, t
        elif voiced:
            last = t
        elif start is not None and t - last > 3.0:
            if last - start >= min_len:
                songs.append((start, last + 0.5))
            start = None
    return songs


# ---------------------------------------------------------------- whisper

def transcribe_mlx(audio, lang, model, prompt):
    import mlx_whisper
    r = mlx_whisper.transcribe(
        audio, path_or_hf_repo=MLX_MODELS.get(model, model), language=lang,
        initial_prompt=prompt, condition_on_previous_text=False,
        word_timestamps=True, hallucination_silence_threshold=2.0, verbose=False)
    return [{"start": s["start"], "end": s["end"], "text": s["text"].strip(),
             "avg_logprob": s.get("avg_logprob"),
             "no_speech_prob": s.get("no_speech_prob")} for s in r["segments"]]


def transcribe_faster(audio, lang, model, prompt):
    from faster_whisper import WhisperModel
    import torch
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    m = WhisperModel(model, device=dev,
                     compute_type="float16" if dev == "cuda" else "int8")
    segs, _ = m.transcribe(audio, language=lang, initial_prompt=prompt,
                           condition_on_previous_text=False, vad_filter=True,
                           word_timestamps=True,
                           hallucination_silence_threshold=2.0)
    return [{"start": s.start, "end": s.end, "text": s.text.strip(),
             "avg_logprob": s.avg_logprob, "no_speech_prob": s.no_speech_prob}
            for s in segs]


def pick_backend(name):
    if name != "auto":
        return name
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        return "mlx"
    return "faster"


def align_each(segments, audio, lang):
    """align(), one result per input line, in order."""
    out = align(segments, audio, lang)
    by = {(round(a["start"], 2), a["text"]): a for a in out}
    return [by.get((round(s["start"], 2), s["text"])) for s in segments]


def align(segments, audio, lang):
    import nltk, whisperx
    try:                                    # WhisperX's sentence splitter
        nltk.data.find("tokenizers/punkt_tab")
    except LookupError:
        nltk.download("punkt_tab", quiet=True)
    model, meta = whisperx.load_align_model(language_code=lang, device="cpu")
    # One segment at a time: WhisperX re-splits what it is given into
    # sentences, and keeping our segments intact keeps Whisper's confidence
    # attached to the right words.
    out = []
    for s in segments:
        r = whisperx.align([{"start": s["start"], "end": s["end"], "text": s["text"]}],
                           model, meta, audio, "cpu", return_char_alignments=False)
        words = [w for sub in r["segments"] for w in sub.get("words", [])]
        if not any(w.get("start") is not None for w in words):
            # The aligner gave up (often on singing): spread the words evenly
            # over Whisper's own span rather than lose the line.
            toks = s["text"].split()
            step = (s["end"] - s["start"]) / max(len(toks), 1)
            words = [{"word": t, "start": s["start"] + i * step,
                      "end": s["start"] + (i + 1) * step} for i, t in enumerate(toks)]
        out.append({"start": s["start"], "end": s["end"], "text": s["text"],
                    "words": words, "avg_logprob": s["avg_logprob"],
                    "no_speech_prob": s["no_speech_prob"]})
    return out


# ---------------------------------------------------------------- cues

def words_of(segments):
    """Flatten to timed words. Words the aligner could not place (numbers,
    symbols) borrow the timing of their neighbours."""
    words = []
    for si, s in enumerate(segments):
        ws = s.get("words") or []
        for w in ws:
            words.append({"w": w["word"], "a": w.get("start"), "z": w.get("end"),
                          "seg": si, "lyr": bool(s.get("lyrics"))})
    # The aligner sometimes stretches a word over the silence before or after
    # it ("Oh," lasting three seconds), which puts a subtitle up long before
    # anyone speaks. No spoken word lasts that long: keep its end, which the
    # aligner gets right, and pull its start in (or, for the last word of a
    # line, pull its end back). Sung words are left alone.
    for k, w in enumerate(words):
        if w["a"] is None or w["z"] is None or w["lyr"]:
            continue
        cap = min(1.2, 0.25 + 0.09 * len(w["w"]))
        if w["z"] - w["a"] > cap:
            last = k + 1 == len(words) or words[k + 1]["seg"] != w["seg"]
            # the first word of a line, or of a sentence inside one
            first = (k == 0 or words[k - 1]["seg"] != w["seg"]
                     or re.search(r"[.!?…]$", words[k - 1]["w"] or ""))
            if first:
                w["a"] = w["z"] - cap
            elif last:
                w["z"] = w["a"] + cap
            # a long word mid-line is usually a pause after it: leave it
    # A first word stranded far ahead of the rest of its line ("Isso" two
    # seconds before "mesmo") was placed in the silence by mistake: bring it
    # up against the word that follows.
    for k in range(len(words) - 1):
        w, nx = words[k], words[k + 1]
        first = k == 0 or words[k - 1]["seg"] != w["seg"]
        if (first and not w["lyr"] and nx["seg"] == w["seg"]
                and not re.search(r"[.!?…,;:]$", w["w"])   # "Depressa!" stands alone
                and None not in
                (w["a"], w["z"], nx["a"]) and nx["a"] - w["z"] > 1.2):
            cap = min(0.6, 0.15 + 0.07 * len(w["w"]))
            w["z"] = nx["a"] - 0.05
            w["a"] = w["z"] - cap
    for i, w in enumerate(words):
        if w["a"] is None:
            prev = next((words[j]["z"] for j in range(i - 1, -1, -1)
                         if words[j]["z"] is not None), 0.0)
            w["a"] = prev
        if w["z"] is None:
            nxt = next((words[j]["a"] for j in range(i + 1, len(words))
                        if words[j]["a"] is not None), w["a"] + 0.3)
            w["z"] = max(w["a"] + 0.1, min(nxt, w["a"] + 0.6))
    return words


def build_cues(words):
    cues, cur = [], []

    def flush():
        if cur:
            cues.append({"start": cur[0]["a"], "end": cur[-1]["z"],
                         "text": " ".join(w["w"] for w in cur).strip(),
                         "segs": sorted({w["seg"] for w in cur}),
                         "lyr": any(w["lyr"] for w in cur)})
            cur.clear()

    for i, w in enumerate(words):
        # Whisper ends a segment where a line ends, punctuated or not;
        # running two segments into one cue glues separate lines together.
        if cur and w["seg"] != cur[-1]["seg"] and not ABBREV.match(cur[-1]["w"]):
            flush()
        if cur:
            text = " ".join(x["w"] for x in cur + [w])
            gap = w["a"] - cur[-1]["z"]
            lyric = w["lyr"] and cur[-1]["lyr"]   # a sung line stays whole
            if (len(text) > MAX_CHARS
                    or (not lyric and (gap >= PAUSE or w["z"] - cur[0]["a"] > MAX_DUR))):
                # prefer to break after the last comma in what we have
                cut = next((k for k in range(len(cur) - 1, 0, -1)
                            if re.search(r"[,;:]$", cur[k]["w"])), None)
                if cut is not None and gap < PAUSE and len(text) > MAX_CHARS:
                    rest = cur[cut + 1:]
                    del cur[cut + 1:]
                    flush()
                    cur.extend(rest)
                else:
                    flush()
        cur.append(w)
        # a sentence end closes the cue once it is a reasonable size
        # …or, however short, when the speaker pauses after it ("Depressa! |
        # Nem mais um pio!"), so lines appear the way they're said
        nxt = words[i + 1] if i + 1 < len(words) else None
        paused = nxt is not None and nxt["a"] is not None and nxt["a"] - w["z"] >= 0.35
        # A question ends its subtitle too: the answer is often someone else's
        # ("Você gosta?" | "Muito.")
        if (not w["lyr"] and re.search(r"[.!?…]$", w["w"]) and not ABBREV.match(w["w"])
                and (len(" ".join(x["w"] for x in cur)) > 20 or paused
                     or w["w"].endswith("?"))):
            flush()
    flush()

    # A pause mid-sentence can strand a fragment ("Para a" | "cama!"). Join a
    # cue that stops without punctuation to a next one carrying on in lower
    # case, when they fit together and follow closely.
    merged = []
    for c in cues:
        p = merged[-1] if merged else None
        if (p and not p["lyr"] and not c["lyr"]     # a lyric line stays a line
                and (not re.search(r"[.!?…,;:]$", p["text"])
                   or (p["text"].endswith(",") and len(p["text"]) <= 15))
                and re.match(r"[a-zà-ú]", c["text"])
                and c["start"] - p["end"] < 2.0
                and len(p["text"]) + 1 + len(c["text"]) <= MAX_CHARS
                and c["end"] - p["start"] <= MAX_DUR + 1.5):
            p["text"] += " " + c["text"]
            p["end"] = c["end"]
            p["segs"] = sorted(set(p["segs"]) | set(c["segs"]))
        else:
            merged.append(c)
    return merged


def snap_starts(cues, regions):
    """Start each subtitle where the voice actually starts.

    The aligner can put a line's first word in the silence before it, or on
    the tail of the previous line's speech. The voice detector knows better:
    if a subtitle begins in silence, or on speech that began before it and
    is followed by a clear gap, it moves to the next stretch of speech."""
    moved = 0
    for c in cues:
        if c.get("lyr"):
            continue
        regs = [r for r in regions if r[1] > c["start"] and r[0] < c["end"]]
        if not regs:
            continue
        a = c["start"]
        first = regs[0]
        if first[0] > a + 0.25:                       # starts in silence
            new = first[0] - 0.05
        elif (len(regs) > 1 and first[0] < a - 0.1    # tail of the line before
              and first[1] - a < 0.8 and regs[1][0] - first[1] > 0.8):
            new = regs[1][0] - 0.05
        else:
            continue
        if new < c["end"] - 0.3:
            c["start"] = new
            moved += 1
    # …and end where it ends: a capped last word must not cut a line short
    # while the voice carries on ("…já lhe disse!")
    for i, c in enumerate(cues):
        if c.get("lyr"):
            continue
        nxt = cues[i + 1]["start"] if i + 1 < len(cues) else c["end"] + 10
        for r in regions:
            if r[0] < c["end"] < r[1] and r[1] <= nxt - 0.1 and r[1] - c["end"] < 3.0:
                c["end"] = r[1]
                break
    return moved


def write_srt(cues, path):
    def t(x):
        x = max(0.0, x)
        h, rem = divmod(x, 3600)
        m, s = divmod(rem, 60)
        return "%02d:%02d:%02d,%03d" % (h, m, int(s), round((s - int(s)) * 1000) % 1000)
    with open(path, "w", encoding="utf-8") as fh:
        for n, c in enumerate(cues, 1):
            fh.write("%d\n%s --> %s\n%s\n\n" % (n, t(c["start"]), t(c["end"]), c["text"]))


def write_review(cues, segments, path, n=60):
    ranked = []
    for c in cues:
        lp = [segments[i].get("avg_logprob") for i in c["segs"]]
        lp = [x for x in lp if x is not None]
        if lp:
            ranked.append((min(lp), c))
    ranked.sort(key=lambda x: x[0])
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("Lines Whisper was least sure of, worst first. Listen to these.\n\n")
        for lp, c in ranked[:n]:
            m, s = divmod(c["start"], 60)
            fh.write("%3d:%05.2f  (%.2f)  %s\n" % (m, s, lp, c["text"]))


# ---------------------------------------------------------------- main

def run(film, outdir, track=0, lang="pt", model="large-v3", backend="auto",
        vocals=False, prompt=None, keep_all=False, lyrics=None, detect_songs=False,
        lyrics_min=0.5):
    os.makedirs(outdir, exist_ok=True)
    work = os.path.join(outdir, "work")
    os.makedirs(work, exist_ok=True)

    wav = os.path.join(work, "audio.wav")
    print("  1/6 extracting audio track %d…" % track)
    extract_audio(film, track, wav)

    listen, music = wav, None
    if vocals:
        print("  2/6 separating voices from music (Demucs — the slow part)…")
        hq = os.path.join(work, "audio_hq.wav")
        extract_audio(film, track, hq, hq=True)
        listen, music = isolate_vocals(hq, work)
    else:
        print("  2/6 vocal isolation skipped (add --isolate-vocals for musicals)")

    audio = load(listen)
    print("  3/6 mapping where people speak…")
    regions = speech_regions(audio)

    backend = pick_backend(backend)
    print("  4/6 transcribing with %s via %s…" % (model, backend))
    if prompt is None and lang == "pt":
        prompt = PROMPT_PT
    fn = transcribe_mlx if backend == "mlx" else transcribe_faster
    segs = []
    windows = speech_windows(regions, len(audio) / SR)
    cache = os.path.join(work, "segments")
    os.makedirs(cache, exist_ok=True)
    def window(a, z, name):
        done = os.path.join(cache, "%s_%s.json" % (name, model))
        if os.path.exists(done):            # resumable after an interruption
            return json.load(open(done, encoding="utf-8"))
        # Halves already on disk mean this window ran out of memory before.
        split_before = any(f.startswith(name) and f[len(name)] in "ab"
                           for f in os.listdir(cache))
        if not split_before:
            # Each window runs in a fresh process: Whisper's memory grows over
            # a long run, and a film's worth of it can exceed a laptop's.
            print("      window %s  (%d:%02d–%d:%02d)" % (
                name, a // 60, a % 60, z // 60, z % 60), flush=True)
            r = subprocess.run([sys.executable, os.path.abspath(__file__), "--_window",
                                listen, str(a), str(z), backend, model, lang,
                                prompt or "", done])
            if r.returncode == 0:
                return json.load(open(done, encoding="utf-8"))
        if z - a < 90:
            raise RuntimeError("transcription keeps failing at %d:%02d" % (a // 60, a % 60))
        # Out of memory, usually in a song: halve the window, cut at a pause.
        mid = (a + z) / 2
        pauses = [(e + s1) / 2 for (_, e), (s1, _) in zip(regions, regions[1:])
                  if a + 30 < (e + s1) / 2 < z - 30]
        if pauses:
            mid = min(pauses, key=lambda t: abs(t - mid))
        if not split_before:
            print("      …too much for one go, splitting at %d:%02d" % (mid // 60, mid % 60))
        return window(a, mid, name + "a") + window(mid, z, name + "b")

    for n, (a, z) in enumerate(windows, 1):
        segs += window(a, z, "%03d" % n)

    before = len(segs)
    if not keep_all:
        # Keep a line if real speech happens inside its span. Judged by the
        # share alone, a short line Whisper stretched over a long silence
        # ("Vá, Dama, vem cá" across 13 seconds) looked invented.
        segs = [s for s in segs
                if overlap(s["start"], s["end"], regions) >= MIN_SPEECH_OVERLAP
                or overlap(s["start"], s["end"], regions) * (s["end"] - s["start"]) >= 0.4]
    print("      %d segments, %d dropped as spoken over silence or music"
          % (len(segs), before - len(segs)))

    print("  5/6 aligning every word to the audio…")
    # Alignment is the slow step, so every aligned line is cached by its
    # Whisper timing and text: a rerun only aligns lines it hasn't seen.
    aligned = os.path.join(work, "aligned_%s.json" % model)
    key = lambda s: "%.2f|%.2f|%s" % (s["start"], s["end"], s["text"].strip())
    cache = {}
    if os.path.exists(aligned):
        old = json.load(open(aligned, encoding="utf-8"))
        cache = old if isinstance(old, dict) else {key(s): s for s in old}
    todo = [s for s in segs if key(s) not in cache]
    if todo:
        print("      %d line(s) to align" % len(todo))
        for s, a in zip(todo, align_each(todo, audio, lang)):
            cache[key(s)] = a
        with open(aligned, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False)
    segs = [cache[key(s)] for s in segs if cache.get(key(s))]

    lyric_songs = []
    if lyrics:
        print("      swapping in lyrics…")
        import lyrics as lyr
        segs, lyric_songs = lyr.apply(segs, lyrics, audio, lang, lyrics_min)

    print("  6/6 cutting into subtitles…")
    cues = build_cues(words_of(segs))
    n = snap_starts(cues, regions)
    if n:
        print("      %d subtitle start(s) moved to where the voice begins" % n)
    write_srt(cues, os.path.join(outdir, "raw.srt"))

    times = []
    for s in segs:
        ws = [w for w in s.get("words") or [] if w.get("start") is not None]
        if ws:
            times.append({"start": ws[0]["start"], "end": ws[-1]["end"],
                          "text": s["text"].strip(),
                          "avg_logprob": s.get("avg_logprob"),
                          "no_speech_prob": s.get("no_speech_prob")})
    with open(os.path.join(outdir, "word_times.json"), "w", encoding="utf-8") as fh:
        json.dump(times, fh, ensure_ascii=False)

    write_review(cues, segs, os.path.join(outdir, "review.txt"))

    songs = []
    if music and detect_songs:
        songs = find_songs(regions, load(music))
    # a song you gave lyrics for is a song, whatever the detector thought
    songs = sorted(set(songs) | set(lyric_songs))
    with open(os.path.join(outdir, "songs.txt"), "w") as fh:
        fh.write("")                        # nothing stale from an earlier run
    if songs or lyric_songs:
        spec = ",".join("%d-%d" % (a, b) for a, b in songs)
        with open(os.path.join(outdir, "songs.txt"), "w") as fh:
            fh.write(spec + "\n")
        print("      %d song(s) found: %s" % (len(songs), spec or "none"))

    print("  %d subtitles -> %s" % (len(cues), os.path.join(outdir, "raw.srt")))
    return {"srt": os.path.join(outdir, "raw.srt"), "songs": songs,
            "times": os.path.join(outdir, "word_times.json")}


def window_worker(path, a, z, backend, model, lang, prompt, out):
    """Transcribe one stretch of the audio and write its segments as JSON."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(a), "-t", str(z - a),
                          "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, dtype=np.float32).copy()
    fn = transcribe_mlx if backend == "mlx" else transcribe_faster
    part = fn(audio, lang, model, prompt or None)
    for s in part:
        s["start"] += a
        s["end"] += a
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(part, fh, ensure_ascii=False)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--_window":
        _, _, path, a, z, backend, model, lang, prompt, out = sys.argv
        window_worker(path, float(a), float(z), backend, model, lang, prompt, out)
        return
    p = argparse.ArgumentParser(
        description="Transcribe a film into timed, subtitle-sized cues.")
    p.add_argument("film")
    p.add_argument("-o", "--out", default="subs", help="output folder (default: subs)")
    p.add_argument("--list-tracks", action="store_true",
                   help="show the film's audio tracks and stop")
    p.add_argument("--track", type=int, default=0,
                   help="which audio track to use, from --list-tracks (default: 0)")
    p.add_argument("--lang", default="pt", help="spoken language (default: pt)")
    p.add_argument("--model", default="large-v3",
                   help="large-v3 (best) or large-v3-turbo (much faster)")
    p.add_argument("--backend", default="auto", choices=["auto", "mlx", "faster"])
    p.add_argument("--isolate-vocals", action="store_true",
                   help="separate voices from music first; recommended for musicals")
    p.add_argument("--prompt", help="override the European Portuguese prompt")
    p.add_argument("--keep-all", action="store_true",
                   help="keep segments VAD heard no speech in")
    p.add_argument("--lyrics-min", type=float, default=0.5,
                   help="how closely a sung line must match the lyrics to be replaced, "
                        "0-1 (default 0.5; use 0.75+ for lyrics from another dub)")
    p.add_argument("--lyrics-other-dub", action="append", default=[],
                   help="lyrics from a different dub (e.g. Brazilian): only lines "
                        "sung near-identically in this one are used; repeatable")
    p.add_argument("--detect-songs", action="store_true",
                   help="guess song ranges from voice over loud music (unreliable: "
                        "busy scenes look like songs); --songs is better")
    p.add_argument("--lyrics", action="append",
                   help="a song's lyrics as a text file, one line per sung line; "
                        "optionally with its time: 31:24-33:25=file.txt (repeatable)")
    a = p.parse_args()

    if not os.path.exists(a.film):
        sys.exit("no such file: %s" % a.film)
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found — on a Mac: brew install ffmpeg")
    if a.list_tracks:
        list_tracks(a.film)
        return
    specs = (a.lyrics or []) + ["other-dub:" + x for x in a.lyrics_other_dub]
    run(a.film, a.out, a.track, a.lang, a.model, a.backend,
        a.isolate_vocals, a.prompt, a.keep_all, specs or None, a.detect_songs,
        a.lyrics_min)


if __name__ == "__main__":
    main()
