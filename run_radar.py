"""🚀 Đội đang lên, step 1 (after the scan, before the data branch is saved): find rising comps (tools/comp_radar.py),
draw a lineup picture for each NEW one (tools/radar_card.py) and queue the Zalo messages in out/radar_pending.json.
Pictures live in the data branch under radar/ for 7 days (Quý 2026-12-29), then they are dropped.
Never fails the workflow: any error is logged into out/radar.json."""
import json
import shutil
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))
OUT, PREV = ROOT / "out", ROOT / "data"
KEEP_DAYS = 7


def main():
    import comp_radar as R
    import radar_card
    OUT.mkdir(exist_ok=True)
    (OUT / "radar").mkdir(exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    cut = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    for f in sorted((PREV / "radar").glob("*.jpg")) if (PREV / "radar").exists() else []:
        if f.name[:10] >= cut:                       # name starts with the day it was sent
            shutil.copy2(f, OUT / "radar" / f.name)
    sent_f = PREV / "radar_sent.json"
    sent = json.loads(sent_f.read_text(encoding="utf-8")) if sent_f.exists() else []
    (OUT / "radar_sent.json").write_text(json.dumps(sent, ensure_ascii=False, indent=1), encoding="utf-8")
    cat = R.catalog()
    res = R.analyze(cat=cat)
    summary = {"at": datetime.now().isoformat(timespec="seconds"), "window": res["window"], "muted": res["muted"],
               "comps": res["comps"]}
    new, sent2 = R.pick_new(res, sent, today) if res["comps"] else ([], sent)
    pending = []
    if new and R.quiet_now():
        summary["held"] = f"{len(new)} đội mới, giờ yên lặng: gửi ở lần quét sau 7:00"
        new = []
    stamp = datetime.now().strftime("%H%M")
    for k, c in enumerate(new[:3], 1):
        name = f"{today}-{stamp}-{k}.jpg"
        radar_card.card(c, res["window"], cat, OUT / "radar" / name)
        pending.append({"image": f"radar/{name}", "caption": f"🚀 Đội đang lên: {c['title']} · {c['n']} ván · top 4 {c['top4']}%",
                        "text": R.message(res, [c]), "code": c["code"], "main": c["main"], "title": c["title"]})
    summary["pending"] = len(pending)
    (OUT / "radar_pending.json").write_text(json.dumps({"today": today, "items": pending, "sentNext": sent2},
                                                       ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "radar.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Radar: {len(res['comps'])} đội đang lên, {len(pending)} đội mới để gửi. {res['muted']}")


try:
    main()
except Exception:
    OUT.mkdir(exist_ok=True)
    (OUT / "radar.json").write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "error": traceback.format_exc()[-1500:]},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
    print("Radar lỗi (không chặn bản quét):", traceback.format_exc()[-400:])
