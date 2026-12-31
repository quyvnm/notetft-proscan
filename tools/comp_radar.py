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
            "codes": planner.get("codes") or {},
            # 🎯 Pro spam bài lạ: the 4+ cost units of every comp on the site (a spam inside one of them is not odd)
            "metaCores": _meta_cores(tft)}


def _meta_cores(tft):
    cost = {str(u["id"]): (u["key"], u["cost"]) for u in tft["units"]}
    out = []
    for c in tft.get("comps") or []:
        ks = sorted({cost[str(x.get("id"))][0] for x in c.get("board") or [] if cost.get(str(x.get("id")), ("", 0))[1] >= 4})
        if len(ks) >= 3:
            out.append(ks)
    return out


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


SHRINK = 8               # top 4 judged after adding SHRINK boards at the baseline: 6 lucky games don't pass, 3 bad ones don't sink a real comp
REROLL_ITEMS = 2         # a 3-star unit of cost <= 3 holding this many items is part of the identity (reroll comps)


def _core(b, U, mode="big"):
    """Identity of a board. big: its units of cost >= 4 (cheap units change from game to game).
    reroll (Quý 2026-12-31, reroll comps were invisible): its 3-star units of cost <= 3 that hold items. A separate pass:
    mixing both in one identity split the Exodia boards (12-28 check)."""
    if mode == "big":
        return frozenset(u["key"] for u in b["units"] if (U.get(u["key"]) or {}).get("cost", 0) >= 4)
    return frozenset(u["key"] for u in b["units"] if 0 < (U.get(u["key"]) or {}).get("cost", 0) <= 3
                     and u.get("star") == 3 and len(u.get("items") or []) >= REROLL_ITEMS)


def _soft_top4(xs, base):
    """Top 4 % of xs pulled toward the baseline (%) by SHRINK boards."""
    c4 = sum(b["placement"] <= 4 for b in xs)
    return 100 * (c4 + SHRINK * base / 100) / (len(xs) + SHRINK)


def analyze(db=None, cat=None, today=None, mode="big"):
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
    core = lambda b: _core(b, U, mode)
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
        for k in ((2, 3) if mode == "reroll" else SIZES):      # reroll comps have 2-3 three-star carries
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
        if st["baseTop4"] is not None and _soft_top4(boards, st["baseTop4"]) < st["baseTop4"] - BASE_MARGIN:
            continue
        d_ = _describe(boards, cat, reroll=mode == "reroll")
        board, main, items, carries = d_["board"], d_["main"], d_["items"], d_["_carries"]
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
        byday = collections.Counter(str(x[0]) for x in xs)
        top_old = max(oc[c[0]] for c in g["c"][:1])
        comps.append({"title": d_["title"], "main": main, "board": board,
                      "boardNames": d_["boardNames"], "boardIds": d_["boardIds"], **st, "old": top_old,
                      "players": len(players), "topPlayers": [[_player(p), c] for p, c in players.most_common(3)],
                      "days": dict(sorted(byday.items())), "items": items, "variants": variants[:6], "code": d_["code"]})
    comps.sort(key=lambda z: -z["n"])
    return {"window": win, "muted": "", "comps": comps, "boards": len(rec)}


def analyze_all(db=None, cat=None, today=None):
    """analyze() for the 4+ cost identity, then for the reroll identity (3-star carries); a reroll comp that is already
    one of the first is dropped."""
    db = db or pro_scan.load_db()
    cat = cat or catalog()
    res = analyze(db, cat, today)
    if res["muted"]:
        return res
    for c in analyze(db, cat, today, mode="reroll")["comps"]:
        if not any(_same(c["main"], x["main"]) for x in res["comps"]):
            res["comps"].append({**c, "reroll": True})
    return res


