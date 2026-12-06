#!/usr/bin/env python3
"""Fetch gap / additional official metrics for Pegasus Sentinel.

Writes a dated JSON snapshot a dashboard refresh can read.
Does not invent values: a failed source is marked unavailable.

Usage:
  python3 fetchers/fetch_gap_metrics.py
  python3 fetchers/fetch_gap_metrics.py --out PATH

Sources (no private API keys):
  - FRED fredgraph.csv (Sahm, claims, housing, retail, income, sentiment, SPR, OECD CLI, Eurozone IP)
  - OFR Financial Stress Index (public CSV/HTML if fetchable)
  - CoinGecko public API (BTC dominance, USDT/USDC vs USD)
  - FDA drug-shortage public pages/datasets if fetchable
  - Caldara–Iacoviello GPR monthly + daily Excel from matteoiacoviello.com
  - OpenFEMA DisasterDeclarationsSummaries
  - AirNow: skipped unless AIRNOW_API_KEY is in the environment
  - Multpl.com public HTML for Shiller CAPE, S&P P/E, dividend yield (delayed; dated from the page)
  - CISA ICS advisories RSS (count)
  - S&P 500 drawdowns computed from market_history.json (no estimate)
"""
from __future__ import annotations

import argparse, csv, io, json, os, re, ssl, sys, time, urllib.request
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

UA = "PegasusSentinelFetcher/1.0 (+https://jgbrowning.com)"
CTX = ssl.create_default_context()
HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE / "data" / "gap_metrics_latest.json"
CT = ZoneInfo("America/Chicago")
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&observation_start={start}"

def now_ct() -> datetime:
    return datetime.now(CT)

def iso_now() -> str:
    return now_ct().isoformat()

def fetch(url: str, timeout: int = 40, data: bytes | None = None, headers: dict | None = None) -> tuple[int, bytes, str]:
    h = {"User-Agent": UA, "Accept": "application/json,text/csv,text/html,application/xml,*/*"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return r.status, r.read(), r.geturl()
    except HTTPError as e:
        return e.code, (e.read() if hasattr(e, "read") else b""), url
    except Exception as e:
        return 0, str(e).encode(), url

def last_two_fred(sid: str, start: str = "2018-01-01") -> dict:
    url = FRED_CSV.format(sid=sid, start=start)
    code, body, final = fetch(url, timeout=45)
    if code != 200:
        return {"status": "unavailable", "sid": sid, "url": url, "error": f"HTTP {code}"}
    text = body.decode("utf-8", "replace").lstrip("\ufeff")
    header = text.splitlines()[0] if text.strip() else ""
    if "DATE" not in header.upper():
        return {"status": "unavailable", "sid": sid, "url": url, "error": "unexpected FRED body"}
    rows = []
    for row in csv.DictReader(io.StringIO(text)):
        date_s = val = None
        for k, v in row.items():
            kn = (k or "").strip().lstrip("\ufeff").upper()
            if kn in ("DATE", "OBSERVATION_DATE"):
                date_s = (v or "").strip()
            elif val is None:
                val = (v or "").strip()
        if not date_s or val in (None, ".", "", "ND"):
            continue
        try:
            rows.append((date_s, float(val)))
        except ValueError:
            continue
    if len(rows) < 1:
        return {"status": "unavailable", "sid": sid, "url": url, "error": "no observations"}
    obs, v = rows[-1]
    pv = pobs = None
    if len(rows) >= 2:
        pobs, pv = rows[-2]
    return {"status": "ok", "sid": sid, "url": f"https://fred.stlouisfed.org/series/{sid}", "v": v, "pv": pv, "obs": obs, "pobs": pobs, "n": len(rows)}

def parse_multpl(url: str) -> dict:
    code, body, final = fetch(url, timeout=25)
    if code != 200:
        return {"status": "unavailable", "url": url, "error": f"HTTP {code}"}
    html = body.decode("utf-8", "replace")
    m = re.search(r'class="currentTitle">([^<]+)</span>\s*:?\s*</b>\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)', html)
    ts = re.search(r'<div id="timestamp">\s*([^<]+?)\s*</div>', html)
    if not m:
        return {"status": "unavailable", "url": url, "error": "current value not found"}
    label = m.group(1).strip()
    val = float(m.group(2).replace(",", ""))
    stamp = ts.group(1).strip() if ts else None
    # timestamp like "4:00 PM EST, Fri Nov 13" — year from today if omitted
    obs = None
    if stamp:
        mm = re.search(r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2})(?:,\s*(\d{4}))?', stamp)
        if mm:
            year = int(mm.group(3) or now_ct().year)
            obs = datetime.strptime(f"{mm.group(1)} {mm.group(2)} {year}", "%b %d %Y").strftime("%Y-%m-%d")
    return {"status": "ok", "url": url, "label": label, "v": val, "obs": obs, "stamp": stamp, "note": "Delayed public figure from Multpl.com; not an official index close"}

