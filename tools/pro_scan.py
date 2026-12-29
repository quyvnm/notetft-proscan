"""Pro trend scan: ranked matches of the players in config/pros.json (admin > Cài đặt > Người chơi theo dõi).

  python tools/pro_scan.py scan            scan every player once (polite, see below)
  python tools/pro_scan.py trends [days]   print the comp table (default 3 days)
  python tools/pro_scan.py top             only pull the global top 200 into config/pros.json (1 request)

Player list = Nate's own links + the global top 200 (TOP_N; 100 until 2026-12-20) of tactics.tools/leaderboards (sync_top, run at the start of
every scan: 1 request for the whole top 1000). Players whose leaderboard game count did not change since their
last scan are skipped without a request.

Source: the same tactics.tools JSON API the website's tools/fetch_tactics.py uses (logic copied, not imported: the
studio never imports site code). 1 request per player = that player's 50 latest matches of the current set; FULL (200 = a whole set) the first time a
player is scanned, or when the leaderboard says they played >= 45 games since (Nate 2026-12-14: the first scans only
ever saw 50, so 'toi se tro lai' had 101 of 185 games).
Politeness: >= 5 s between requests, each player at most once per 10 min, 403/429/5xx -> stop the whole scan.

Filters (each skipped match is counted in the scan log):
  * ranked only: queueId 1100 (normal / hyper roll / double up are dropped)
  * current set only (unit keys end in the season number from app/data/tft.json)
  * one record per match id. Two tracked players in the same lobby -> still one match, with two boards inside.
Comps are classified when viewed (datatft comps change daily): >= 60 % of a datatft comp's units -> that comp,
otherwise an "off-meta" group named by carry (most items) + highest active trait.
Data: data/pro_matches.json (gitignored, rebuildable by scanning again).
"""
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import content  # noqa: E402
from paths import STUDIO, TMP  # noqa: E402

PROS = STUDIO / "config" / "pros.json"
DB = STUDIO / "data" / "pro_matches.json"
STATE = TMP / "pro_scan_state.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SoTayTFT-studio/1.0 (pro trend scan)"
RANKED = 1100
MIN_GAP = 5
PER_PLAYER_COOLDOWN = 600
AUTO_EVERY_H = 12
FULL = 200       # matches per request on a backfill (a set is < 200 ranked games for nearly everyone)
GAP_FULL = 45    # leaderboard games since the last scan that could overflow the normal 50
PLAYER_RE = re.compile(r"^https?://(?:www\.)?tactics\.tools/player/([a-z0-9]+)/([^/?#]+)/([^/?#]+)/?(?:[?#].*)?$", re.I)
PLATFORM = {"vn": "vn2", "na": "na1", "euw": "euw1", "eune": "eun1", "kr": "kr", "jp": "jp1", "br": "br1", "lan": "la1",
            "las": "la2", "oce": "oc1", "tr": "tr1", "ru": "ru", "sg": "sg2", "tw": "tw2", "th": "th2", "ph": "ph2", "me": "me1",
            "sea": "sg2"}
SLUG_OF_PLATFORM = {"vn2": "vn", "na1": "na", "euw1": "euw", "eun1": "eune", "kr": "kr", "jp1": "jp", "br1": "br",
                    "la1": "lan", "la2": "las", "oc1": "oce", "tr1": "tr", "ru": "ru", "sg2": "sg", "tw2": "tw",
                    "th2": "th", "ph2": "ph", "me1": "me"}     # leaderboard platform -> tactics.tools/player/<slug>/
REGION_OF_SLUG = {"sg": "SEA", "th": "SEA", "ph": "SEA"}
LB_URL = "https://tactics.tools/leaderboards"
TOP_N = 200
MAX_LINKS = 250
REGIONS = ["ALL", "BR", "EUNE", "EUW", "JP", "KR", "LAN", "LAS", "ME", "NA", "OCE", "RU", "SEA", "TR", "TW", "VN"]
DEFAULT_RULES = {"match_pct": 60, "spam_pros": 3, "spam_games": 10, "spam_days": 3, "verified_games": 5,
                 "verified_place": 4.0, "offmeta_games": 3, "offmeta_place": 3.5,
                 # 🎯 Radar spam (Nate 2026-12-12): one player, one comp, >= games in the CURRENT patch (more convincing
                 # than a day window: "JURI 13 trận Jhin ở bản 19.1"), top 4 % OR top 1 %
                 "radar_games": 10, "radar_top4": 80, "radar_top1": 30,
                 "art_games": 15, "art_pros": 10, "art_lift": 10,
                 # 🔰 Radar ấn (Nate 2026-12-13): same test as the artifact radar, for emblems
                 "emb_games": 15, "emb_pros": 10, "emb_lift": 10,
                 "stack_games": 10, "stack_pros": 5}
LEAGUE_VI = {"CHALLENGER": "Thách Đấu", "GRANDMASTER": "Đại Cao Thủ", "MASTER": "Cao Thủ", "DIAMOND": "Kim Cương",
             "EMERALD": "Lục Bảo", "PLATINUM": "Bạch Kim", "GOLD": "Vàng", "SILVER": "Bạc", "BRONZE": "Đồng", "IRON": "Sắt"}
FORM_MIN = 7     # 'Phong độ pro' reel scene: >= 7 games of one comp counts as spam (Nate 2026-12-12)


class ScanError(Exception):
    pass


# ------------------------------------------------------------------ config (players + rules)
def parse_player(url):
    m = PLAYER_RE.match((url or "").strip())
    if not m:
        return None
    region, name, tag = m.groups()
    name, tag = urllib.parse.unquote(name), urllib.parse.unquote(tag)
    return {"region": region.lower(), "name": name, "tag": tag, "key": f"{region.lower()}/{name}#{tag}".lower(),
            "url": f"https://tactics.tools/player/{region.lower()}/{urllib.parse.quote(name)}/{urllib.parse.quote(tag)}"}


