"""🚀 Đội đang lên (Quý 2026-12-29): find a comp the top 200 suddenly plays (Vladimir · Smeech "Exodia" 12-27..12-29:
0.15 % -> 1.5 % of boards in 3 days) and send it to Zalo the moment it is found.

No new request to any site: it reads the boards the pro scan already has (studio/data/pro_matches.json, or the cloud
copy). The same file runs in the admin (tab Nghiên cứu) and in the cloud scan (notetft-proscan, after each 3-hourly scan).

  catalog()          unit / item / Team Planner tables. Studio: app/data/tft.json + planner.json. Cloud: config/radar_catalog.json
                     (written by tools/proscan_cloud.py deploy from the same files).
  analyze(db, cat)   -> {"window", "muted", "comps": [...]}  every number read from the boards
  message(res)       Zalo text (plain, < 1900 characters)
  pick_new(res, sent, today) -> (comps not alerted in the last REALERT_DAYS, updated sent list)

How a comp is found (thresholds below; checked on 12-21..12-29: 0-1 alert a day, the Exodia comp caught on 12-28 with 22
games, 14 players):
  1. the 3 or 4 units of cost >= 4 on a board are its identity (cheap units change from game to game);
  2. a combination is rising when it is on >= MIN_GAMES boards in the last 3 days and its share of boards is >= RATIO
     times its share in the 7 days before;
  3. rising combinations that share half their boards are one comp; it needs >= MIN_PLAYERS different players
     (one player spamming it is not a trend) and top 4 >= the fair baseline - BASE_MARGIN: recent boards with as many 4+ cost units
     (level 9-10 boards place better anyway, so comparing with all boards would flatter every late comp).
  The first MUTE_DAYS of a patch (19.2, 19.3 ...) are muted: then everything is new.
"""
import collections
import itertools
import json
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pro_scan

MIN_GAMES = 15
RATIO = 5.0
MIN_PLAYERS = 5
OLD_MIN_BOARDS = 2000
MUTE_DAYS = 5
REALERT_DAYS = 14
SIZES = (3, 4)
VARIANT_MIN = 5
BASE_MARGIN = 5         # top 4 may sit this many points under the baseline: Exodia on 12-28 was 73 % vs 75 % (80 % a day later)
QUIET = (23, 7)          # Vietnam hours with no message (23:00-07:00): the 07:23 run sends what waited


# ------------------------------------------------------------------ tables
def _cat_from(tft, planner):
    return {"season": (tft.get("meta") or {}).get("season") or 19,
            "units": {u["key"]: {"id": u["id"], "name": u["name"], "cost": u["cost"], "img": u.get("img") or ""} for u in tft["units"]},
            "items": {i["key"]: i.get("vn") or i["name"] for i in tft["items"]},
            "itemImg": {i["key"]: i.get("img") or "" for i in tft["items"]},
            "codes": planner.get("codes") or {}}


def catalog():
    here = Path(__file__).resolve().parent.parent
    cloud = here / "config" / "radar_catalog.json"
    if cloud.exists() and not (here / "admin").exists():
        return json.loads(cloud.read_text(encoding="utf-8"))
    from paths import SITE
    rd = lambda n: json.loads((Path(SITE) / "app" / "data" / n).read_text(encoding="utf-8"))
    return _cat_from(rd("tft.json"), rd("planner.json"))


def catalog_bytes():
    """For the cloud deploy: the few fields the radar needs (no stats, no art)."""
    return (json.dumps(catalog(), ensure_ascii=False, separators=(",", ":")) + "\n").encode()


