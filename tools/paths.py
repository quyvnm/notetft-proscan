"""Cloud stand-in for studio/tools/paths.py: everything lives inside this repo checkout."""
from pathlib import Path

STUDIO = Path(__file__).resolve().parent.parent
SITE = STUDIO
TMP = STUDIO / ".tmp"
