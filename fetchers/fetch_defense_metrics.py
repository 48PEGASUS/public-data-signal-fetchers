#!/usr/bin/env python3
"""Fetch keyless public defense / conflict series for Pegasus Sentinel.

Sources:
  - hormuz.now public status.json (CC BY 4.0; Strait of Hormuz AIS compilation)
  - Caldara–Iacoviello Geopolitical Risk Index Excel (matteoiacoviello.com)
  - Multpl.com delayed public valuation figures (also used as leftover gap metrics)
  - FRED IC4WSA (4-week average initial claims)

ACLED is not fetched (link-only until licensing for AI use is confirmed).
Never invent values. Official sites that return 403 to this fetcher are still
linked on the board; they are not marked as missing.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError

UA = "PegasusSentinelFetcher/1.0 (+https://jgbrowning.com)"
CTX = ssl.create_default_context()
HERE = Path(__file__).resolve().parent
OUT_DEFAULT = HERE / "data" / "defense_metrics_latest.json"
CT = timezone(timedelta(hours=-6))
HORMUZ_STATUS = "https://hormuz.now/status.json"
GPR_DAILY = "https://www.matteoiacoviello.com/gpr_files/data_gpr_daily_recent.xls"
GPR_MONTHLY = "https://www.matteoiacoviello.com/gpr_files/data_gpr_export.xls"
GPR_PAGE = "https://www.matteoiacoviello.com/gpr.htm"
XLRD_PY = os.environ.get("XLRD_PYTHON", sys.executable)  # a Python that has xlrd 1.2 installed


def now_ct() -> str:
    return datetime.now(CT).strftime("%Y-%m-%dT%H:%M:%S-06:00")


def fetch(url: str, timeout: int = 40) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return int(getattr(r, "status", 200) or 200), r.read()
    except HTTPError as e:
        return int(e.code), e.read() if e.fp else b""
    except Exception as e:
        return 0, str(e).encode()


def excel_date(n) -> str | None:
    try:
        from datetime import date, timedelta
        return (date(1899, 12, 30) + timedelta(days=int(float(n)))).isoformat()
    except Exception:
        return None


def parse_gpr_xls(path: Path, kind: str) -> dict:
    """Parse a GPR workbook with xlrd (system or helper venv)."""
    script = r'''
import json, sys, xlrd
from datetime import date, timedelta
path, kind = sys.argv[1], sys.argv[2]
wb = xlrd.open_workbook(path)
sh = wb.sheet_by_index(0)
headers = [str(sh.cell_value(0, c)).strip() for c in range(sh.ncols)]
def serial(n):
    try:
        return (date(1899, 12, 30) + timedelta(days=int(float(n)))).isoformat()
    except Exception:
        return None
if kind == "daily":
    # prefer the date column if present, else DAY yyyymmdd
    rows = []
    for r in range(1, sh.nrows):
        day = sh.cell_value(r, 0)
        gpr = sh.cell_value(r, headers.index("GPRD") if "GPRD" in headers else 2)
        try:
            if isinstance(day, str) and len(day) >= 8:
                obs = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
            else:
                dcol = headers.index("date") if "date" in headers else None
                obs = serial(sh.cell_value(r, dcol)) if dcol is not None else None
                if not obs and day:
                    s=str(int(float(day)))
                    if len(s)==8: obs=f"{s[:4]}-{s[4:6]}-{s[6:8]}"
            g = float(gpr)
        except Exception:
            continue
        if obs:
            rows.append((obs, g))
    if len(rows) < 2:
        print(json.dumps({"status":"unavailable","error":"no daily rows"})); sys.exit(0)
    print(json.dumps({"status":"ok","obs":rows[-1][0],"v":rows[-1][1],"pobs":rows[-2][0],"pv":rows[-2][1],"n":len(rows)}))
else:
    gi = headers.index("GPR") if "GPR" in headers else 1
    rows=[]
    for r in range(1, sh.nrows):
        obs = serial(sh.cell_value(r, 0))
        try:
            g=float(sh.cell_value(r, gi))
        except Exception:
            continue
        if obs:
            rows.append((obs,g))
    if len(rows) < 2:
        print(json.dumps({"status":"unavailable","error":"no monthly rows"})); sys.exit(0)
    print(json.dumps({"status":"ok","obs":rows[-1][0],"v":rows[-1][1],"pobs":rows[-2][0],"pv":rows[-2][1],"n":len(rows)}))
'''
    py = XLRD_PY if Path(XLRD_PY).exists() else sys.executable
    try:
        out = subprocess.check_output([py, "-c", script, str(path), kind], text=True, timeout=60)
        return json.loads(out.strip().splitlines()[-1])
    except Exception as e:
        return {"status": "unavailable", "error": f"GPR parse failed: {e}"}


def fetch_hormuz() -> dict:
    code, body = fetch(HORMUZ_STATUS, timeout=30)
    if code != 200:
        return {"status": "unavailable", "url": HORMUZ_STATUS, "error": f"HTTP {code}"}
    data = json.loads(body.decode("utf-8"))
    gen_ms = data.get("generatedAt") or (data.get("status") or {}).get("asOf")
    as_of = None
    as_of_label = None
    if gen_ms:
        dt = datetime.fromtimestamp(gen_ms / 1000, CT)
        as_of = dt.date().isoformat()
        as_of_label = dt.strftime("%a, %b %-d, %Y · %-I:%M %p CT")
    st = data.get("status") or {}
    last24 = data.get("last24h") or {}
    fleet = data.get("fleet") or {}
    return {
        "status": "ok",
        "url": HORMUZ_STATUS,
        "page": "https://hormuz.now/",
        "obs": as_of,
        "asOfLabel": as_of_label,
        "generatedAt": gen_ms,
        "xing24": last24.get("total"),
        "in24": last24.get("in"),
        "out24": last24.get("out"),
        "avg7d": data.get("avg7d"),
        "baseline": (data.get("baseline") or {}).get("daily"),
        "pct": st.get("pct"),
        "waitingOman": fleet.get("waitingOman"),
        "waitingGulf": fleet.get("waitingGulf"),
        "level": st.get("label"),
        "sublabel": st.get("sublabel"),
        "dayCount": st.get("dayCount"),
        "crisisStart": st.get("crisisStart"),
        "license": data.get("license"),
        "rawStatus": st,
    }


def fetch_gpr() -> dict:
    out = {"daily": {"status": "unavailable"}, "monthly": {"status": "unavailable"}}
    cache = HERE / "data"
    cache.mkdir(parents=True, exist_ok=True)
    for kind, url, fname in (
        ("daily", GPR_DAILY, "data_gpr_daily_recent.xls"),
        ("monthly", GPR_MONTHLY, "data_gpr_export.xls"),
    ):
        code, body = fetch(url, timeout=60)
        if code != 200 or not body or len(body) < 1000:
            out[kind] = {"status": "unavailable", "url": url, "error": f"HTTP {code} or short body"}
            continue
        path = cache / fname
        path.write_bytes(body)
        rec = parse_gpr_xls(path, kind)
        rec["url"] = GPR_PAGE
        rec["file"] = url
        out[kind] = rec
    return out


def fetch_multpl(url: str) -> dict:
    code, body = fetch(url, timeout=25)
    if code != 200:
        return {"status": "unavailable", "url": url, "error": f"HTTP {code}"}
    html = body.decode("utf-8", "replace")
    m = re.search(r'class="currentTitle">([^<]+)</span>\s*:?\s*</b>\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)', html)
    ts = re.search(r'<div id="timestamp">\s*([^<]+?)\s*</div>', html)
    if not m:
        return {"status": "unavailable", "url": url, "error": "current value not found"}
    stamp = ts.group(1).strip() if ts else None
    obs = None
    if stamp:
        mm = re.search(r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2})(?:,\s*(\d{4}))?', stamp)
        if mm:
            year = int(mm.group(3) or datetime.now(CT).year)
            obs = datetime.strptime(f"{mm.group(1)} {mm.group(2)} {year}", "%b %d %Y").strftime("%Y-%m-%d")
    return {
        "status": "ok", "url": url, "label": re.sub(r"\s+", " ", m.group(1)).strip(),
        "v": float(m.group(2).replace(",", "")), "obs": obs, "stamp": stamp,
        "note": "Delayed public figure from Multpl.com; not an official index close",
    }


def fetch_ic4wsa() -> dict:
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=IC4WSA&observation_start=2020-01-01"
    code, body = fetch(url, timeout=30)
    if code != 200:
        return {"status": "unavailable", "url": "https://fred.stlouisfed.org/series/IC4WSA", "error": f"HTTP {code}"}
    rows = []
    for r in csv.DictReader(io.StringIO(body.decode("utf-8", "replace"))):
        v = r.get("IC4WSA")
        if v and v not in (".", ""):
            try:
                rows.append((r["observation_date"], float(v)))
            except Exception:
                pass
    if len(rows) < 2:
        return {"status": "unavailable", "url": "https://fred.stlouisfed.org/series/IC4WSA", "error": "no rows"}
    return {
        "status": "ok", "url": "https://fred.stlouisfed.org/series/IC4WSA",
        "v": rows[-1][1], "obs": rows[-1][0], "pv": rows[-2][1], "pobs": rows[-2][0],
    }


def main() -> int:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT_DEFAULT
    rec = {"pulled": now_ct(), "hormuz": {}, "gpr": {}, "multpl": {}, "ic4wsa": {}}
    try:
        rec["hormuz"] = fetch_hormuz()
    except Exception as e:
        rec["hormuz"] = {"status": "unavailable", "error": str(e)}
    try:
        rec["gpr"] = fetch_gpr()
    except Exception as e:
        rec["gpr"] = {"daily": {"status": "unavailable", "error": str(e)}, "monthly": {"status": "unavailable"}}
    rec["multpl"] = {
        "shiller_cape": fetch_multpl("https://www.multpl.com/shiller-pe"),
        "spx_pe": fetch_multpl("https://www.multpl.com/s-p-500-pe-ratio"),
        "spx_div": fetch_multpl("https://www.multpl.com/s-p-500-dividend-yield"),
    }
    rec["ic4wsa"] = fetch_ic4wsa()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(rec, indent=2) + "\n")
    print("wrote", out_path)
    h = rec["hormuz"]
    print("HORMUZ", h.get("status"), "24h", h.get("xing24"), "7d", h.get("avg7d"), "pct", h.get("pct"), "wait", h.get("waitingOman"), h.get("asOfLabel"))
    g = rec["gpr"]
    print("GPR daily", (g.get("daily") or {}).get("status"), (g.get("daily") or {}).get("obs"), (g.get("daily") or {}).get("v"))
    print("GPR monthly", (g.get("monthly") or {}).get("status"), (g.get("monthly") or {}).get("obs"), (g.get("monthly") or {}).get("v"))
    for k, v in rec["multpl"].items():
        print("MULTPL", k, v.get("status"), v.get("v"), v.get("obs"), v.get("stamp"))
    print("IC4WSA", rec["ic4wsa"].get("status"), rec["ic4wsa"].get("v"), rec["ic4wsa"].get("obs"))
    return 0 if rec["hormuz"].get("status") == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
