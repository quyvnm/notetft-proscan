"""Lineup picture for a 🚀 Đội đang lên alert (tools/comp_radar.py): the 9 units with their cost colour, the item carries'
3 items, the numbers. Pillow only (runs in the cloud scan too); portraits / item icons come from the datatft CDN
URLs in the catalog (the same pictures the site shows), one download per picture, cached for the run.

  card(comp, window, cat, path) -> path (JPEG, 1200 px wide)
"""
import io
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

COST = {1: "#8a93a6", 2: "#2fbf71", 3: "#2f8cff", 4: "#b44dff", 5: "#f2b632", 6: "#ff5d8f", 7: "#ff5d8f"}
BG, INK, MUTED, GOLD, PANEL = "#0b0f1a", "#f4f6fb", "#9aa3b8", "#f2c14e", "#151b2c"
_FONTS = [Path(__file__).resolve().parent.parent / "brand" / "fonts", Path(__file__).resolve().parent.parent / "fonts"]
_IMG = {}


def _font(weight, size):
    for d in _FONTS:
        f = d / f"BeVietnamPro-{weight}.ttf"
        if f.exists():
            return ImageFont.truetype(str(f), size)
    return ImageFont.load_default(size)


def _pic(url, size):
    if not url:
        return None
    if url not in _IMG:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                _IMG[url] = Image.open(io.BytesIO(r.read())).convert("RGBA")
        except Exception:
            _IMG[url] = None
    im = _IMG[url]
    return im.resize((size, size), Image.LANCZOS) if im else None


def _dm(s):
    return f"{s[8:10]}/{s[5:7]}"


def card(c, w, cat, path):
    U, IM = cat["units"], cat.get("itemImg", {})
    board = c["board"][:10]
    items = {x["key"]: x for x in c["items"]}
    per = 5 if len(board) > 5 else len(board)
    rows = [board[:per], board[per:]] if len(board) > per else [board]
    W, S, GAP = 1200, 170, 46
    row_h = S + 44 + 62
    H = 250 + row_h * len(rows) + 120
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.text((60, 44), c.get("kicker") or "ĐỘI ĐANG LÊN · TOP 200", font=_font("Bold", 30), fill=GOLD)
    d.text((60, 86), c["title"], font=_font("ExtraBold", 54), fill=INK)
    stat = c.get("stat") or f"{c['n']} ván / 3 ngày   ·   Top 4 {c['top4']}%   ·   Top 1 {c['top1']}%   ·   Hạng TB {c['avg']:.2f}"
    d.text((60, 166), stat, font=_font("SemiBold", 30), fill=INK)
    d.text((60, 208), c.get("sub") or f"Đội cùng tầm: top 4 {c['baseTop4']}%   ·   {c['players']} người chơi", font=_font("Medium", 24), fill=MUTED)
    y = 270
    for r in rows:
        x = (W - (len(r) * S + (len(r) - 1) * GAP)) // 2
        for k in r:
            u = U[k]
            col = COST.get(u["cost"], COST[7])
            d.rounded_rectangle((x - 5, y - 5, x + S + 5, y + S + 5), 18, fill=col)
            p = _pic(u.get("img"), S)
            if p:
                mask = Image.new("L", (S, S), 0)
                ImageDraw.Draw(mask).rounded_rectangle((0, 0, S, S), 14, fill=255)
                im.paste(p, (x, y), mask)
            else:
                d.rounded_rectangle((x, y, x + S, y + S), 14, fill=PANEL)
            f = _font("Bold", 24 if len(u["name"]) <= 12 else 19)
            tw = d.textlength(u["name"], font=f)
            d.text((x + (S - tw) / 2, y + S + 10), u["name"], font=f, fill=INK)
            it = items.get(k)
            if it:
                ids = it.get("keys") or []
                isz = 50
                ix = x + (S - (len(ids) * isz + (len(ids) - 1) * 6)) // 2
                for ik in ids:
                    q = _pic(IM.get(ik), isz)
                    if q:
                        im.paste(q, (ix, y + S + 48), q)
                    ix += isz + 6
            x += S + GAP
        y += row_h
    foot = f"Top 200 · {_dm(w['from'])}–{_dm(w['to'])} · bản {w['patch']} · Sổ Tay TFT"
    d.text((60, H - 70), foot, font=_font("Medium", 24), fill=MUTED)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "JPEG", quality=86, optimize=True, progressive=True)   # ~5x lighter than PNG (7-day store)
    return path