def _describe(boards, cat, reroll=False):
    """The comp the boards share: units on half of them (max 10), its 4+ cost units, the item carries, the Team Planner
    code and a title (the item carries, then the most expensive unit: Smeech 7 = the 'Exodia' piece)."""
    U, n = cat["units"], len(boards)
    freq = collections.Counter(u["key"] for b in boards for u in b["units"])
    board = [u for u, c in freq.most_common(10) if c >= 0.5 * n and u in U]
    star3 = collections.Counter(u["key"] for b in boards for u in b["units"]
                                if u.get("star") == 3 and len(u.get("items") or []) >= REROLL_ITEMS)
    main = sorted((u for u in board if U[u]["cost"] >= 4 or (reroll and star3[u] >= 0.5 * n)), key=lambda u: (-U[u]["cost"], U[u]["name"]))
    carries = collections.Counter(u["key"] for b in boards for u in b["units"] if len(u["items"]) >= 3 and u["key"] in U)
    items = []
    for ck, _ in carries.most_common(2):
        ic = collections.Counter(i for b in boards for u in b["units"] if u["key"] == ck for i in u["items"]
                                 if i in cat["items"] and "Emblem" not in i and "Component" not in i)
        items.append({"unit": U[ck]["name"], "key": ck, "keys": [i for i, _ in ic.most_common(3)],
                      "items": [cat["items"][i] for i, _ in ic.most_common(3)]})
    codes = [cat["codes"].get(u) for u in board]
    code = ("02" + "".join(codes) + "000" * max(0, 10 - len(codes)) + f"TFTSet{cat['season']}") if all(codes) else ""
    bs = set(board)
    tk = [ck for ck, _ in carries.most_common(2) if ck in bs]
    tk += [u for u in main if u not in tk][:max(0, 3 - len(tk))]
    return {"title": " · ".join(U[u]["name"] for u in tk), "board": board, "main": main, "items": items, "code": code,
            "boardNames": [U[u]["name"] for u in board], "boardIds": [U[u].get("id", "") for u in board], "_carries": carries}


# ------------------------------------------------------------------ 🎯 Pro spam bài lạ (Quý 2026-12-30)
# One high-ranked player spamming an odd comp that wins (TheBeastKid · Smeech · Vi · Yasuo, 43 games / 7 days, top 4 74 %).
# The rising-comp radar above skips it on purpose (>= MIN_PLAYERS players). Checked 12-22..12-30: only that comp passes
# (caught on 12-22, a week before it was found by hand); the meta spams (호 두 Graves, ding Yone) fail the 'odd' test.
SPAM_DAYS = 7
SPAM_GAMES = 15          # boards of that player with the same 3 units of cost >= 4
SPAM_SHARE = 0.25        # ... and that much of the player's games (0.40 until 12-31: a pro mixing 2 comps was missed)
SPAM_TOP4 = 58           # soft top 4 (pulled toward 50 % by SHRINK boards)
SPAM_OTHERS = 0.01       # odd = other players have the 3 units on < 1 % of all boards ...
LEAGUE_VI = {"CHALLENGER": "Thách Đấu", "GRANDMASTER": "Đại Cao Thủ", "MASTER": "Cao Thủ"}


def _league(p):
    lg = str(p.get("league") or "").split()
    return LEAGUE_VI.get(lg[0].upper(), lg[0].title()) if lg else ""


