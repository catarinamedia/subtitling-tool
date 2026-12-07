#!/usr/bin/env bash
# One-time setup on a Mac. Run from the repo folder:  ./setup.sh
set -e
command -v brew >/dev/null || { echo "Install Homebrew first: https://brew.sh"; exit 1; }
command -v ffmpeg >/dev/null || brew install ffmpeg
command -v python3.12 >/dev/null || brew install python@3.12
python3.12 -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -c "import nltk; nltk.download('punkt_tab', quiet=True)"   # WhisperX sentence splitter
echo
echo "Ready. Each time you open a new Terminal:  source .venv/bin/activate"
echo "Then:  python subtitle.py ~/Movies/film.mkv --isolate-vocals"
