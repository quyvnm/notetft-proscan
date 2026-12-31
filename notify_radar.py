"""🚀 Đội đang lên, step 2 (after the data branch is pushed, so the pictures have a public URL): send each queued comp to
Zalo: the lineup picture (sendPhoto), the details (sendMessage), the Team Planner code alone (easy to copy).
Secrets ZALO_TOKEN / ZALO_CHAT_ID (repo > Settings > Secrets > Actions); without them nothing is sent or marked.
A comp is marked as sent (out/radar_sent.json) only when its messages went through; exit code 3 = the sent list changed
and the workflow saves the data branch again."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))
import comp_radar as R  # noqa: E402

OUT = ROOT / "out"


def photo(token, chat, url, caption):
    t = token.strip().strip("\"'").strip()
    t = t if t.startswith("bot") else "bot" + t
    import urllib.request
    req = urllib.request.Request(f"https://bot-api.zaloplatforms.com/{t}/sendPhoto",
                                 json.dumps({"chat_id": chat.strip(), "caption": caption[:900], "photo": url}).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            j = json.loads(r.read() or b"{}")
            return r.status == 200 and j.get("ok") is not False, str(j.get("description") or "")
    except Exception as e:   # the URL holds the token: report the type only
        return False, type(e).__name__ + (f" {e.code}" if hasattr(e, "code") else "")


def main():
    p = OUT / "radar_pending.json"
    if not p.exists():
        return 0
    q = json.loads(p.read_text(encoding="utf-8"))
    if not q["items"]:
        return 0
    token, chat = os.environ.get("ZALO_TOKEN", ""), os.environ.get("ZALO_CHAT_ID", "")
    if not token or not chat:
        print("Chưa có secret ZALO_TOKEN / ZALO_CHAT_ID: không gửi.")
        return 0
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    new_keys = {R._skey(it) for it in q["items"] if not it.get("test")}   # a test send never touches the real list
    ok, tests = [], 0
    for it in q["items"]:
        url = f"https://raw.githubusercontent.com/{repo}/data/{it['image']}"
        ok_p, why = photo(token, chat, url, it["caption"])
        if not ok_p:
            print("Gửi ảnh lỗi:", why, "- gửi chữ thôi")
        ok_t, why_t = R.zalo_send(token, chat, it["text"])
        if it.get("code"):
            R.zalo_send(token, chat, it["code"])
        print(f"{it['title']}: ảnh {'ok' if ok_p else 'lỗi'}, chữ {'ok' if ok_t else 'lỗi ' + why_t}")
        if (ok_p or ok_t) and it.get("test"):
            tests += 1
        elif ok_p or ok_t:
            ok.append({**({"kind": "spam", "player": it["player"]} if it.get("kind") == "spam" else {}),
                       "main": it["main"], "title": it["title"], "at": q["today"]})
    if ok or tests:
        # sentNext = the pruned old list + every new comp; keep only the new ones that really went out
        final = [s for s in q["sentNext"] if R._skey(s) not in new_keys] + ok
        (OUT / "radar_sent.json").write_text(json.dumps(final, ensure_ascii=False, indent=1), encoding="utf-8")
        q["items"] = []
        p.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")
        return 3
    return 0


sys.exit(main())