def spam(db=None, cat=None, today=None):
    """-> {"window", "rows": [...]}: players spamming an odd comp (rules above), every number read from the boards."""
    db = db or pro_scan.load_db()
    cat = cat or catalog()
    U = cat["units"]
    metas = [frozenset(m) for m in cat.get("metaCores") or []]   # ... and no comp on the site holds all 3
    rows, first, line = _rows(db)
    if not rows:
        return {"window": None, "rows": []}
    day = lambda s: datetime.strptime(s, "%Y-%m-%d").date()
    D = day(today) if today else max(day(pro_scan._day(m)) for m, _, _ in rows)
    r0 = D - timedelta(days=SPAM_DAYS - 1)
    win = {"from": str(r0), "to": str(D), "patch": pro_scan.patch_label(tuple(line), db), "days": SPAM_DAYS}
    core = lambda b: _core(b, U)
    mine, allc, total = collections.defaultdict(list), collections.Counter(), 0
    for m, pk, b in rows:
        d = day(pro_scan._day(m))
        if not (r0 <= d <= D):
            continue
        c = core(b)
        mine[pk].append((d, b, c))
        total += 1
        allc.update(frozenset(s) for s in itertools.combinations(sorted(c), 3))
    out, used = [], set()
    for pk, bs in mine.items():
        cc = collections.Counter(frozenset(s) for _, _, c in bs for s in itertools.combinations(sorted(c), 3))
        seen = set()
        for s, n in cc.most_common():
            if n < SPAM_GAMES or n < SPAM_SHARE * len(bs):
                break
            idx = {i for i, x in enumerate(bs) if s <= x[2]}
            if len(idx & seen) >= 0.5 * len(idx):        # same boards as a set already looked at (4-unit cores)
                continue
            seen |= idx
            xs = [bs[i] for i in sorted(idx)]
            st = _stats([x[1] for x in xs])
            others = allc[s] - n
            if _soft_top4([x[1] for x in xs], 50) < SPAM_TOP4 or others >= SPAM_OTHERS * total or any(s <= m for m in metas):
                continue
            used |= {id(x[1]) for x in xs}
            d_ = _describe([x[1] for x in xs], cat)
            oth = sum(1 for q, ys in mine.items() if q != pk and any(s <= y[2] for y in ys))
            P = (db.get("players") or {}).get(pk) or {}
            name = P.get("name") or pk.partition("/")[2].split("#")[0]
            byday = collections.Counter(str(x[0]) for x in xs)
            car = d_.pop("_carries")
            trio = sorted(s, key=lambda u: (-car[u], -U[u]["cost"], U[u]["name"]))   # title = the 3 units, item carries first
            out.append({**d_, **st, "kind": "spam", "player": pk, "playerName": name, "region": pk.partition("/")[0].upper(),
                        "league": _league(P), "lp": P.get("lp"), "games": len(bs), "share": round(100 * n / len(bs)),
                        "trio": trio, "trioNames": [U[u]["name"] for u in trio],
                        "others": others, "otherPlayers": oth, "days": dict(sorted(byday.items())),
                        "title": f"{name} · {' · '.join(U[u]['name'] for u in trio)}"})
    out += _group_spam(db, cat, mine, allc, total, metas, used)
    out.sort(key=lambda z: (-(z["lp"] or 0), -z["n"]))
    return {"window": win, "rows": out, "boards": total}


GROUP_MAX = 4            # 2-4 players (each >= GROUP_EACH games, none > GROUP_TOP of the boards) on the same odd trio:
GROUP_EACH = 3           # too few for the rising-comp radar (>= MIN_PLAYERS), not one player for the spam rule
GROUP_TOP = 0.7          # (Quý 2026-12-31). Others < SPAM_OTHERS as for one player.


def _group_spam(db, cat, mine, allc, total, metas, done):
    U, P = cat["units"], db.get("players") or {}
    by = collections.defaultdict(list)
    for pk, bs in mine.items():
        for x in bs:
            for s in itertools.combinations(sorted(x[2]), 3):
                by[frozenset(s)].append((pk, x))
    out, seen = [], set()
    for s, xs in sorted(by.items(), key=lambda z: -len(z[1])):
        if len(xs) < SPAM_GAMES or any(s <= m for m in metas):
            continue
        pl = collections.Counter(p for p, _ in xs)
        pl = collections.Counter({p: c for p, c in pl.items() if c >= GROUP_EACH})   # 1-2 games = an outsider trying it
        xs = [z for z in xs if z[0] in pl]
        n = len(xs)
        if n < SPAM_GAMES or not 2 <= len(pl) <= GROUP_MAX or max(pl.values()) > GROUP_TOP * n                 or allc[s] - n >= SPAM_OTHERS * total or n < SPAM_SHARE * sum(len(mine[p]) for p in pl):
            continue                                       # ... and it is >= SPAM_SHARE of the group's games, as for one player
        ids = {id(x[1]) for _, x in xs}
        if len(ids & (seen | done)) >= 0.5 * len(ids):       # same boards as a group already kept or a one-player alert
            continue
        seen |= ids
        boards = [x[1] for _, x in xs]
        if _soft_top4(boards, 50) < SPAM_TOP4:
            continue
        d_ = _describe(boards, cat)
        car = d_.pop("_carries")
        trio = sorted(s, key=lambda u: (-car[u], -U[u]["cost"], U[u]["name"]))
        ps = [p for p, _ in pl.most_common()]
        names = [(P.get(p) or {}).get("name") or p.partition("/")[2].split("#")[0] for p in ps]
        games = sum(len(mine[p]) for p in ps)
        out.append({**d_, **_stats(boards), "kind": "spam", "group": True, "player": "+".join(ps), "playerName": ", ".join(names),
                    "region": "/".join(sorted({p.partition("/")[0].upper() for p in ps})), "league": "",
                    "lp": None, "games": games, "share": round(100 * n / games),
                    "trio": trio, "trioNames": [U[u]["name"] for u in trio], "others": allc[s] - n,
                    "otherPlayers": sum(1 for q, ys in mine.items() if q not in pl and any(s <= y[2] for y in ys)),
                    "days": dict(sorted(collections.Counter(str(x[0]) for _, x in xs).items())),
                    "title": f"Nhóm {len(ps)} pro · {' · '.join(U[u]['name'] for u in trio)}"})
    return out


