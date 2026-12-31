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
    import pro_scan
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
    # config/radar_seed.json (deploy): comps Quý already knows, marked as sent so the first run does not alert them
    seed_f = ROOT / "config" / "radar_seed.json"
    for s in json.loads(seed_f.read_text(encoding="utf-8")) if seed_f.exists() else []:
        if not any(R._skey(s) == R._skey(x) for x in sent):
            sent.append(s)
    (OUT / "radar_sent.json").write_text(json.dumps(sent, ensure_ascii=False, indent=1), encoding="utf-8")
    cat = R.catalog()
    db = pro_scan.load_db()
    res = R.analyze_all(db=db, cat=cat)
    sp = R.spam(db=db, cat=cat)                        # 🎯 Pro spam bài lạ (Quý 2026-12-30)
    summary = {"at": datetime.now().isoformat(timespec="seconds"), "window": res["window"], "muted": res["muted"],
               "comps": res["comps"], "spam": sp["rows"]}
    new, sent2 = R.pick_new(res, sent, today) if res["comps"] else ([], sent)
    snew, sent2 = R.pick_spam(sp, sent2, today) if sp["rows"] else ([], sent2)
    pending = []
    if (new or snew) and R.quiet_now():
        summary["held"] = f"{len(new)} đội mới, {len(snew)} pro spam, giờ yên lặng: gửi ở lần quét sau 7:00"
        new, snew = [], []
        sent2 = sent                                   # held = not sent: keep them unmarked for the 7:00 run
    stamp = datetime.now().strftime("%H%M")
    if len(new) > 3 or len(snew) > 3:                  # only 3 of each are sent: mark only those
        sent2 = R.pick_spam({"rows": snew[:3]}, R.pick_new({"comps": new[:3]}, sent, today)[1], today)[1]
    for k, c in enumerate(new[:3], 1):
        name = f"{today}-{stamp}-{k}.jpg"
        radar_card.card(c, res["window"], cat, OUT / "radar" / name)
        pending.append({"image": f"radar/{name}", "caption": f"🚀 Đội đang lên: {c['title']} · {c['n']} ván · top 4 {c['top4']}%",
                        "text": R.message(res, [c]), "code": c["code"], "main": c["main"], "title": c["title"]})
    for k, r in enumerate(snew[:3], 1):
        name = f"{today}-{stamp}-s{k}.jpg"
        radar_card.card({**r, **R.spam_card_fields(r, sp["window"])}, sp["window"], cat, OUT / "radar" / name)
        pending.append({"image": f"radar/{name}", "kind": "spam", "player": r["player"],
                        "caption": f"🎯 Pro spam bài lạ: {r['title']} · {r['n']} ván · top 4 {r['top4']}%",
                        "text": R.spam_message(sp, r), "code": r["code"], "main": r["main"], "title": r["title"]})
    # config/radar_test.json (deploy, Quý asks for a test): {"id", "until": "YYYY-MM-DD"} -> queue the current
    # Pro spam rows once, even in quiet hours or already sent. Done = a {"kind": "test", "id"} entry in the sent list.
    test_f = ROOT / "config" / "radar_test.json"
    tst = json.loads(test_f.read_text(encoding="utf-8")) if test_f.exists() else {}
    if tst.get("id") and today <= str(tst.get("until") or "") and not any(x.get("kind") == "test" and x.get("id") == tst["id"] for x in sent2):
        for k, r in enumerate(sp["rows"][:1], 1):
            name = f"{today}-{stamp}-t{k}.jpg"
            radar_card.card({**r, **R.spam_card_fields(r, sp["window"])}, sp["window"], cat, OUT / "radar" / name)
            pending.append({"test": True, "image": f"radar/{name}", "kind": "spam", "player": r["player"],
                            "caption": f"[GỬI THỬ] 🎯 Pro spam bài lạ: {r['title']} · {r['n']} ván · top 4 {r['top4']}%",
                            "text": "[GỬI THỬ] " + R.spam_message(sp, r), "code": r["code"], "main": r["main"], "title": r["title"]})
        for k, c in enumerate(res["comps"][:1], 1):        # + the first rising comp, if there is one
            name = f"{today}-{stamp}-tc{k}.jpg"
            radar_card.card(c, res["window"], cat, OUT / "radar" / name)
            pending.append({"test": True, "image": f"radar/{name}", "caption": f"[GỬI THỬ] 🚀 Đội đang lên: {c['title']} · {c['n']} ván · top 4 {c['top4']}%",
                            "text": "[GỬI THỬ] " + R.message(res, [c]), "code": c["code"], "main": c["main"], "title": c["title"]})
        if sp["rows"] or res["comps"]:
            sent2 = sent2 + [{"kind": "test", "id": tst["id"], "main": [], "title": "gửi thử", "at": today}]
            summary["test"] = tst["id"]
    summary["pending"] = len(pending)
    (OUT / "radar_pending.json").write_text(json.dumps({"today": today, "items": pending, "sentNext": sent2},
                                                       ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "radar.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Radar: {len(res['comps'])} đội đang lên, {len(sp['rows'])} pro spam bài lạ, {len(pending)} tin mới để gửi. {res['muted']}")


try:
    main()
except Exception:
    OUT.mkdir(exist_ok=True)
    (OUT / "radar.json").write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "error": traceback.format_exc()[-1500:]},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
    print("Radar lỗi (không chặn bản quét):", traceback.format_exc()[-400:])