def spx_drawdown(hist_path: Path) -> dict:
    if not hist_path.exists():
        return {"status": "unavailable", "error": "market_history.json missing"}
    h = json.loads(hist_path.read_text())
    closes = h.get("series", {}).get("SPX", {}).get("closes") or []
    if not closes:
        return {"status": "unavailable", "error": "no SPX closes"}
    # closes: [date, value]
    last_d, last_v = closes[-1]
    ath_d, ath_v = max(closes, key=lambda r: r[1])
    cutoff = (datetime.strptime(last_d, "%Y-%m-%d") - timedelta(days=365)).strftime("%Y-%m-%d")
    window = [r for r in closes if r[0] >= cutoff]
    if not window:
        window = closes[-252:]
    hi52_d, hi52_v = max(window, key=lambda r: r[1])
    dd_ath = (last_v / ath_v - 1) * 100
    dd_52 = (last_v / hi52_v - 1) * 100
    return {
        "status": "ok",
        "obs": last_d,
        "last": last_v,
        "ath": ath_v, "ath_date": ath_d,
        "hi52": hi52_v, "hi52_date": hi52_d,
        "dd_ath": round(dd_ath, 2),
        "dd_52": round(dd_52, 2),
        "url": "https://finance.yahoo.com/quote/%5EGSPC/history/",
        "src": "Computed from Sentinel market_history.json (Yahoo/official closes already on file)",
    }