def spam_rule():
    return (f"1 người · cùng 3 tướng 4+ vàng ≥{SPAM_GAMES} ván / {SPAM_DAYS} ngày và ≥{round(SPAM_SHARE * 100)}% số ván của họ · "
            f"top 4 ≥{SPAM_TOP4}% (đã kéo về 50% thêm {SHRINK} ván) · người khác chơi < {SPAM_OTHERS * 100:g}% số bàn · "
            f"không trùng đội nào trên web · hoặc nhóm 2–{GROUP_MAX} pro (mỗi người ≥{GROUP_EACH} ván) cùng spam 1 bài lạ")


def spam_message(res, r):
    w = res["window"]
    rank = " · ".join(x for x in (r["league"], f"{r['lp']} LP" if r.get("lp") is not None else "") if x)
    out = [f"🎯 PRO SPAM BÀI LẠ · top 200 · {_dm(w['from'])}–{_dm(w['to'])} (bản {w['patch']})", "",
           f"{r['playerName']} ({r['region']})" + (f" · {rank}" if rank else ""),
           f"Bài: {r['title'].split(' · ', 1)[1]}",
           f"Đội: {', '.join(r['boardNames'])}",
           f"{r['n']} ván / {w['days']} ngày = {r['share']}% số ván của họ ({r['games']} ván)",
           f"Top 4 {r['top4']}% · Top 1 {r['top1']}% · hạng TB {r['avg']:.2f}",
           f"Người khác trong top 200: {r['others']} bàn có {' · '.join(r['trioNames'])} ({r['otherPlayers']} người) · không có trên web"]
    for it in r["items"]:
        out.append(f"Đồ {it['unit']}: {', '.join(it['items'])}")
    if r["code"]:
        out.append(f"Mã Team Planner: {r['code']}")
    return "\n".join(out)[:1900]


def spam_card_fields(r, w):
    """Header lines for radar_card.card()."""
    rank = " · ".join(x for x in (r["league"], f"{r['lp']} LP" if r.get("lp") is not None else "") if x)
    return {"kicker": "PRO SPAM BÀI LẠ · TOP 200",
            "stat": f"{r['n']} ván / {w['days']} ngày ({r['share']}% số ván)   ·   Top 4 {r['top4']}%   ·   Top 1 {r['top1']}%",
            "sub": f"{r['playerName']} ({r['region']})" + (f" · {rank}" if rank else "") + f"   ·   người khác: {r['others']} bàn"}


def _skey(s):
    return (s.get("kind") or "comp", s.get("player") or "", tuple(s["main"]))


def pick_spam(res, sent, today):
    """Rows not alerted in the last REALERT_DAYS days (same player + 60 % of the 4+ cost units in common)."""
    t = datetime.strptime(today, "%Y-%m-%d").date()
    keep = [s for s in sent if (t - datetime.strptime(s["at"], "%Y-%m-%d").date()).days < REALERT_DAYS]
    old = [s for s in keep if s.get("kind") == "spam"]
    new = [r for r in res["rows"] if not any(s.get("player") == r["player"] and _same(r["main"], s["main"]) for s in old)]
    return new, keep + [{"kind": "spam", "player": r["player"], "main": r["main"], "title": r["title"], "at": today} for r in new]


# ------------------------------------------------------------------ message + de-dup
def _dm(s):
    return f"{s[8:10]}/{s[5:7]}"


def message(res, comps=None):
    comps = res["comps"] if comps is None else comps
    w = res["window"]
    out = [f"🚀 ĐỘI ĐANG LÊN · top 200 · {_dm(w['from'])}–{_dm(w['to'])} (bản {w['patch']})"]
    for k, c in enumerate(comps[:3], 1):
        days = " · ".join(f"{_dm(d)}: {n}" for d, n in c["days"].items())
        out += ["", f"{k}) {c['title']}" + (" (reroll 3 sao)" if c.get("reroll") else ""),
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
    new = [c for c in res["comps"] if not any(_same(c["main"], s["main"]) for s in keep if s.get("kind") in (None, "comp"))]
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
