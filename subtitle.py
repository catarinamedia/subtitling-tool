#!/usr/bin/env python3
"""Film in, finished European Portuguese subtitles out — the whole pipeline.

    python3 subtitle.py FILM [--track N] [--isolate-vocals] [--fixes films/x.tsv]

Runs, in order:
  transcribe.py     audio -> timed, subtitle-sized cues (Whisper + WhisperX)
  format_srt.py     line wrapping, songs marked ♪, speaker dashes
  fix_pt.py         Brazilian -> European spelling, invented lines removed
  check_grammar.py  mechanical grammar fixes; the rest listed for a person
  fix_timing.py     time on screen: never before the words end, long enough
                    to read, held to shot changes

Everything lands in a folder beside the film (FILM-subs/), and the finished
file is also written as FILM.pt.srt next to the film, which VLC, IINA and
most players pick up automatically.

Songs you have the lyrics for: save each as a text file (one sung line per
line) and add --lyrics lyrics/song.txt — see lyrics.py.

Re-running with --skip-transcribe reuses the transcription and only redoes the
cheap clean-up steps — handy after adding words to data/br_to_pt.tsv or a
film's fixes file.
"""
import argparse, os, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def detect_shots(film, dst):
    """Shot changes from the picture, for timing subtitles to cuts. Cached."""
    if os.path.exists(dst):
        return dst
    has_video = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
         "stream=index", "-of", "csv=p=0", film],
        capture_output=True, text=True).stdout.strip()
    if not has_video:
        return None
    print("  finding shot changes…")
    log = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-i", film, "-map", "0:v:0",
         "-vf", "scale=180:-2,select=gt(scene\\,0.30),showinfo", "-an", "-f", "null", "-"],
        capture_output=True, text=True).stderr
    import re
    times = re.findall(r"pts_time:([0-9.]+)", log)
    with open(dst, "w") as fh:
        fh.write("\n".join(times) + "\n")
    print("  %d shot changes" % len(times))
    return dst


def step(script, *args):
    subprocess.run([sys.executable, os.path.join(HERE, script), *args], check=True)


def main():
    p = argparse.ArgumentParser(description="Subtitle a film from its own audio.")
    p.add_argument("film")
    p.add_argument("-o", "--out", help="working folder (default: FILM-subs beside the film)")
    p.add_argument("--track", type=int, default=0, help="audio track (see transcribe.py --list-tracks)")
    p.add_argument("--model", default="large-v3", help="large-v3 or large-v3-turbo")
    p.add_argument("--isolate-vocals", action="store_true",
                   help="separate voices from music first; recommended for musicals")
    p.add_argument("--lyrics-min", type=float, default=0.5,
                   help="how closely a sung line must match to be replaced, 0-1 "
                        "(default 0.5; 0.75+ for lyrics from another dub, e.g. Brazilian)")
    p.add_argument("--lyrics-other-dub", action="append", default=[],
                   help="lyrics from a different dub (e.g. Brazilian): only lines "
                        "sung near-identically in this one are used; repeatable")
    p.add_argument("--detect-songs", action="store_true",
                   help="guess song ranges by ear (unreliable; prefer --songs/--lyrics)")
    p.add_argument("--songs", help="sung second ranges, e.g. 90-140,600-700 (overrides detection)")
    p.add_argument("--fixes", help="this film's own fixes, e.g. films/beauty-and-the-beast.tsv")
    p.add_argument("--lyrics", action="append",
                   help="a song's lyrics as a text file (one sung line per line), "
                        "optionally with its time: 31:24-33:25=file.txt; repeat per song")
    p.add_argument("--silent-until", type=float, help="drop anything before this second")
    p.add_argument("--cps", type=float, default=13.0,
                   help="reading speed in characters a second: 13 (default) suits "
                        "children's films and learners, 17 is the adult norm")
    p.add_argument("--skip-transcribe", action="store_true",
                   help="reuse raw.srt from an earlier run")
    a = p.parse_args()

    base = os.path.splitext(a.film)[0]
    out = a.out or base + "-subs"
    os.makedirs(out, exist_ok=True)
    raw = os.path.join(out, "raw.srt")
    songs_file = os.path.join(out, "songs.txt")

    print("\n— transcribing")
    if a.skip_transcribe and (a.lyrics or a.lyrics_other_dub):
        sys.exit("--lyrics needs the transcription step; drop --skip-transcribe "
                 "(the slow parts are cached, so it is quick)")
    if a.skip_transcribe:
        if not os.path.exists(raw):
            sys.exit("no %s yet — run once without --skip-transcribe" % raw)
        print("  reusing %s" % raw)
    else:
        import transcribe
        specs = (a.lyrics or []) + ["other-dub:" + x for x in a.lyrics_other_dub]
        transcribe.run(a.film, out, track=a.track, model=a.model,
                       vocals=a.isolate_vocals, lyrics=specs or None,
                       detect_songs=a.detect_songs, lyrics_min=a.lyrics_min)

    # songs you name and songs found (or given lyrics) both count
    ranges = [r for r in (a.songs or "").split(",") if r]
    if os.path.exists(songs_file) and not (a.songs and not (a.lyrics or a.lyrics_other_dub)):
        ranges += [r for r in open(songs_file).read().strip().split(",") if r]
    songs = ",".join(dict.fromkeys(ranges))

    formatted, fixed = os.path.join(out, "formatted.srt"), os.path.join(out, "fixed.srt")
    checked, final = os.path.join(out, "checked.srt"), os.path.join(out, "final.srt")

    print("\n— formatting")
    step("format_srt.py", raw, formatted, *(["--songs", songs] if songs else []))
    print("\n— European Portuguese")
    step("fix_pt.py", formatted, fixed,
         *(["--silent-until", str(a.silent_until)] if a.silent_until else []))
    print("\n— grammar")
    step("check_grammar.py", fixed, checked, *(["--fixes", a.fixes] if a.fixes else []))
    print("\n— timing")
    shots = detect_shots(a.film, os.path.join(out, "shots.txt"))
    step("fix_timing.py", checked, final, "--cps", str(a.cps),
         *(["--shots", shots] if shots else []))

    beside = base + ".pt.srt"
    shutil.copyfile(final, beside)
    print("\n  done: %s" % beside)
    review = os.path.join(out, "review.txt")
    if os.path.exists(review):
        print("  worth a listen: %s (the lines Whisper was least sure of)" % review)


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    main()