def gpr_from_xls() -> dict:
    # Use the Python named in XLRD_PYTHON (one with xlrd 1.2) if set, else this interpreter
    candidates = [Path(p) for p in (os.environ.get("XLRD_PYTHON"), sys.executable) if p]
    cache = Path(os.environ.get("GPR_CACHE_DIR", Path(__file__).resolve().parent / "data" / "gpr_cache"))
    cache.mkdir(parents=True, exist_ok=True)
    xls_daily = cache / "data_gpr_daily_recent.xls"
    xls_month = cache / "data_gpr_export.xls"
    out: dict = {"daily": {"status": "unavailable"}, "monthly": {"status": "unavailable"}}
    # download if needed
    for fn, url in [
        (xls_month, "https://www.matteoiacoviello.com/gpr_files/data_gpr_export.xls"),
        (xls_daily, "https://www.matteoiacoviello.com/gpr_files/data_gpr_daily_recent.xls"),
    ]:
        if not fn.exists():
            fn.parent.mkdir(parents=True, exist_ok=True)
            code, body, _ = fetch(url, timeout=45)
            if code == 200:
                fn.write_bytes(body)
    py = str(candidates[0] if candidates[0].exists() else candidates[1])
    snippet = r'''
import json, sys, xlrd
from datetime import date, timedelta
daily, month = sys.argv[1], sys.argv[2]
def excel_date(v):
    if isinstance(v, float) and v > 20000:
        return (date(1899,12,30) + timedelta(days=int(v))).isoformat()
    if isinstance(v, str) and len(v)>=8 and v[:8].isdigit():
        s=v[:8]
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return None
res={}
# daily
try:
    sh=xlrd.open_workbook(daily).sheet_by_index(0)
    hdr=[sh.cell_value(0,c) for c in range(sh.ncols)]
    idx={h:i for i,h in enumerate(hdr)}
    # last row with a date
    last=None
    prev=None
    for r in range(1, sh.nrows):
        raw=sh.cell_value(r, idx.get("DAY",0) if "DAY" in idx else 0)
        d=excel_date(str(int(raw)) if isinstance(raw,float) and raw>19000101 else raw)
        if not d: 
            continue
        rec={"obs":d,
             "gprd": float(sh.cell_value(r, idx["GPRD"])) if "GPRD" in idx and sh.cell_value(r, idx["GPRD"])!="" else None,
             "acts": float(sh.cell_value(r, idx["GPRD_ACT"])) if "GPRD_ACT" in idx and sh.cell_value(r, idx["GPRD_ACT"])!="" else None,
             "threats": float(sh.cell_value(r, idx["GPRD_THREAT"])) if "GPRD_THREAT" in idx and sh.cell_value(r, idx["GPRD_THREAT"])!="" else None,
             "ma30": float(sh.cell_value(r, idx["GPRD_MA30"])) if "GPRD_MA30" in idx and sh.cell_value(r, idx["GPRD_MA30"])!="" else None,
        }
        prev=last
        last=rec
    # percentile vs all daily GPRD
    vals=[]
    for r in range(1, sh.nrows):
        try:
            vals.append(float(sh.cell_value(r, idx["GPRD"])))
        except Exception:
            pass
    pct=None
    if last and last["gprd"] is not None and vals:
        pct=round(100.0*sum(1 for x in vals if x<=last["gprd"])/len(vals), 1)
    ch30=None
    if last and last["ma30"] is not None and last["gprd"] is not None:
        # 30-day change: last vs value 30 rows earlier if dates allow
        pass
    # find value ~30 calendar days earlier
    if last:
        target=(date.fromisoformat(last["obs"])-timedelta(days=30)).isoformat()
        earlier=None
        for r in range(1, sh.nrows):
            raw=sh.cell_value(r, idx.get("DAY",0))
            d=excel_date(str(int(raw)) if isinstance(raw,float) and raw>19000101 else raw)
            if d and d<=target:
                try: earlier=float(sh.cell_value(r, idx["GPRD"]))
                except Exception: pass
        if earlier and last["gprd"] is not None:
            ch30=round(last["gprd"]-earlier, 2)
    res["daily"]={"status":"ok" if last and last["gprd"] is not None else "unavailable",
                  "url":"https://www.matteoiacoviello.com/gpr.htm",
                  **(last or {}), "pobs": (prev or {}).get("obs"), "pv": (prev or {}).get("gprd"),
                  "chg30": ch30, "pct": pct, "n": len(vals)}
except Exception as e:
    res["daily"]={"status":"unavailable","error":str(e)}
try:
    sh=xlrd.open_workbook(month).sheet_by_index(0)
    hdr=[str(sh.cell_value(0,c)) for c in range(sh.ncols)]
    idx={h:i for i,h in enumerate(hdr)}
    last=None; prev=None
    for r in range(1, sh.nrows):
        raw=sh.cell_value(r, idx.get("month",0))
        d=excel_date(raw)
        g=sh.cell_value(r, idx["GPR"]) if "GPR" in idx else ""
        if g=="" or not d: 
            continue
        rec={"obs":d[:7]+"-01" if d else None, "gpr": float(g),
             "gprt": float(sh.cell_value(r, idx["GPRT"])) if "GPRT" in idx and sh.cell_value(r, idx["GPRT"])!="" else None,
             "gpra": float(sh.cell_value(r, idx["GPRA"])) if "GPRA" in idx and sh.cell_value(r, idx["GPRA"])!="" else None}
        prev=last; last=rec
    res["monthly"]={"status":"ok" if last else "unavailable","url":"https://www.matteoiacoviello.com/gpr.htm",
                    **(last or {}), "pobs": (prev or {}).get("obs"), "pv": (prev or {}).get("gpr")}
except Exception as e:
    res["monthly"]={"status":"unavailable","error":str(e)}
print(json.dumps(res))
'''
    import subprocess
    if not Path(py).exists():
        return {"daily": {"status": "unavailable", "error": "xlrd runner missing"}, "monthly": {"status": "unavailable"}}
    try:
        proc = subprocess.run([py, "-c", snippet, str(xls_daily), str(xls_month)], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            return {"daily": {"status": "unavailable", "error": proc.stderr[-400:]}, "monthly": {"status": "unavailable"}}
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as e:
        return {"daily": {"status": "unavailable", "error": str(e)}, "monthly": {"status": "unavailable"}}

def openfema() -> dict:
    since = (now_ct().date() - timedelta(days=30)).isoformat()
    url = (
        "https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries"
        f"?$filter=declarationDate ge '{since}T00:00:00.000z'"
        "&$orderby=declarationDate desc&$top=100"
    )
    code, body, final = fetch(url, timeout=40)
    if code != 200:
        return {"status": "unavailable", "url": "https://www.fema.gov/about/openfema/data-sets/disaster-declarations-summaries", "error": f"HTTP {code}"}
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception as e:
        return {"status": "unavailable", "url": url, "error": str(e)}
    recs = data.get("DisasterDeclarationsSummaries") or data.get("data") or []
    latest = []
    states = {}
    for r in recs:
        st = r.get("state") or r.get("stateCode")
        dec = (r.get("declarationDate") or "")[:10]
        title = r.get("declarationTitle") or r.get("incidentType") or "Declaration"
        num = r.get("disasterNumber") or r.get("femaDeclarationString")
        href = f"https://www.fema.gov/disaster/{num}" if num else "https://www.fema.gov/disaster/declarations"
        latest.append({"state": st, "date": dec, "title": title, "incident": r.get("incidentType"), "number": num, "href": href})
        if st:
            states[st] = states.get(st, 0) + 1
    obs = latest[0]["date"] if latest else since
    return {
        "status": "ok",
        "url": "https://www.fema.gov/about/openfema/data-sets/disaster-declarations-summaries",
        "v": len(recs),
        "obs": now_ct().date().isoformat(),
        "window_start": since,
        "latest": latest[:20],
        "by_state": states,
        "note": f"OpenFEMA declarations with declarationDate on or after {since}. Count is declarations, not incidents.",
    }

def coingecko() -> dict:
    out = {"btc_dom": {"status": "unavailable"}, "usdt": {"status": "unavailable"}, "usdc": {"status": "unavailable"}}
    code, body, _ = fetch("https://api.coingecko.com/api/v3/global", timeout=25)
    if code == 200:
        try:
            d = json.loads(body.decode())["data"]
            pct = d.get("market_cap_percentage") or {}
            ts = d.get("updated_at")
            obs = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(CT).date().isoformat() if ts else now_ct().date().isoformat()
            if "btc" in pct:
                out["btc_dom"] = {"status": "ok", "v": pct["btc"], "obs": obs, "url": "https://www.coingecko.com/en/global_charts", "src": "CoinGecko public /global API"}
        except Exception as e:
            out["btc_dom"] = {"status": "unavailable", "error": str(e)}
    else:
        out["btc_dom"] = {"status": "unavailable", "error": f"HTTP {code}"}
    code, body, _ = fetch("https://api.coingecko.com/api/v3/simple/price?ids=tether,usd-coin&vs_currencies=usd", timeout=25)
    if code == 200:
        try:
            d = json.loads(body.decode())
            obs = now_ct().date().isoformat()
            if "tether" in d and "usd" in d["tether"]:
                px = d["tether"]["usd"]
                out["usdt"] = {"status": "ok", "v": px, "dev_bp": round((px - 1) * 10000, 1), "obs": obs, "url": "https://www.coingecko.com/en/coins/tether", "src": "CoinGecko public simple/price", "note": "Deviation vs $1.00, in basis points. Public API, may be delayed."}
            if "usd-coin" in d and "usd" in d["usd-coin"]:
                px = d["usd-coin"]["usd"]
                out["usdc"] = {"status": "ok", "v": px, "dev_bp": round((px - 1) * 10000, 1), "obs": obs, "url": "https://www.coingecko.com/en/coins/usd-coin", "src": "CoinGecko public simple/price", "note": "Deviation vs $1.00, in basis points. Public API, may be delayed."}
        except Exception as e:
            out["usdt"] = {"status": "unavailable", "error": str(e)}
    else:
        out["usdt"]["error"] = f"HTTP {code}"
        out["usdc"]["error"] = f"HTTP {code}"
    return out

def fda_shortages() -> dict:
    urls = [
        "https://www.fda.gov/media/169166/download",
        "https://www.accessdata.fda.gov/scripts/drugshortages/default.cfm",
        "https://dps.fda.gov/drugshortages",
        "https://www.fda.gov/drugs/drug-safety-and-availability/drug-shortages",
    ]
    # Try the HTML list page for a published count; never invent.
    code, body, final = fetch("https://www.fda.gov/drugs/drug-safety-and-availability/drug-shortages", timeout=30)
    if code != 200:
        return {"status": "unavailable", "url": urls[-1], "error": f"HTTP {code}"}
    html = body.decode("utf-8", "replace")
    # Look for an explicit count phrase only
    m = re.search(r'([0-9]{1,4})\s+(?:current\s+)?(?:drug\s+)?shortages', html, re.I)
    if m:
        return {"status": "ok", "v": int(m.group(1)), "obs": now_ct().date().isoformat(), "url": urls[-1], "src": "FDA Drug Shortages page (parsed published count)", "note": "Count taken from FDA page text; confirm on the source page."}
    # page loaded but no reliable count
    return {"status": "unavailable", "url": urls[-1], "error": "FDA page loaded but no explicit current-shortage count was published in a parseable form", "note": "Link only. No count invented."}

def ics_count() -> dict:
    url = "https://www.cisa.gov/cybersecurity-advisories/ics-advisories.xml"
    code, body, _ = fetch(url, timeout=60)
    if code != 200:
        return {"status": "unavailable", "url": url, "error": f"HTTP {code}"}
    text = body.decode("utf-8", "replace")
    items = re.findall(r"<item>(.*?)</item>", text, re.S | re.I)
    cutoff = (now_ct() - timedelta(days=30))
    recent = 0
    latest = []
    for it in items:
        title = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", it, re.S | re.I)
        link = re.search(r"<link>(.*?)</link>", it, re.I)
        pub = re.search(r"<pubDate>(.*?)</pubDate>", it, re.I)
        t = title.group(1).strip() if title else "ICS advisory"
        href = (link.group(1).strip() if link else url)
        ds = None
        if pub:
            try:
                ds = datetime.strptime(pub.group(1).strip()[:25], "%a, %d %b %Y %H:%M:%S")
            except Exception:
                try:
                    ds = datetime.strptime(pub.group(1).strip()[:16], "%Y-%m-%dT%H:%M")
                except Exception:
                    ds = None
        if ds and ds.replace(tzinfo=timezone.utc) >= cutoff.replace(tzinfo=timezone.utc):
            recent += 1
        if len(latest) < 12:
            latest.append({"title": t, "href": href, "date": ds.date().isoformat() if ds else None})
    return {"status": "ok", "url": "https://www.cisa.gov/news-events/cybersecurity-advisories/ics-advisories", "v": recent, "total_in_feed": len(items), "obs": now_ct().date().isoformat(), "latest": latest, "note": f"Count of ICS advisory RSS items with pubDate in the last 30 days ({recent} of {len(items)} in the feed)."}

def ofr_fsi() -> dict:
    # Official page; CSV may 403
    page = "https://www.financialresearch.gov/financial-stress-index/"
    csvs = [
        "https://www.financialresearch.gov/financial-stress-index/data/OFR_FSI.csv",
        "https://www.financialresearch.gov/docs/OFR_FSI.csv",
        "https://www.financialresearch.gov/financial-stress-index/OFR_FSI.csv",
    ]
    for url in csvs:
        code, body, _ = fetch(url, timeout=25)
        if code == 200 and b"DATE" in body[:200].upper() or (code == 200 and b"," in body[:80] and not body.lstrip().startswith(b"<!")):
            text = body.decode("utf-8", "replace")
            rows = list(csv.DictReader(io.StringIO(text)))
            # try common column names
            if not rows:
                continue
            last = rows[-1]
            date_s = last.get("DATE") or last.get("Date") or last.get("date")
            val = None
            for k in last:
                if k.lower() in ("ofr_fsi", "fsi", "value", "ofr fsi"):
                    try: val = float(last[k])
                    except Exception: pass
            if val is None:
                # second column
                keys = list(last.keys())
                if len(keys) >= 2:
                    try: val = float(last[keys[1]])
                    except Exception: pass
            if date_s and val is not None:
                return {"status": "ok", "v": val, "obs": date_s[:10], "url": page, "src": "OFR Financial Stress Index public CSV"}
    return {"status": "unavailable", "url": page, "error": "Public CSV was not fetchable (earlier request returned 403). Link only; no value invented."}

def airnow() -> dict:
    key = os.environ.get("AIRNOW_API_KEY") or os.environ.get("AIRNOW_KEY")
    url = "https://www.airnow.gov/"
    maps = "https://fire.airnow.gov/"
    if not key:
        return {"status": "unavailable", "url": url, "maps": maps, "error": "API key needed", "note": "AirNow's live AQI API requires a free key. None is configured. The public AirNow and Fire & Smoke Map pages are linked only."}
    # If a key were present we would fetch; still don't invent.
    api = f"https://www.airnowapi.org/aq/observation/zipCode/current/?format=application/json&zipCode=20212&distance=25&API_KEY={key}"
    code, body, _ = fetch(api, timeout=20)
    if code != 200:
        return {"status": "unavailable", "url": url, "maps": maps, "error": f"HTTP {code} with configured key"}
    try:
        arr = json.loads(body.decode())
        if not arr:
            return {"status": "unavailable", "url": url, "error": "empty AirNow response"}
        rec = arr[0]
        return {"status": "ok", "v": rec.get("AQI"), "obs": rec.get("DateObserved"), "url": url, "maps": maps, "raw": rec}
    except Exception as e:
        return {"status": "unavailable", "url": url, "error": str(e)}

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    pulled = iso_now()
    metrics = {}
    errors = {}

    fred_map = {
        "sahm": ("SAHMREALTIME", "Sahm Rule recession indicator (real-time)"),
        "ic4wsa": ("IC4WSA", "Initial jobless claims, 4-week moving average"),
        "ccsa": ("CCSA", "Continued claims (insured unemployment)"),
        "houst": ("HOUST", "Housing starts (total new privately owned)"),
        "permit": ("PERMIT", "Building permits (total new privately owned)"),
        "rrsfs": ("RRSFS", "Real retail and food services sales"),
        "w875rx1": ("W875RX1", "Real personal income excluding current transfer receipts"),
        "umcsent": ("UMCSENT", "University of Michigan consumer sentiment"),
        "spr": ("WCSSTUS1", "U.S. ending stocks of crude oil in the SPR (thousand barrels)"),
    }
    # OECD CLI and EZ IP — try several known FRED ids
    cli_try = ["USALOLITOAASTSAM", "OECDLOLITOAASTSAM", "CSCICP03USM665S"]
    ez_try = ["PRINTO01EZM659N", "EA19PRINTO01GYSAM", "PREUROISMEI", "PRMNTO01EZQ189S", "IPIAMEZ"]

    print("FRED…")
    for mid, (sid, name) in fred_map.items():
        rec = last_two_fred(sid)
        rec["name"] = name
        rec["mid"] = mid
        metrics[mid] = rec
        print(f"  {mid} {sid} {rec.get('status')} {rec.get('v')} obs={rec.get('obs')}")
        time.sleep(0.25)

    cli = None
    for sid in cli_try:
        rec = last_two_fred(sid)
        rec["name"] = "OECD Composite Leading Indicators — United States (amplitude adjusted; free LEI substitute)"
        rec["tried"] = sid
        if rec.get("status") == "ok":
            rec["mid"] = "oecd_cli_us"
            rec["note"] = f"OECD CLI for the United States via FRED {sid}. This is a free leading-indicator substitute, not the Conference Board LEI."
            cli = rec
            break
        time.sleep(0.2)
    metrics["oecd_cli_us"] = cli or {"status": "unavailable", "error": f"Tried FRED ids {cli_try}", "name": "OECD CLI (US)"}
    print("  oecd_cli_us", metrics["oecd_cli_us"].get("status"), metrics["oecd_cli_us"].get("v"), metrics["oecd_cli_us"].get("sid") or metrics["oecd_cli_us"].get("tried"))

    ez = None
    for sid in ez_try:
        rec = last_two_fred(sid)
        rec["name"] = "Eurozone industrial production"
        rec["tried"] = sid
        if rec.get("status") == "ok":
            rec["mid"] = "ez_ip"
            rec["note"] = f"Via FRED {sid}."
            ez = rec
            break
        time.sleep(0.2)
    metrics["ez_ip"] = ez or {"status": "unavailable", "error": f"Tried FRED ids {ez_try}"}
    print("  ez_ip", metrics["ez_ip"].get("status"), metrics["ez_ip"].get("v"))

    print("OFR FSI…")
    metrics["ofr_fsi"] = ofr_fsi()
    print(" ", metrics["ofr_fsi"].get("status"), metrics["ofr_fsi"].get("v"))

    print("CoinGecko…")
    cg = coingecko()
    metrics["btc_dom"] = cg["btc_dom"]
    metrics["usdt_peg"] = cg["usdt"]
    metrics["usdc_peg"] = cg["usdc"]
    print(" ", {k: metrics[k].get("status") for k in ("btc_dom","usdt_peg","usdc_peg")})

    print("FDA…")
    metrics["fda_shortages"] = fda_shortages()
    print(" ", metrics["fda_shortages"].get("status"), metrics["fda_shortages"].get("v"))

    print("GPR…")
    gpr = gpr_from_xls()
    metrics["gpr_daily"] = gpr.get("daily") or {"status": "unavailable"}
    metrics["gpr_monthly"] = gpr.get("monthly") or {"status": "unavailable"}
    print("  daily", metrics["gpr_daily"].get("status"), metrics["gpr_daily"].get("gprd"), metrics["gpr_daily"].get("obs"))
    print("  monthly", metrics["gpr_monthly"].get("status"), metrics["gpr_monthly"].get("gpr"), metrics["gpr_monthly"].get("obs"))

    print("OpenFEMA…")
    metrics["fema30"] = openfema()
    print(" ", metrics["fema30"].get("status"), metrics["fema30"].get("v"))

    print("AirNow…")
    metrics["airnow"] = airnow()
    print(" ", metrics["airnow"].get("status"), metrics["airnow"].get("error"))

    print("Multpl…")
    metrics["shiller_cape"] = parse_multpl("https://www.multpl.com/shiller-pe")
    metrics["spx_pe"] = parse_multpl("https://www.multpl.com/s-p-500-pe-ratio")
    metrics["spx_div"] = parse_multpl("https://www.multpl.com/s-p-500-dividend-yield")
    for k in ("shiller_cape","spx_pe","spx_div"):
        print(" ", k, metrics[k].get("status"), metrics[k].get("v"), metrics[k].get("stamp"))

    print("SPX drawdown…")
    metrics["spx_dd"] = spx_drawdown(HERE / "data" / "market_history.json")
    print(" ", metrics["spx_dd"].get("status"), "ath", metrics["spx_dd"].get("dd_ath"), "52w", metrics["spx_dd"].get("dd_52"))

    print("CISA ICS…")
    metrics["ics30"] = ics_count()
    print(" ", metrics["ics30"].get("status"), metrics["ics30"].get("v"))

    payload = {"pulledAt": pulled, "metrics": metrics}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n")
    ok = sum(1 for m in metrics.values() if m.get("status") == "ok")
    bad = sum(1 for m in metrics.values() if m.get("status") != "ok")
    print(f"Wrote {out}  ok={ok} unavailable={bad}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
