# Subtitling tool

Subtitle a film from its own audio easily.

Point it at a film, get subtitles back: text transcribed from the soundtrack,
cut into readable lines, and timed to the moment each line is actually spoken.
Written for European Portuguese, and for subtitles accurate enough to learn the
language from.

Whisper gets you most of the way and then leaves three problems it cannot see:
it writes Brazilian orthography, it stamps timings at the wrong place, and it
occasionally invents Portuguese that does not exist. A wrong word is survivable
— a learner shrugs past it. A line like *"em troca de abrir contra o frio"* is
not: it teaches a phrase nobody says. These scripts fix what can be fixed
mechanically and list the rest for a person to judge.

Work in progress.

## Quick start (Mac)

```bash
./setup.sh                                   # once: ffmpeg, Python 3.12, models' libraries
source .venv/bin/activate                    # each new Terminal
python transcribe.py film.mkv --list-tracks  # which audio track is the PT-PT dub?
python subtitle.py film.mkv --track 1 --isolate-vocals
```

The finished subtitles land beside the film as `film.pt.srt`, where VLC and IINA
load them on their own. Working files go in `film-subs/`, including
`review.txt`: the lines Whisper was least sure of, worst first, which is where
to spend listening time.

## What happens

| Step | Script | What it does |
|---|---|---|
| 1 | `transcribe.py` | Picks the audio track, optionally separates voices from music (**Demucs**), maps where people actually speak (**Silero VAD**), transcribes with Whisper `large-v3` (**mlx-whisper** on Apple Silicon, **faster-whisper** elsewhere), then pins every word to the audio with **WhisperX** forced alignment. Words are cut into subtitles at sentence ends, commas and pauses. |
| 2 | `format_srt.py` | Presentation. Two lines of 42 maximum, broken where it reads best — balanced, after punctuation, never stranding *o* or *de* at a line end. Songs marked `♪ … ♪`, two speakers split with dashes. |
| 3 | `fix_pt.py` | Brazilian → European orthography (*gênio* → *génio*, *trem* → *comboio*) from `data/br_to_pt.tsv`, and strips text Whisper invents. |
| 4 | `check_grammar.py` | Lines that are broken rather than merely misheard. Fixes the mechanical ones, reports the rest. A film's own names go in `films/<film>.tsv` (`--fixes`). |
| 5 | `fix_timing.py` | Time on screen the professional way: never gone before the words are, half a second after the voice stops, long enough to read at 13 characters a second (`--cps`), 1–7s, no flickering gaps, and held to the film's shot changes, which `subtitle.py` finds with ffmpeg. |

`subtitle.py` runs all five. `--skip-transcribe` reruns only steps 2–5, for
when you have added words to the data files.

How each of Whisper's old problems is now handled:

- **Timings seconds early.** Whisper stamped lines at its 30-second processing
  blocks. Forced alignment places each word to within a few hundredths of a
  second, and cues are built from those words.
- **Invented lines.** Anything Whisper writes where the voice detector heard
  no one is dropped, and `hallucination_silence_threshold` stops it filling
  silences in the first place.
- **Songs.** With `--isolate-vocals`, Whisper hears the singer without the
  orchestra, and voice-over-loud-music stretches are written to `songs.txt` and
  marked automatically. `--songs` still overrides.
- **Brazilian Portuguese.** Whisper is prompted in European Portuguese, which
  pulls spelling and vocabulary toward Portugal before `fix_pt.py` steps in.
- **Several dubs in one file.** `--list-tracks` and `--track` pick the right one.

### Songs with real lyrics

Singing is where Whisper struggles most. If you can find a song's lyrics,
give the tool the link to the page (or a text file, one sung line per line)
and it swaps them in for Whisper's guesses:

```bash
python subtitle.py film.mkv --isolate-vocals \
  --lyrics "https://…/os-gatos-siameses" --lyrics "https://…/bella-notte"
```

The tool fetches each page, keeps the block that looks like lyrics (dropping the
site's title and clutter) and saves it as `lyrics/<page-name>.txt` (kept out of
git — lyrics are copyrighted). It finds the song in the film, then goes through
what Whisper heard there line by line: a line that clearly is one to three lines
of the lyrics is replaced by them and re-timed to the singing, and marked ♪.
Films often sing a shorter version than the published lyrics, so lyric lines the
film doesn't sing are simply skipped, and anything that doesn't match — dialogue
over the music — is left alone. If a song can't be found, give its time:
`--lyrics 31:24-33:25=https://…`. Given a time, the lyrics fill that whole
stretch, timed to the singing, replacing whatever Whisper heard there — the way
to subtitle a choir over the opening credits, or a song Whisper only half caught.
Then trim the saved `.txt` to the lines the film actually sings.

Lyrics from another dub (say, the Brazilian one) can still help where the two
versions sing the same words: pass them with `--lyrics-other-dub` instead of
`--lyrics`, so only near-identical lines are used and nothing in a different
wording slips in. The tool reports
how many lines it corrected; none means the versions differ.

Song ranges come from `--songs` and `--lyrics`. Guessing them by ear
(`--detect-songs`) is available but unreliable: busy scenes look like singing.

Everything slow is cached in `film-subs/work/`, so adding lyrics after a first
run only redoes the quick steps.

### Already-corrected subtitles, wrong timings

```bash
python retime.py      film.mkv -o word_times.json
python apply_times.py checked.srt word_times.json final.srt
```

The text is kept; only the timings underneath it are replaced.

## Films

No film, and no film's subtitles, live in this repo. Subtitles are a derivative
work of the film they came from, so they stay with whoever holds the film. The
tool is the part that can be shared.

*Beauty and the Beast* was the first film through it, and is where the
Brazilian→European word list and the first phrase fixes came from. Its
character names are in `films/beauty-and-the-beast.tsv` — names only, no film
text. Start a new film's file from `films/TEMPLATE.tsv`.

## Licence

MIT — see `LICENSE`.

## Known rough edges

- Song detection is a heuristic: a voice over loud music. A shouted line over
  an action score can be mistaken for singing — check `songs.txt`.
- The word list and phrase fixes still grow by hand, one film at a time.
- On a Mac, alignment and vocal separation run on the CPU. A feature film
  takes a while with `--isolate-vocals`; `--model large-v3-turbo` speeds up
  transcription at a small cost in accuracy.
