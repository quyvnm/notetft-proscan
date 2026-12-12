"""One cloud scan (GitHub Actions, every 3 h): same code as the admin's 'Quét' button (tools/pro_scan.py, copied
from the studio), then writes out/ = what the data branch holds: pro_matches.json.gz, pros.json, status.json."""
import gzip
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))
import pro_scan  # noqa: E402

LIMIT = 35 * 60          # stop cleanly before the job timeout; the next run continues with whoever was not scanned
OUT = ROOT / "out"
lines, t0 = [], time.time()


def log(m):
    print(m, flush=True)
    lines.append(m)


status = {"ok": True}
try:
    s = pro_scan.scan_all(log, lambda: time.time() - t0 > LIMIT)
    status.update({k: s.get(k, 0) for k in ("new", "dup", "notRanked", "unchanged", "totalMatches")})
    status["errors"] = sum(1 for r in s.get("players", []) if r.get("error"))
    status["stopped"] = any("STOP" in str(r.get("error", "")) for r in s.get("players", []))
except pro_scan.ScanError as e:
    log(f"Lỗi: {e}")
    status.update(ok=False, error=str(e))

OUT.mkdir(exist_ok=True)
db = pro_scan.DB.read_bytes() if pro_scan.DB.exists() else b'{"version":1,"matches":{},"players":{},"log":[]}'
(OUT / "pro_matches.json.gz").write_bytes(gzip.compress(db, 9, mtime=0))
(OUT / "pros.json").write_bytes(pro_scan.PROS.read_bytes())
status.update(at=datetime.now(timezone.utc).isoformat(timespec="seconds"), seconds=int(time.time() - t0), log=lines[-80:])
(OUT / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"Xong sau {status['seconds']} giây.")