# ------------------------------------------------------------------ analysis
def _rows(db):
    """Boards of the newest patch line (19.2 + 19.2a + 19.2b ...) and the day that line started."""
    latest = pro_scan._latest(db)
    line = [p for p in {m.get("patch") or 0 for m in db["matches"].values()} if p // 10 == latest // 10]
    rows = list(pro_scan._boards(db, patch=line)) if line else []
    first = min((pro_scan._day(m) for m, _, _ in rows), default=None)
    return rows, first, line


def _stats(xs):
    n = len(xs)
    return {"n": n, "top4": round(100 * sum(b["placement"] <= 4 for b in xs) / n),
            "top1": round(100 * sum(b["placement"] == 1 for b in xs) / n),
            "avg": round(sum(b["placement"] for b in xs) / n, 2)}


def _player(pk):
    reg, _, name = pk.partition("/")
    return f"{name.split('#')[0]} ({reg.upper()})"


def analyze(db=None, cat=None, today=None):
    db = db or pro_scan.load_db()
    cat = cat or catalog()
    U = cat["units"]
    rows, first, line = _rows(db)
    if not rows:
        return {"window": None, "muted": "chưa có dữ liệu", "comps": []}
    day = lambda s: datetime.strptime(s, "%Y-%m-%d").date()
    D = day(today) if today else max(day(pro_scan._day(m)) for m, _, _ in rows)
    r0, o0 = D - timedelta(days=2), D - timedelta(days=9)
    win = {"from": str(r0), "to": str(D), "oldFrom": str(o0), "patch": pro_scan.patch_label(tuple(line), db)}
    if (D - day(first)).days < MUTE_DAYS:
        return {"window": win, "muted": f"bản {win['patch']} mới ra {first}: {MUTE_DAYS} ngày đầu cái gì cũng mới", "comps": []}
    core = lambda b: frozenset(u["key"] for u in b["units"] if (U.get(u["key"]) or {}).get("cost", 0) >= 4)
    rec, old = [], []
    for m, pk, b in rows:
        d = day(pro_scan._day(m))
        if r0 <= d <= D:
            rec.append((d, pk, b, core(b)))
        elif o0 <= d < r0:
            old.append(core(b))
    if len(old) < OLD_MIN_BOARDS:
        return {"window": win, "muted": f"7 ngày trước chỉ có {len(old)} bàn cờ", "comps": []}

    def subs(c):
        for k in SIZES:
            if len(c) >= k:
                yield from (frozenset(x) for x in itertools.combinations(sorted(c), k))
    rc, oc = collections.Counter(), collections.Counter()
    for x in rec:
        rc.update(subs(x[3]))
    for c in old:
        oc.update(subs(c))
    cand = []
    for s, n in rc.items():
        if n < MIN_GAMES:
            continue
        sr, so = n / len(rec), oc[s] / len(old)
        if so and sr / so < RATIO:
            continue
        cand.append((s, n, frozenset(i for i, x in enumerate(rec) if s <= x[3])))
    # most specific first, and a combination inside a kept one is dropped: a broad 3-unit set (Mel · Vi · Vladimir)
    # would otherwise pull the old Vladimir boards into the new comp and sink its top 4 under the baseline (12-28 check)
    cand.sort(key=lambda z: (-len(z[0]), -z[1]))
    kept = []
    for c in cand:
        if not any(c[0] < k[0] for k in kept):
            kept.append(c)
    cand = sorted(kept, key=lambda z: -z[1])
    groups = []
    for c in cand:
        for g in groups:
            if len(c[2] & g["b"]) >= 0.5 * min(len(c[2]), len(g["b"])):
                g["c"].append(c)
                g["b"] |= c[2]
                break
        else:
            groups.append({"c": [c], "b": set(c[2])})

    comps = []
    for g in groups:
        xs = [rec[i] for i in sorted(g["b"])]
        boards = [x[2] for x in xs]
        players = collections.Counter(x[1] for x in xs)
        if len(players) < MIN_PLAYERS:
            continue
        n = len(xs)
        k = round(sum(len(x[3]) for x in xs) / n)
        base = [x[2] for x in rec if len(x[3]) == k]
        st = _stats(boards)
        st["baseTop4"] = _stats(base)["top4"] if base else None
        if st["baseTop4"] is not None and st["top4"] < st["baseTop4"] - BASE_MARGIN:
            continue
        freq = collections.Counter(u["key"] for b in boards for u in b["units"])
        board = [u for u, c in freq.most_common(10) if c >= 0.5 * n and u in U]
        main = sorted((u for u in board if U[u]["cost"] >= 4), key=lambda u: (-U[u]["cost"], U[u]["name"]))
        carries = collections.Counter(u["key"] for b in boards for u in b["units"] if len(u["items"]) >= 3 and u["key"] in U)
        items = []
        for ck, _ in carries.most_common(2):
            ic = collections.Counter(i for b in boards for u in b["units"] if u["key"] == ck for i in u["items"]
                                     if i in cat["items"] and "Emblem" not in i and "Component" not in i)
            items.append({"unit": U[ck]["name"], "key": ck, "keys": [i for i, _ in ic.most_common(3)],
                          "items": [cat["items"][i] for i, _ in ic.most_common(3)]})
        bs = set(board)
        var = collections.defaultdict(list)
        for b in boards:
            ks = {u["key"] for u in b["units"]}
            for a in ks - bs:
                if a in U:
                    var["+" + U[a]["name"]].append(b)
            for m_ in bs - ks:
                var["-" + U[m_]["name"]].append(b)
        variants = sorted(({"change": c, **_stats(v)} for c, v in var.items() if len(v) >= VARIANT_MIN),
                          key=lambda z: (z["top4"] < st["top4"], -z["n"]))   # better-than-the-comp first, bigger samples first
        codes = [cat["codes"].get(u) for u in board]
        code = ("02" + "".join(codes) + "000" * max(0, 10 - len(codes)) + f"TFTSet{cat['season']}") if all(codes) else ""
        byday = collections.Counter(str(x[0]) for x in xs)
        top_old = max(oc[c[0]] for c in g["c"][:1])
        # title: the item carries, then the most expensive unit (Smeech 7 = the 'Exodia' piece)
        tk = [ck for ck, _ in carries.most_common(2) if ck in bs]
        tk += [u for u in main if u not in tk][:max(0, 3 - len(tk))]
        comps.append({"title": " · ".join(U[u]["name"] for u in tk), "main": main, "board": board,
                      "boardNames": [U[u]["name"] for u in board], "boardIds": [U[u].get("id", "") for u in board], **st, "old": top_old,
                      "players": len(players), "topPlayers": [[_player(p), c] for p, c in players.most_common(3)],
                      "days": dict(sorted(byday.items())), "items": items, "variants": variants[:6], "code": code})
    comps.sort(key=lambda z: -z["n"])
    return {"window": win, "muted": "", "comps": comps, "boards": len(rec)}


# ------------------------------------------------------------------ message + de-dup
def _dm(s):
    return f"{s[8:10]}/{s[5:7]}"


def message(res, comps=None):
    comps = res["comps"] if comps is None else comps
    w = res["window"]
    out = [f"🚀 ĐỘI ĐANG LÊN · top 200 · {_dm(w['from'])}–{_dm(w['to'])} (bản {w['patch']})"]
    for k, c in enumerate(comps[:3], 1):
        days = " · ".join(f"{_dm(d)}: {n}" for d, n in c["days"].items())
        out += ["", f"{k}) {c['title']}",
                f"Đội: {', '.join(c['boardNames'])}",
                f"{c['n']} ván trong 3 ngày ({days}), 7 ngày trước: {c['old']} · {c['players']} người chơi",
                f"Top 4 {c['top4']}% (đội cùng tầm {c['baseTop4']}%) · Top 1 {c['top1']}% · hạng TB {c['avg']:.2f}",
                "Chơi nhiều: " + ", ".join(f"{p} {n} ván" for p, n in c["topPlayers"])]
        for it in c["items"]:
            out.append(f"Đồ {it['unit']}: {', '.join(it['items'])}")
        if c["variants"]:
            v = c["variants"]
            good = [x for x in v if x["top4"] >= c["top4"]][:2]
            bad = sorted((x for x in v if x["top4"] < c["top4"] - 10), key=lambda x: x["top4"])[:1]
            out.append("Biến thể: " + "; ".join(f"{x['change']} {x['n']} ván top4 {x['top4']}% top1 {x['top1']}%" for x in good + bad))
        if c["code"]:
            out.append(f"Mã Team Planner: {c['code']}")
    if len(comps) > 3:
        out += ["", f"+{len(comps) - 3} đội khác: xem admin > Nghiên cứu > Đội đang lên"]
    return "\n".join(out)[:1900]


def _same(a, b):
    a, b = set(a), set(b)
    return len(a & b) >= 0.6 * max(len(a), len(b), 1)


def pick_new(res, sent, today):
    """Comps not alerted in the last REALERT_DAYS days (same comp = 60 % of its 4+ cost units in common)."""
    t = datetime.strptime(today, "%Y-%m-%d").date()
    keep = [s for s in sent if (t - datetime.strptime(s["at"], "%Y-%m-%d").date()).days < REALERT_DAYS]
    new = [c for c in res["comps"] if not any(_same(c["main"], s["main"]) for s in keep)]
    return new, keep + [{"main": c["main"], "title": c["title"], "at": today} for c in new]


# ------------------------------------------------------------------ Zalo
def zalo_send(token, chat_id, text):
    """Zalo Bot API (same as tools/gmail_zalo.gs and the monitor Worker). Never prints the token."""
    t = token.strip().strip("\"'").strip()
    if t.startswith("http"):
        url = t if "/sendMessage" in t else t.rstrip("/") + "/sendMessage"
    else:
        t = t if t.startswith("bot") else "bot" + t
        url = "https://bot-api.zaloplatforms.com/" + (t if "/sendMessage" in t else t + "/sendMessage")
    req = urllib.request.Request(url, json.dumps({"chat_id": chat_id.strip().strip("\"'"), "text": text[:1900]}).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read() or b"{}")
            return r.status == 200 and j.get("ok") is not False, str(j.get("description") or "")
    except Exception as e:   # the URL holds the token: report the type only
        return False, type(e).__name__ + (f" {e.code}" if hasattr(e, "code") else "")


def quiet_now(hour=None):
    h = datetime.now().hour if hour is None else hour
    return h >= QUIET[0] or h < QUIET[1]


if __name__ == "__main__":
    import sys
    t0 = time.time()
    r = analyze(today=sys.argv[1] if len(sys.argv) > 1 else None)
    print(json.dumps({k: v for k, v in r.items() if k != "comps"}, ensure_ascii=False), f"{time.time() - t0:.1f}s")
    if r["comps"]:
        print(message(r))
