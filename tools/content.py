"""Cloud stand-in for studio/tools/content.py. The scanner only needs the TFT set number; the admin writes it
into config/cloud.json when it pushes the player list (studio/tools/proscan_cloud.py)."""
import json
from pathlib import Path

CLOUD = Path(__file__).resolve().parent.parent / "config" / "cloud.json"


def season():
    try:
        return int(json.loads(CLOUD.read_text(encoding="utf-8")).get("season") or 19)
    except Exception:
        return 19