def load_json(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def config():
    c = load_json(PROS, {})
    return {"links": c.get("links", []), "rules": {**DEFAULT_RULES, **c.get("rules", {})}}


def save_config(links, rules=None):
    """links = [{region, url}]. Region follows the link (tactics.tools/player/<region>/...)."""
    out, seen = [], set()
    for r in links[:MAX_LINKS]:
        url = str(r.get("url") or "").strip()
        if not url:
            continue
        p = parse_player(url)
        if not p:
            raise ValueError(f"Link phải có dạng tactics.tools/player/<vùng>/<tên>/<tag>: {url[:90]}")
        if p["region"] not in PLATFORM:
            raise ValueError(f"Không biết vùng '{p['region']}' trong link: {url[:90]}")
        if p["key"] in seen:
            continue
        seen.add(p["key"])
        region = REGION_OF_SLUG.get(p["region"], p["region"].upper())
        row = {"region": region if region in REGIONS else str(r.get("region") or "ALL").upper(), "url": p["url"]}
        # Nate 2026-12-08: readable name for Korean / odd names (shown + spoken instead of the Riot ID), TFT world champion
        alias = " ".join(str(r.get("alias") or "").split())[:40]
        if alias:
            row["alias"] = alias
        if r.get("champ"):
            row["champ"] = True
        if r.get("focus"):                      # Nate 2026-12-10: players he wants to follow closely
            row["focus"] = True
        if r.get("fame"):                       # Quý 2026-12-29: famous name (views) -> 📣 Pro nổi tiếng box + reel
            row["fame"] = True
        row.update(_lb_fields(r))
        out.append(row)
    cur = config()["rules"]
    if rules:
        for k, v in rules.items():
            if k in DEFAULT_RULES:
                v = float(v)
                if not 0 <= v <= 100:
                    raise ValueError(f"Ngưỡng {k} không hợp lệ: {v}")
                cur[k] = int(v) if isinstance(DEFAULT_RULES[k], int) else v
    PROS.parent.mkdir(exist_ok=True)
    PROS.write_text(json.dumps({"_note": "Người chơi theo dõi + ngưỡng nhãn xu hướng; sửa trong admin > Cài đặt.",
                                "links": out, "rules": cur}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return config()


# ------------------------------------------------------------------ top 200 global (tactics.tools/leaderboards)
def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _lb_fields(r):
    """Leaderboard fields a link row carries (written by sync_top, kept through save_config)."""
    out = {}
    if r.get("source") == "top":
        out["source"] = "top"
    for k in ("rank", "lp", "games"):
        if _int(r.get(k)) is not None:
            out[k] = _int(r.get(k))
    if r.get("league"):
        out["league"] = str(r["league"])[:20]
    return out


def _noted(r):
    """Nate touched this row (alias / champion / focus): it stays even after leaving the top N."""
    return bool(r.get("alias") or r.get("champ") or r.get("focus") or r.get("fame"))


def fetch_leaderboard():
    """1 request: the global leaderboard page embeds the top 1000 (rank, platform, name, tag, league + LP, games)."""
    st = _state()
    gap = st.get("last", 0) + MIN_GAP - time.time()
    if gap > 0:
        time.sleep(gap)
    st["last"] = time.time()
    st["requests"] = st.get("requests", 0) + 1
    _save_state(st)
    req = urllib.request.Request(LB_URL, headers={"User-Agent": UA, "Accept": "text/html"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            html = r.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        raise ScanError(f"bảng xếp hạng tactics.tools trả HTTP {e.code}")
    except Exception as e:
        raise ScanError(f"không tải được bảng xếp hạng ({e})")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    try:
        data = json.loads(m.group(1))["props"]["pageProps"]["data"]
        entries = data["entries"]
    except Exception:
        raise ScanError("bảng xếp hạng tactics.tools đổi cấu trúc, không đọc được (cần sửa tools/pro_scan.py)")
    return entries, data.get("date")


def sync_top(n=TOP_N):
    """Pull the global top n into the settings. Existing players keep alias / champ / focus and only get their
    rank / LP / games refreshed (anyone of the top 1000 gets a rank, the manual ones too). New ones come in as
    source 'top'. A 'top' player who left the top n is dropped unless Nate noted them; their matches stay in the DB."""
    entries, date = fetch_leaderboard()
    top, rank_of = [], {}
    for e in entries:
        slug = SLUG_OF_PLATFORM.get(str(e.get("region") or "").lower())
        name, tag = e.get("playerName"), e.get("tag")
        if not slug or not name or not tag:
            continue
        url = f"https://tactics.tools/player/{slug}/{urllib.parse.quote(name)}/{urllib.parse.quote(tag)}"
        p = parse_player(url)
        if not p:
            continue
        rk = e.get("rank") or []
        info = {"rank": (_int(e.get("num")) or 0) + 1, "league": rk[0].split()[0].title() if rk and rk[0] else "",
                "lp": _int(rk[1]) if len(rk) > 1 else None, "games": _int(e.get("games"))}
        rank_of[p["key"]] = info
        if info["rank"] <= n:
            top.append((p, info))
    links, keys = [], set()
    dropped = 0
    for r in config()["links"]:
        p = parse_player(r.get("url"))
        k = p["key"] if p else None
        r = {x: v for x, v in r.items() if x not in ("rank", "lp", "games", "league")}
        if k in rank_of:
            r.update({x: v for x, v in rank_of[k].items() if v is not None})
        if r.get("source") == "top" and not _noted(r) and not (k in rank_of and rank_of[k]["rank"] <= n):
            dropped += 1
            continue
        links.append(r)
        keys.add(k)
    added = 0
    for p, info in top:
        if p["key"] in keys:
            continue
        links.append({"region": "", "url": p["url"], "source": "top", **{x: v for x, v in info.items() if v is not None}})
        keys.add(p["key"])
        added += 1
    links.sort(key=lambda r: (r.get("source") == "top", r.get("rank") or 10 ** 6))   # Nate's own first, then by rank
    save_config(links)
    return {"added": added, "dropped": dropped, "total": len(links), "date": date, "top": len(top)}


def people():
    """player key -> {alias, champ} from the settings (admin > Cài đặt > Người chơi theo dõi)."""
    out = {}
    for r in config()["links"]:
        p = parse_player(r.get("url"))
        if p:
            out[p["key"]] = {"alias": r.get("alias") or "", "champ": bool(r.get("champ")), "focus": bool(r.get("focus")),
                             "fame": bool(r.get("fame")), "rank": r.get("rank")}
    return out


def shown(pk, pi, ppl=None):
    """Name to show / speak: the alias Nate typed, else the Riot name."""
    a = ((ppl if ppl is not None else people()).get(pk) or {}).get("alias")
    return a or pi.get("name", pk)


# ------------------------------------------------------------------ unit keys (tactics.tools -> datatft)
def _norm(key):
    s = re.sub(r"^da_", "", (key or "").lower())
    return re.sub(r"[^a-z]", "", re.sub(rf"(^{content.season()}_|{content.season()})", "", s))


def unit_index():
    d = content.data()
    if "_proidx" not in d:
        by_key = {u["key"]: u for u in d["units"]}
        by_norm = {_norm(u["key"]): u for u in d["units"]}
        d["_proidx"] = (by_key, by_norm)
    return d["_proidx"]


def unit_of(key):
    d = content.data()
    memo = d.setdefault("_unitof", {})   # lives on the loaded data: a new tft.json starts a fresh memo
    if key not in memo:
        by_key, by_norm = unit_index()
        memo[key] = by_key.get(key) or by_norm.get(_norm(key))
    return memo[key]


# ------------------------------------------------------------------ scanning
def _state():
    return load_json(STATE, {})


def _save_state(s):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, indent=1), encoding="utf-8")


def fetch(p, n=50):
    st = _state()
    now = time.time()
    last = st.get("players", {}).get(p["key"], 0)
    if now - last < PER_PLAYER_COOLDOWN:
        raise ScanError(f"vừa quét {int((now - last) // 60)} phút trước, bỏ qua (tối thiểu 10 phút)")
    gap = st.get("last", 0) + MIN_GAP - now
    if gap > 0:
        time.sleep(gap)
    st.setdefault("players", {})[p["key"]] = time.time()
    st["last"] = time.time()
    st["requests"] = st.get("requests", 0) + 1
    _save_state(st)
    sid = 100 if content.season() == 10 else content.season() * 10
    url = (f"https://ap.tft.tools/player/stats2/{PLATFORM[p['region']]}/{urllib.parse.quote(p['name'])}/"
           f"{urllib.parse.quote(p['tag'])}/{sid}/{n}")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json",
                                               "Origin": "https://tactics.tools", "Referer": "https://tactics.tools/"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise ScanError(f"STOP: tactics.tools trả HTTP {e.code} (bị giới hạn). Dừng cả lượt quét, thử lại sau vài giờ.")
        if e.code >= 500:   # usually ONE player's page failing (mori jp1, 2026-12-08); scan_all stops after 2 in a row
            raise ScanError(f"SERVER: tactics.tools lỗi HTTP {e.code} với người này, bỏ qua")
        if e.code in (400, 404):
            raise ScanError(f"HTTP {e.code}: sai tên/tag/vùng, hoặc người chơi chưa có trận ở mùa này")
        raise ScanError(f"HTTP {e.code}")
    except ValueError:
        raise ScanError("dữ liệu trả về không đọc được")
    except Exception as e:
        raise ScanError(f"không kết nối được ({e})")


def is_current_set(units):
    s = str(content.season())
    keys = [u.get("id", "") for u in units]
    return bool(keys) and sum(1 for k in keys if s in k) >= len(keys) / 2


def board(info):
    return {"placement": info.get("placement"), "level": info.get("level"), "lastRound": info.get("lastRound"),
            "units": [{"key": u.get("id"), "star": u.get("tier"), "items": [i for i in (u.get("items2") or u.get("items") or []) if i]}
                      for u in info.get("units") or []],
            "traits": [{"key": t.get("name"), "count": t.get("numUnits"), "tier": t.get("currentTier")} for t in info.get("traits") or []]}


def load_db(fresh=False):
    """Readers (trends, group_matches) share one parsed copy until the file changes: never mutate or save it.
    Writers (scan_all) pass fresh=True for their own copy."""
    if fresh:
        return load_json(DB, {"version": 1, "matches": {}, "players": {}, "log": []})
    m = DB.stat().st_mtime if DB.exists() else 0
    if _DBC.get("m") != m:
        _DBC.update(m=m, db=load_json(DB, {"version": 1, "matches": {}, "players": {}, "log": []}), day={})
        _DBC.pop("latest", None)
    return _DBC["db"]


_DBC = {}


def save_db(db):
    DB.parent.mkdir(parents=True, exist_ok=True)
    tmp = DB.with_suffix(".tmp")
    tmp.write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(DB)


def scan_player(db, p, raw):
    stat = Counter()
    info = raw.get("playerInfo") or {}
    league = info.get("rankedLeague") or []
    db["players"][p["key"]] = {"name": p["name"], "tag": p["tag"], "region": p["region"], "url": p["url"],
                               "league": league[0] if league else "", "lp": league[1] if len(league) > 1 else None,
                               "lastScan": datetime.now().isoformat(timespec="seconds")}
    for m in raw.get("matches") or []:
        stat["seen"] += 1
        mid, inf = m.get("id"), m.get("info") or {}
        if not mid or not inf.get("units"):
            stat["empty"] += 1
            continue
        if m.get("queueId") != RANKED:
            stat["notRanked"] += 1
            continue
        if not is_current_set(inf["units"]):
            stat["oldSet"] += 1
            continue
        rec = db["matches"].get(mid)
        if rec and p["key"] in rec["boards"]:
            stat["dup"] += 1
            continue
        if not rec:
            rec = db["matches"][mid] = {"id": mid, "time": m.get("dateTime"), "patch": m.get("patch"), "boards": {}}
            stat["new"] += 1
        else:
            stat["sharedLobby"] += 1      # another tracked player was in this match: same match id, second board
        b = board(inf)
        b["lpDiff"] = m.get("lpDiff")
        rec["boards"][p["key"]] = b
    return stat


def scan_all(log=print, should_stop=lambda: False, top=True):
    if top:     # Nate 2026-12-10: every scan first pulls the global top N into the list (1 request)
        try:
            s = sync_top()
            log(f"Top {TOP_N} tactics.tools: +{s['added']} người mới, bỏ {s['dropped']} người đã rớt top "
                f"(chưa ghi chú) · danh sách {s['total']} người.")
        except ScanError as e:
            log(f"Không lấy được top {TOP_N} ({e}): quét danh sách đang có.")
    links = config()["links"]
    if not links:
        raise ScanError("Chưa có người chơi nào (admin > Cài đặt > Người chơi theo dõi).")
    db = load_db(fresh=True)
    # longest-unscanned first: one player whose page fails can no longer starve everyone listed after them
    last = lambda l: ((db.get("players") or {}).get((parse_player(l["url"]) or {}).get("key"), {}) or {}).get("lastScan") or ""
    links = sorted(links, key=last)
    total, rows, server_err, same = Counter(), [], 0, 0
    for i, link in enumerate(links, 1):
        if should_stop():
            break
        p = parse_player(link["url"])
        if not p:
            log(f"[{i}/{len(links)}] link sai dạng, bỏ qua: {link['url']}")
            continue
        label = f"{p['name']}#{p['tag']} ({p['region'].upper()})"
        # the leaderboard's game count did not move since this player's last scan -> no new ranked match, no request
        games, known = link.get("games"), ((db.get("players") or {}).get(p["key"]) or {}).get("lbGames")
        done = ((db.get("players") or {}).get(p["key"]) or {}).get("full")
        if games is not None and games == known and done:    # never backfilled yet -> one full request anyway
            same += 1
            continue
        full = not done or (
            games is not None and known is not None and games - known >= GAP_FULL)
        try:
            st = scan_player(db, p, fetch(p, FULL if full else 50))
            db["players"][p["key"]]["full"] = True
            if games is not None:
                db["players"][p["key"]]["lbGames"] = games
            save_db(db)
        except ScanError as e:
            log(f"[{i}/{len(links)}] {label}: {e}")
            rows.append({"player": label, "error": str(e)})
            server_err = server_err + 1 if str(e).startswith("SERVER") else 0
            if str(e).startswith("STOP"):
                break
            if server_err >= 2:
                log("2 người liên tiếp bị lỗi máy chủ tactics.tools: dừng lượt quét, thử lại sau.")
                break
            continue
        server_err = 0
        total.update(st)
        rows.append({"player": label, **st})
        log(f"[{i}/{len(links)}] {label}: {st['seen']} trận, {st['new']} mới · {st['dup']} trùng · "
            f"{st['notRanked']} không phải rank" + (f" · {st['sharedLobby']} cùng trận với người đang theo dõi" if st["sharedLobby"] else "")
            + (f" · {st['oldSet']} mùa cũ" if st["oldSet"] else ""))
    if same:
        log(f"{same} người chưa đánh thêm trận nào từ lần quét trước (theo bảng xếp hạng): bỏ qua, không gọi API.")
    summary = {"at": datetime.now().isoformat(timespec="seconds"), "players": rows, **total,
               "totalMatches": len(db["matches"]), "unchanged": same}
    db["log"] = ([summary] + db.get("log", []))[:60]
    db["lastScan"] = summary["at"]
    save_db(db)
    return summary


def due():
    """True when the automatic scan (on admin start) should run."""
    if not config()["links"]:
        return False
    last = load_db().get("lastScan")
    return not last or datetime.now() - datetime.fromisoformat(last) > timedelta(hours=AUTO_EVERY_H)


# ------------------------------------------------------------------ classification + trends
def _cls_state(rules):
    """Per tft.json load + rules: comp unit sets and the memo of classified boards ((match id, player) -> key).
    2026-12-10: classifying 1 049 boards took ~400 ms per filter change (content.data() stats tft.json on every
    unit lookup); the memo lives inside the loaded tft.json dict, so a new datatft download drops it by itself."""
    d = content.data()
    sig = json.dumps(rules, sort_keys=True)
    st = d.get("_procls")
    if not st or st["sig"] != sig:
        st = d["_procls"] = {"sig": sig, "memo": {}, "idx": unit_index(),
                             "comps": [(c["id"], s) for c in d["comps"] if (s := {x["id"] for x in c["board"]})]}
    return st


def classify(b, rules, st=None):
    st = st or _cls_state(rules)
    by_key, by_norm = st["idx"]
    uo = lambda k: by_key.get(k) or by_norm.get(_norm(k))
    ids = {u["id"] for u in (uo(x["key"]) for x in b["units"]) if u}
    best, best_pct = None, 0.0
    for cid, cu in st["comps"]:
        pct = len(ids & cu) / len(cu)
        if pct > best_pct:
            best, best_pct = cid, pct
    if best is not None and best_pct * 100 >= rules["match_pct"]:
        return f"c:{best}"
    carry = max(b["units"], key=lambda x: (len(x["items"]), (uo(x["key"]) or {}).get("cost", 0), x["star"] or 0), default=None)
    trait = max((t for t in b["traits"] if (t["tier"] or 0) > 0), key=lambda t: (t["tier"], t["count"]), default=None)
    cu = uo(carry["key"]) if carry else None
    return f"o:{cu['id'] if cu else '-'}:{trait['key'] if trait else '-'}"


def classifier(rules):
    """key_of(match, player key, board) with the shared memo."""
    st = _cls_state(rules)
    memo = st["memo"]

    def key_of(m, pk, b):
        k = (m["id"], pk)
        if k not in memo:
            memo[k] = classify(b, rules, st)
        return memo[k]
    return key_of


def group_title(key):
    if key.startswith("c:"):
        c = content.idx()["C"].get(int(key[2:]))
        return (content.comp_title(c), c["tier"], c["carry"]) if c else ("(đội đã bị datatft gỡ)", "", None)
    _, uid, tkey = key.split(":", 2)
    u = content.idx()["U"].get(uid)
    name = (u["name"] if u else "?") + ("" if tkey == "-" else " " + content.trait_vi(tkey))
    return ("Off-meta · " + name.upper(), "", u["id"] if u else None)


def pset(patch):
    """patch filter -> set of patch codes or None. One code (int) or several (tuple / list, Nate 2026-12-20: pick
    19.2 + 19.2a together while the new hotfix has few games)."""
    if not patch:
        return None
    return {int(x) for x in patch} if isinstance(patch, (tuple, list, set, frozenset)) else {int(patch)}


def _boards(db, since=None, until=None, region="", player="", patch=None):
    ps = pset(patch)
    for m in db["matches"].values():
        t = (m.get("time") or 0) / 1000
        if since and t < since or until and t >= until or ps and m.get("patch") not in ps:
            continue
        for pk, b in m["boards"].items():
            if region and not pk.startswith(region.lower() + "/") or player and pk != player:
                continue
            yield m, pk, b


def _latest(db):
    if db is _DBC.get("db") and "latest" in _DBC:
        return _DBC["latest"]
    v = max((m.get("patch") or 0 for m in db["matches"].values()), default=0)
    if db is _DBC.get("db"):
        _DBC["latest"] = v
    return v


# Game patch -> TFT patch: one game patch = one TFT patch inside a set, so the gap is fixed. Anchor (Nate 2026-12-16):
# game 16.24 = TFT 19.1 (Set 19 launch). Reading the gap from datatft's meta patch was wrong while datatft lagged
# (19.2 games were labelled '19.1'). A new set or major: add its anchor here.
PATCH_ANCHOR = {16: (24, 19, 1)}    # game major: (game minor, TFT major, TFT minor)


def patch_label(p, db=None):
    """tactics.tools patch code -> the TFT name Nate reads on datatft / MetaTFT. 16243 = game 16.24 + hotfix 3 -> '19.1c'.
    Several codes -> '19.2 + 19.2a' (oldest first)."""
    if isinstance(p, (tuple, list, set, frozenset)):
        return " + ".join(patch_label(x, db) for x in sorted(p)) if p else "?"
    if not (isinstance(p, int) and p > 1000):
        return str(p or "?")
    major, minor, fix = p // 1000, p % 1000 // 10, p % 10
    letter = chr(96 + fix) if fix else ""      # 0 = launch, 2 = b, 3 = c
    a = PATCH_ANCHOR.get(major)
    if a and minor >= a[0]:
        return f"{a[1]}.{a[2] + minor - a[0]}{letter}"
    return f"{major}.{minor}{letter}"


def _day(m):
    """Local calendar day of a match ('YYYY-MM-DD'), memoised with the shared db copy."""
    memo = _DBC.setdefault("day", {})
    d = memo.get(m["id"])
    if d is None:
        d = memo[m["id"]] = datetime.fromtimestamp((m.get("time") or 0) / 1000).strftime("%Y-%m-%d")
    return d


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def scope(p, default="3"):
    """Filter params as they travel through the admin (query string or a saved draft) -> (days, patch, dates).
    days: float or 'patch' (whole patch: the chosen one, else the newest); patch: int code or None;
    dates: local days picked on the bar chart (they replace days)."""
    d = str(p.get("days") or default)
    days = "patch" if d == "patch" else float(d)
    pt = p.get("patch") or ""
    pt = [str(x) for x in pt] if isinstance(pt, (list, tuple)) else str(pt).split(",")
    pt = tuple(sorted({int(x) for x in (y.strip() for y in pt) if x.isdigit()}))
    dates = p.get("dates") or []
    if isinstance(dates, str):
        dates = dates.split(",")
    return days, (pt[0] if len(pt) == 1 else pt or None), sorted({x.strip() for x in dates if DATE_RE.match(x.strip())})


def scope_label(p, default="3"):
    """Words for captions / voice: '3 ngày qua', 'phiên bản 19.1c', 'ngày 9/12', '7 ngày qua ở bản 19.1c'."""
    days, patch, dates = scope(p, default)
    db = load_db()
    pl = patch_label(patch or _latest(db), db)
    dm = lambda s: f"{int(s[8:])}/{int(s[5:7])}"
    if dates:
        ds = [datetime.strptime(x, "%Y-%m-%d") for x in dates]
        run = all((b - a).days == 1 for a, b in zip(ds, ds[1:]))
        base = (f"ngày {dm(dates[0])}" if len(dates) == 1 else
                f"ngày {dm(dates[0])}–{dm(dates[-1])}" if run else "ngày " + ", ".join(dm(x) for x in dates))
        return base + (f" ở bản {pl}" if patch else "")
    if days == "patch":
        return f"phiên bản {pl}"
    base = {1: "24 giờ qua"}.get(days, f"{days:g} ngày qua")
    return base + (f" ở bản {pl}" if patch else "")


def select(db, days, region="", player="", patch=None, dates=None):
    """Boards in the filter. dates (chart days) win over days; 'patch' days = the patch (or the newest) as a whole."""
    if days == "patch" and not patch:
        patch = _latest(db)
    if dates:
        ds = set(dates)
        return [r for r in _boards(db, region=region, player=player, patch=patch) if _day(r[0]) in ds]
    if days == "patch":
        return list(_boards(db, region=region, player=player, patch=patch))
    return list(_boards(db, time.time() - float(days) * 86400, None, region, player, patch))


def trends(days=3, region="", player="", patch=None, dates=None):
    db, rules, ppl = load_db(), config()["rules"], people()
    now = time.time()
    latest_patch = _latest(db)
    rows = select(db, days, region, player, patch, dates)
    in_scope = {(m["id"], pk) for m, pk, _ in rows}
    if days == "patch" or dates or patch:      # "▲ so với kỳ trước" only means something for a plain time window
        prev_rows = []
    else:
        days = float(days)
        since = now - days * 86400
        prev_rows = list(_boards(db, since - days * 86400, since, region, player))
    spam_rows = list(_boards(db, now - rules["spam_days"] * 86400, None, region, player))
    day0 = (datetime.now() - timedelta(days=13)).replace(hour=0, minute=0, second=0, microsecond=0)
    series_rows = list(_boards(db, day0.timestamp(), None, region, player))
    key_of = classifier(rules)
    # patch chips: every patch with boards for this region / player, newest first, + when it started (any region)
    pstart, pn = {}, Counter()
    for m in db["matches"].values():
        pc = m.get("patch")
        if pc:
            pstart[pc] = min(pstart.get(pc, m["time"] or 0), m["time"] or 0)
    for m, pk, b in _boards(db, region=region, player=player):
        if m.get("patch"):
            pn[m["patch"]] += 1
    patches = [{"code": pc, "label": patch_label(pc, db), "start": pstart[pc], "n": pn[pc]}
               for pc in sorted(pstart, reverse=True) if pn[pc] or pc in (pset(patch) or ())]

    groups = defaultdict(lambda: {"n": 0, "place": 0, "top4": 0, "top1": 0, "pros": set(), "prev": 0, "spamN": 0,
                                  "spamPros": set(), "days": [0] * 14, "split": [[0, 0, 0] for _ in range(14)],
                                  "by": {}})

    def bucket(pl):  # 0 = 1st, 1 = 2nd-4th, 2 = 5th-8th
        return 0 if pl == 1 else 1 if pl <= 4 else 2

    def per(g, pk):
        return g["by"].setdefault(pk, {"n": 0, "place": 0, "top4": 0, "top1": 0,
                                       "days": [[0, 0, 0] for _ in range(14)]})

    for m, pk, b in rows:
        g = groups[key_of(m, pk, b)]
        pl = b["placement"] or 8
        for t in (g, per(g, pk)):
            t["n"] += 1
            t["place"] += pl
            t["top4"] += pl <= 4
            t["top1"] += pl == 1
        g["pros"].add(pk)
    for m, pk, b in prev_rows:
        k = key_of(m, pk, b)
        if k in groups:
            groups[k]["prev"] += 1
    for m, pk, b in spam_rows:
        k = key_of(m, pk, b)
        if k in groups:
            groups[k]["spamN"] += 1
            groups[k]["spamPros"].add(pk)
    total_days, scope_days = [0] * 14, [0] * 14
    want_patch = pset(patch) or ({latest_patch} if days == "patch" else None)
    for m, pk, b in series_rows:
        i = (datetime.fromtimestamp(m["time"] / 1000) - day0).days
        if 0 <= i < 14:
            total_days[i] += 1
            scope_days[i] += (m["id"], pk) in in_scope
            k = key_of(m, pk, b)
            if k in groups and (not want_patch or m.get("patch") in want_patch):   # card bars: 14 days of the patch
                g, j = groups[k], bucket(b["placement"] or 8)
                g["days"][i] += 1
                g["split"][i][j] += 1
                per(g, pk)["days"][i][j] += 1
    players = db.get("players", {})
    out = []
    for k, g in groups.items():
        title, tier, carry = group_title(k)
        avg = g["place"] / g["n"]
        flags = []
        if len(g["spamPros"]) >= rules["spam_pros"] and g["spamN"] >= rules["spam_games"]:
            flags.append("spam")
        if k.startswith("o:") and g["n"] >= rules["offmeta_games"] and avg <= rules["offmeta_place"]:
            flags.append("offmeta")
        if g["n"] >= rules["verified_games"] and avg <= rules["verified_place"]:
            flags.append("verified")
        out.append({"key": k, "title": title, "tier": tier, "carry": carry, "meta": k.startswith("c:"),
                    "compId": int(k[2:]) if k.startswith("c:") else None, "n": g["n"], "avg": round(avg, 2),
                    "top4": round(100 * g["top4"] / g["n"]), "top1": round(100 * g["top1"] / g["n"]),
                    "pros": sorted(shown(p, players.get(p, {}), ppl) for p in g["pros"]), "prev": g["prev"],
                    "champs": sorted(shown(p, players.get(p, {}), ppl) for p in g["pros"] if (ppl.get(p) or {}).get("champ")),
                    "days": g["days"], "split": g["split"], "flags": flags,
                    "byPlayer": sorted(({"key": p, "name": shown(p, players.get(p, {}), ppl), "n": v["n"],
                                         "avg": round(v["place"] / v["n"], 2) if v["n"] else None,
                                         "top4": round(100 * v["top4"] / v["n"]) if v["n"] else None,
                                         "top1": round(100 * v["top1"] / v["n"]) if v["n"] else None,
                                         "days": v["days"]} for p, v in g["by"].items() if v["n"]),
                                       key=lambda r: (-r["n"], r["name"].lower()))})
    out.sort(key=lambda r: (-r["n"], r["avg"]))
    return {"days": days, "region": region, "player": player, "rules": rules, "groups": out, "boards": len(rows),
            "matches": len({m["id"] for m, _, _ in rows}), "prevBoards": len(prev_rows),
            "series": {"start": day0.strftime("%Y-%m-%d"), "startMs": int(day0.timestamp() * 1000), "total": total_days,
                       "scope": scope_days},
            "patch": patch_label(latest_patch, db), "latestPatch": latest_patch, "patches": patches,
            "scope": {"patch": patch, "dates": dates or [],
                      "label": scope_label({"days": days, "patch": patch, "dates": dates or []})},
            "lastScan": db.get("lastScan"), "log": db.get("log", [])[:10],
            # focus players first (Nate 2026-12-10), then by name; rank = global # from the last leaderboard pull
            "players": [{"key": k, **v, "name": shown(k, v, ppl), "riot": v["name"], "champ": (ppl.get(k) or {}).get("champ", False),
                         "focus": (ppl.get(k) or {}).get("focus", False), "rank": (ppl.get(k) or {}).get("rank")}
                        for k, v in sorted(players.items(), key=lambda kv: (not (ppl.get(kv[0]) or {}).get("focus"),
                                                                           shown(kv[0], kv[1], ppl).lower()))],
            "totalMatches": len(db["matches"]), "autoHours": AUTO_EVERY_H}


def league_vi(league):
    """'GRANDMASTER I' -> 'Đại Cao Thủ' (no division above Diamond), 'DIAMOND II' -> 'Kim Cương II'."""
    parts = str(league or "").upper().split()
    if not parts or parts[0] not in LEAGUE_VI:
        return ""
    return LEAGUE_VI[parts[0]] + (" " + parts[1] if len(parts) > 1 and parts[0] not in ("CHALLENGER", "GRANDMASTER", "MASTER") else "")


def unit_of_id(uid):
    return content.idx()["U"].get(str(uid)) or {}


def player_form(ms, pk, last=30):
    """Stats of ONE player on one comp from group_matches() rows (any order): totals over every game + the latest
    `last` games oldest -> newest. None when the player has fewer than FORM_MIN games."""
    mine = sorted((m for m in ms if m.get("pk") == pk), key=lambda m: m["time"] or 0)
    if len(mine) < FORM_MIN:
        return None
    pi = load_db().get("players", {}).get(pk, {})
    IK = {i["key"]: i["id"] for i in content.data()["items"]}
    n = len(mine)
    lps = [m["lpDiff"] for m in mine if m.get("lpDiff") is not None]
    return {"pk": pk, "player": mine[-1]["player"], "region": mine[-1]["region"], "league": league_vi(pi.get("league")),
            "lp": pi.get("lp"), "n": n, "top4": round(100 * sum((m["placement"] or 8) <= 4 for m in mine) / n),
            "top1": round(100 * sum(m["placement"] == 1 for m in mine) / n),
            "avg": round(sum(m["placement"] or 8 for m in mine) / n, 2), "lpSum": sum(lps) if lps else None,
            # match-history rows like tactics.tools (Nate 2026-12-12): level + board (cheap -> dear, stars, finished items)
            "games": [{"place": m["placement"], "lp": m.get("lpDiff"), "level": m.get("level"),
                       "units": sorted(({"id": u["id"], "star": u["star"],
                                         "items": [IK[k] for k in u.get("itemKeys", []) if k in IK and "Component" not in k][:3]}
                                        for u in m["units"] if u.get("id")),
                                       key=lambda u: (unit_of_id(u["id"]).get("cost", 0), unit_of_id(u["id"]).get("name", "")))[:10]}
                      for m in mine[-last:]]}


def radar(region="", patch=None):
    """🎯 Radar spam: (player, comp) pairs in the newest patch with >= radar_games boards and top 4 >= radar_top4 %
    or top 1 >= radar_top1 %. Best LP first. Only the tracked players (same data as the trend cards)."""
    db, rules = load_db(), config()["rules"]
    key_of, players, ppl = classifier(rules), db.get("players", {}), people()
    g = defaultdict(list)
    for m, pk, b in select(db, "patch", region, patch=patch):
        g[(pk, key_of(m, pk, b))].append((m, b))
    rows = []
    for (pk, key), mb in g.items():
        n = len(mb)
        if n < rules["radar_games"]:
            continue
        t4 = round(100 * sum((b["placement"] or 8) <= 4 for _, b in mb) / n)
        t1 = round(100 * sum(b["placement"] == 1 for _, b in mb) / n)
        if t4 < rules["radar_top4"] and t1 < rules["radar_top1"]:
            continue
        pi = players.get(pk, {})
        lps = [b["lpDiff"] for _, b in mb if b.get("lpDiff") is not None]
        title = group_title(key)[0]
        rows.append({"pk": pk, "player": shown(pk, pi, ppl), "region": pi.get("region", "").upper(), "url": pi.get("url"),
                     "league": league_vi(pi.get("league")), "lp": pi.get("lp"), "key": key, "title": title,
                     "compId": int(key[2:]) if key.startswith("c:") else None, "n": n, "top4": t4, "top1": t1,
                     "avg": round(sum(b["placement"] or 8 for _, b in mb) / n, 2), "lpSum": sum(lps) if lps else None,
                     "last": max(m["time"] or 0 for m, _ in mb),
                     "places": [b["placement"] for m, b in sorted(mb, key=lambda x: x[0]["time"] or 0)][-10:]})
    rows.sort(key=lambda r: (-(r["lpSum"] or 0), -r["n"]))
    return {"patch": patch_label(patch or _latest(db), db), "games": rules["radar_games"], "top4": rules["radar_top4"], "top1": rules["radar_top1"],
            "rows": rows}


FAME_MIN = 5


def fame_badge(pk):
    """Title said before a famous name (Quý 2026-12-29): 🏆 CKTG -> 'Nhà vô địch thế giới', the #1 by LP of its
    server among the scanned players -> 'Top 1 server XX', else ''."""
    if (people().get(pk) or {}).get("champ"):
        return "Nhà vô địch thế giới"
    players = load_db().get("players", {})
    me = players.get(pk) or {}
    rg = me.get("region")
    if rg and me.get("lp") is not None and all((v.get("lp") or 0) <= me["lp"] for v in players.values() if v.get("region") == rg):
        return f"Top 1 server {rg.upper()}"
    return ""


def fame_radar(region="", days=7, min_games=FAME_MIN):
    """📣 Pro nổi tiếng (Quý 2026-12-29: famous names get the views): for each player marked 📣 Nổi tiếng or 🏆 CKTG,
    plus the #1 (by LP) of each server, the comp played most in the last `days` days (>= min_games boards).
    Honest numbers: rows carry lpSum so the reel wording follows the real result (leo rank / đang thử)."""
    db, rules = load_db(), config()["rules"]
    key_of, players, ppl = classifier(rules), db.get("players", {}), people()
    top1 = {}
    for pk, pi in players.items():
        rg = pi.get("region")
        if rg and (pi.get("lp") or 0) > (players.get(top1.get(rg), {}).get("lp") or -1):
            top1[rg] = pk
    top1_of = {pk: rg for rg, pk in top1.items()}
    picked = {pk for pk, v in ppl.items() if v.get("fame") or v.get("champ")} | set(top1_of)
    g = defaultdict(list)
    for m, pk, b in select(db, days, region):
        if pk in picked:
            g[pk].append((m, b))
    rows = []
    for pk, mb in g.items():
        by = defaultdict(list)
        for m, b in mb:
            by[key_of(m, pk, b)].append((m, b))
        key, cm = max(by.items(), key=lambda kv: (len(kv[1]), max(m["time"] or 0 for m, _ in kv[1])))
        n = len(cm)
        if n < min_games:
            continue
        pi, pp = players.get(pk, {}), ppl.get(pk, {})
        lps = [b["lpDiff"] for _, b in cm if b.get("lpDiff") is not None]
        badge = ("Nhà vô địch thế giới" if pp.get("champ") else
                 f"Top 1 server {pi.get('region', '').upper()}" if pk in top1_of else "")
        rows.append({"pk": pk, "player": shown(pk, pi, ppl), "region": pi.get("region", "").upper(), "url": pi.get("url"),
                     "league": league_vi(pi.get("league")), "lp": pi.get("lp"), "badge": badge,
                     "fame": bool(pp.get("fame")), "champ": bool(pp.get("champ")), "top1": pk in top1_of,
                     "games": len(mb), "key": key, "title": group_title(key)[0],
                     "compId": int(key[2:]) if key.startswith("c:") else None, "n": n,
                     "share": round(100 * n / len(mb)),
                     "top4": round(100 * sum((b["placement"] or 8) <= 4 for _, b in cm) / n),
                     "avg": round(sum(b["placement"] or 8 for _, b in cm) / n, 2), "lpSum": sum(lps) if lps else None,
                     "last": max(m["time"] or 0 for m, _ in cm),
                     "places": [b["placement"] for m, b in sorted(cm, key=lambda x: x[0]["time"] or 0)][-10:]})
    # famous names first (CKTG, then 📣), then the server #1s; inside a group most games of that comp first
    rows.sort(key=lambda r: (not r["champ"], not r["fame"], -r["n"]))
    noshow = sorted(shown(pk, players.get(pk, {}), ppl) for pk in picked if pk not in {r["pk"] for r in rows}
                    and (ppl.get(pk, {}).get("fame") or ppl.get(pk, {}).get("champ")))
    return {"days": days, "min": min_games, "rows": rows, "quiet": noshow}


ART_GROUP = "Tạo tác (Ornn)"


EMB_GROUP = "Ấn"

# 🎩 Mũ & Kiếm (Nate 2026-12-13): Rabadon + Deathblade, normal and radiant counted as one (a prismatic augment makes
# them stack); per-match augments are not in the data, so this only shows who holds them and how they place
STACK_GROUP = "Mũ & Kiếm"
STACK = {"DA_RabadonsDeathcap": "DA_RabadonsDeathcap", "DA_RabadonsDeathcap_Radiant": "DA_RabadonsDeathcap",
         "DA_Deathblade": "DA_Deathblade", "DA_DeathbladeRadiant": "DA_Deathblade"}


def _emb_name(it):
    """'Ấn <tộc hệ VN>' via content.items_vi (TFT_Emblem_CHANGEME is Riot's key for the Prodigy emblem)."""
    return (content.items_vi([it["id"]]) or [it["name"]])[0]


def _art_boards(region="", group=ART_GROUP, patch=None):
    """{(item key, unit key): [(match, pk, board)]} for the newest patch + {unit key: [(placement, has_item)]}
    for the items of one group (Ornn artifacts or emblems)."""
    db = load_db()
    canon = (STACK if group == STACK_GROUP else
             {i["key"]: i["key"] for i in content.data()["items"] if i.get("group") == group})
    pairs, per_unit = defaultdict(list), defaultdict(list)
    for m, pk, b in select(db, "patch", region, patch=patch):
        for u in b["units"]:
            mine = [canon[k] for k in u["items"] if k in canon]
            per_unit[u["key"]].append((b["placement"] or 8, bool(mine)))
            for k in set(mine):
                pairs[(k, u["key"])].append((m, pk, b))
    return db, pairs, per_unit


def _art_row(db, ak, uk, mb, per_unit, key_of, group=ART_GROUP):
    import artifact_desc
    IK = {i["key"]: i for i in content.data()["items"]}
    it, u = IK.get(ak), unit_of(uk)
    if not it or not u:
        return None
    n = len(mb)
    pl = [b["placement"] or 8 for _, _, b in mb]
    other = [p for p, has in per_unit[uk] if not has]
    t4 = round(100 * sum(p <= 4 for p in pl) / n)
    t4o = round(100 * sum(p <= 4 for p in other) / len(other)) if other else None
    comps = Counter(key_of(m, pk, b) for m, pk, b in mb)
    C = content.idx()["C"]
    # the comp the reel teaches must have the holder on its board (Seraphine + Đá Hắc Hóa is classified 'JAX' in
    # half the games but datatft's Jax board has no Seraphine) -> most common key whose board holds the unit
    has = lambda k: not k.startswith("c:") or any(str(e["id"]) == str(u["id"]) for e in (C.get(int(k[2:])) or {}).get("board", []))
    key = next((k for k, _ in comps.most_common() if has(k)), comps.most_common(1)[0][0])
    friends = Counter(k for _, _, b in mb for x in b["units"] if x["key"] == uk for k in x["items"]
                      if k in IK and k != ak and "Component" not in k and IK[k].get("group") != group and k not in STACK)
    lps = [b["lpDiff"] for _, _, b in mb if b.get("lpDiff") is not None]
    d = artifact_desc.load().get(it["id"], {}) if group == ART_GROUP else {}
    name = d.get("name") or (_emb_name(it) if group == EMB_GROUP else it.get("vn") or it["name"])
    # the pro who builds it most (emblems are crafted on purpose, so one player can spam them)
    tp, tpn = Counter(pk for _, pk, _ in mb).most_common(1)[0]
    rad = sum(1 for _, _, b in mb for x in b["units"] if x["key"] == uk and any(k != ak and STACK.get(k) == ak for k in x["items"]))
    pi = db.get("players", {}).get(tp, {})
    return {"item": it["id"], "itemKey": ak, "name": name, "img": it.get("img"),
            "desc": d.get("desc", ""), "unit": u["id"], "unitName": u["name"], "cost": u.get("cost"), "radiant": rad, "n": n, "pros": len({pk for _, pk, _ in mb}),
            "top4": t4, "top4wo": t4o, "lift": None if t4o is None else t4 - t4o,
            "top1": round(100 * sum(p == 1 for p in pl) / n), "avg": round(sum(pl) / n, 2),
            "level": round(sum(b.get("level") or 0 for _, _, b in mb) / n, 1), "lpSum": sum(lps) if lps else None,
            "key": key, "title": group_title(key)[0], "compId": int(key[2:]) if key.startswith("c:") else None,
            "keyShare": round(100 * comps[key] / n),
            "friends": [IK[k]["id"] for k, c in friends.most_common(2) if c >= 2],
            "topPro": shown(tp, pi, people()), "topProRegion": pi.get("region", "").upper(), "topProN": tpn,
            "last": max(m["time"] or 0 for m, _, _ in mb)}


def artifact_radar(region="", patch=None):
    """💎 Radar tạo tác (Nate 2026-12-12): one pro rarely sees the same Ornn artifact 7+ times in a patch (it is random),
    so the signal is per (artifact, holder) over ALL tracked pros in the newest patch: >= art_games boards, >= art_pros
    different pros, top 4 with the artifact vs the same unit without it differs by >= art_lift points (strong or trap)."""
    rules = config()["rules"]
    db, pairs, per_unit = _art_boards(region, ART_GROUP, patch)
    key_of = classifier(rules)
    rows = []
    for (ak, uk), mb in pairs.items():
        if len(mb) < rules["art_games"] or len({pk for _, pk, _ in mb}) < rules["art_pros"]:
            continue
        r = _art_row(db, ak, uk, mb, per_unit, key_of)
        if r and r["lift"] is not None and abs(r["lift"]) >= rules["art_lift"]:
            rows.append(r)
    rows.sort(key=lambda r: -r["lift"])
    return {"patch": patch_label(patch or _latest(db), db), "games": rules["art_games"], "pros": rules["art_pros"],
            "lift": rules["art_lift"], "rows": rows}


def emblem_radar(region="", patch=None):
    """🔰 Radar ấn (Nate 2026-12-13): emblem + holder over ALL tracked pros in the newest patch, same test as the
    artifact radar (>= emb_games boards, >= emb_pros pros, top 4 with vs without it differs by >= emb_lift points).
    Emblems are crafted on purpose, so each row also names the pro who builds it most."""
    rules = config()["rules"]
    db, pairs, per_unit = _art_boards(region, EMB_GROUP, patch)
    key_of = classifier(rules)
    rows = []
    for (ak, uk), mb in pairs.items():
        if len(mb) < rules["emb_games"] or len({pk for _, pk, _ in mb}) < rules["emb_pros"]:
            continue
        r = _art_row(db, ak, uk, mb, per_unit, key_of, EMB_GROUP)
        if r and r["lift"] is not None and abs(r["lift"]) >= rules["emb_lift"]:
            rows.append(r)
    rows.sort(key=lambda r: -r["lift"])
    return {"patch": patch_label(patch or _latest(db), db), "games": rules["emb_games"], "pros": rules["emb_pros"],
            "lift": rules["emb_lift"], "rows": rows}


def stack_radar(region="", patch=None):
    """🎩 Mũ & Kiếm: every (item, holder) pair with >= stack_games boards and >= stack_pros pros in the newest patch,
    no lift threshold (the point is spotting cheap holders; the admin filters by unit cost, 1-4 gold by default)."""
    rules = config()["rules"]
    db, pairs, per_unit = _art_boards(region, STACK_GROUP, patch)
    key_of = classifier(rules)
    rows = []
    for (ak, uk), mb in pairs.items():
        if len(mb) < rules["stack_games"] or len({pk for _, pk, _ in mb}) < rules["stack_pros"]:
            continue
        r = _art_row(db, ak, uk, mb, per_unit, key_of, STACK_GROUP)
        if r:
            rows.append(r)
    rows.sort(key=lambda r: -r["n"])
    return {"patch": patch_label(patch or _latest(db), db), "games": rules["stack_games"], "pros": rules["stack_pros"], "rows": rows}


def artifact_pair(item_id, unit_id, region="", group=ART_GROUP, patch=None):
    """One radar row (no thresholds) for the reel builder; group=EMB_GROUP for the emblem reel."""
    IK = {i["id"]: i["key"] for i in content.data()["items"]}
    db, pairs, per_unit = _art_boards(region, group, patch)
    ak = IK.get(str(item_id))
    for (k, uk), mb in pairs.items():
        if k == ak and (unit_of(uk) or {}).get("id") == str(unit_id):
            r = _art_row(db, k, uk, mb, per_unit, classifier(config()["rules"]), group)
            if r:
                r["patch"] = patch_label(patch or _latest(db), db)
            return r
    return None


def group_matches(key, days=3, region="", player="", patch=None, dates=None):
    return group_matches_many([key], days, region, player, patch, dates)[key]


def group_matches_many(keys, days=3, region="", player="", patch=None, dates=None):
    """group_matches() for several comp keys in ONE pass over the boards (Nate 2026-12-19: the TOP 100 pool asked
    group_matches 330 times, each re-reading every board -> 7-11 s per draft). -> {key: {key, title, matches}}"""
    db, rules = load_db(), config()["rules"]
    rows = select(db, days, region, player, patch, dates)
    key_of = classifier(rules)
    players, ppl = db.get("players", {}), people()
    want = set(keys)
    out = {k: [] for k in keys}
    for m, pk, b in rows:
        k = key_of(m, pk, b)
        if k not in want:
            continue
        pi = players.get(pk, {})
        units = []
        for x in sorted(b["units"], key=lambda x: -((unit_of(x["key"]) or {}).get("cost", 0))):
            u = unit_of(x["key"])
            units.append({"id": u["id"] if u else None, "name": u["name"] if u else x["key"], "star": x["star"],
                          "items": len(x["items"]), "itemKeys": x["items"]})
        out[k].append({"match": m["id"], "time": m["time"], "patch": patch_label(m.get("patch"), db), "player": shown(pk, pi, ppl),
                       "pk": pk,
                       "champ": (ppl.get(pk) or {}).get("champ", False),
                       "region": pi.get("region", "").upper(), "placement": b["placement"], "level": b["level"],
                       "lpDiff": b.get("lpDiff"), "units": units, "traits": b.get("traits", []),
                       "url": f"{pi.get('url', '')}/{m['id']}" if pi.get("url") else None})
    for k in keys:
        out[k].sort(key=lambda r: -(r["time"] or 0))
    return {k: {"key": k, "title": group_title(k)[0], "matches": out[k]} for k in keys}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "trends"
    if cmd == "top":
        print(json.dumps(sync_top(), ensure_ascii=False))
    elif cmd == "scan":
        try:
            print(json.dumps(scan_all(), ensure_ascii=False))
        except ScanError as e:
            print("ERROR:", e, file=sys.stderr)
            sys.exit(2)
    else:
        t = trends(sys.argv[2] if len(sys.argv) > 2 else 3)
        print(f"{t['boards']} bàn cờ / {t['matches']} trận, patch {t['patch']}, quét lần cuối {t['lastScan']}")
        for g in t["groups"][:25]:
            print(f"{g['n']:>3}  TB {g['avg']:<5} top4 {g['top4']:>3}%  {','.join(g['flags']):<22} {g['title']}  [{', '.join(g['pros'])}]")
