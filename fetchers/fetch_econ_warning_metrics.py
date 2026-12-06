#!/usr/bin/env python3
"""Fetch keyless public series for Pegasus Sentinel Economic Early Warning
and Global Markets layers. Uses FRED fredgraph CSV (no API key), CoinGecko,
DefiLlama, FDIC, and local market_history.json. Never invents values.
"""
from __future__ import annotations

import csv
import io
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

UA = "PegasusSentinelFetcher/1.0 (+https://jgbrowning.com)"
CTX = ssl.create_default_context()
OUT_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "econ_warning_metrics_latest.json")
HIST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "market_history.json")
CT = timezone(timedelta(hours=-6))


def now_ct() -> str:
    return datetime.now(CT).strftime("%Y-%m-%dT%H:%M:%S-06:00")


def get_bytes(url: str, timeout: int = 45) -> tuple[bytes, int]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": UA, "Accept": "application/json,text/csv,text/plain,*/*"},
    )
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        return r.read(), getattr(r, "status", 200)


def get_text(url: str, timeout: int = 45) -> str:
    b, _ = get_bytes(url, timeout)
    return b.decode("utf-8", "replace")


def get_json(url: str, timeout: int = 45) -> Any:
    return json.loads(get_text(url, timeout))


def fred_series(sid: str, start: Optional[str] = None) -> list[tuple[str, float]]:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
    if start:
        url += f"&observation_start={start}"
    txt = get_text(url)
    rows: list[tuple[str, float]] = []
    for rec in csv.DictReader(io.StringIO(txt)):
        d = rec.get("observation_date") or rec.get("DATE")
        v = None
        for k, val in rec.items():
            if k and k.lower() not in ("observation_date", "date") and val not in (".", "", None):
                try:
                    v = float(val)
                except ValueError:
                    pass
        if d and v is not None:
            rows.append((d, v))
    return rows


def last2(rows: list[tuple[str, float]]) -> tuple[Optional[tuple[str, float]], Optional[tuple[str, float]]]:
    if not rows:
        return None, None
    if len(rows) == 1:
        return rows[-1], None
    return rows[-1], rows[-2]


def rec(id_: str, name: str, ok: bool, **kw: Any) -> dict:
    out = {"id": id_, "name": name, "ok": ok, "status": "current" if ok else "unavailable"}
    out.update(kw)
    return out


def inversion_stats(rows: list[tuple[str, float]]) -> dict:
    """Inversion = spread < 0. Duration is consecutive inverted observations
    ending at the latest print, counted in calendar days from first to last
    inverted observation of the current streak (0 if not inverted).
    Normalization date is the first session the spread was >= 0 after the
    most recent inversion.
    """
    out: dict[str, Any] = {
        "currently_inverted": False,
        "inversion_duration_days": 0,
        "current_streak_obs": 0,
        "normalization_date": None,
        "last_inversion_start": None,
        "last_inversion_end": None,
        "last_inversion_obs": 0,
    }
    if not rows:
        return out
    episodes: list[tuple[str, str, int]] = []
    cur_s: Optional[str] = None
    cur_n = 0
    last_end = None
    for d, v in rows:
        if v < 0:
            if cur_s is None:
                cur_s = d
                cur_n = 1
            else:
                cur_n += 1
            last_end = d
        else:
            if cur_s is not None and last_end is not None:
                episodes.append((cur_s, last_end, cur_n))
            cur_s = None
            cur_n = 0
            last_end = None
    if cur_s is not None and last_end is not None:
        episodes.append((cur_s, last_end, cur_n))
        out["currently_inverted"] = True
        s, e, n = episodes[-1]
        ds = datetime.strptime(s, "%Y-%m-%d")
        de = datetime.strptime(e, "%Y-%m-%d")
        out["inversion_duration_days"] = (de - ds).days + 1
        out["current_streak_obs"] = n
        out["last_inversion_start"] = s
        out["last_inversion_end"] = e
        out["last_inversion_obs"] = n
        out["normalization_date"] = None
    elif episodes:
        s, e, n = episodes[-1]
        out["last_inversion_start"] = s
        out["last_inversion_end"] = e
        out["last_inversion_obs"] = n
        # first date after last inversion with v >= 0
        after = None
        for d, v in rows:
            if d > e and v >= 0:
                after = d
                break
        out["normalization_date"] = after
        out["inversion_duration_days"] = 0
        out["current_streak_obs"] = 0
        out["currently_inverted"] = False
    return out


def spx_drawdown(hist_path: str) -> Optional[dict]:
    if not os.path.isfile(hist_path):
        return None
    with open(hist_path) as f:
        data = json.load(f)
    series = None
    if isinstance(data, dict):
        series = data.get("SPX") or data.get("spx") or data.get("GSPC")
        if series is None:
            # maybe { "series": { "SPX": [...] } } or list of {date, spx}
            for k, v in data.items():
                if str(k).upper() in ("SPX", "GSPC", "^GSPC") and isinstance(v, list):
                    series = v
                    break
    if not series and isinstance(data, list):
        series = data
    rows: list[tuple[str, float]] = []
    if isinstance(series, list):
        for row in series:
            if isinstance(row, dict):
                d = row.get("d") or row.get("date") or row.get("obs")
                v = row.get("v") or row.get("close") or row.get("spx") or row.get("c")
                if d and v is not None:
                    try:
                        rows.append((str(d)[:10], float(v)))
                    except (TypeError, ValueError):
                        pass
            elif isinstance(row, (list, tuple)) and len(row) >= 2:
                try:
                    rows.append((str(row[0])[:10], float(row[1])))
                except (TypeError, ValueError):
                    pass
    # alternative structure: data["series"][i] with symbol
    if not rows and isinstance(data, dict):
        # scan for list of {date, SPX} wide rows
        for key in ("rows", "history", "closes"):
            blob = data.get(key)
            if isinstance(blob, list) and blob and isinstance(blob[0], dict) and ("SPX" in blob[0] or "spx" in blob[0]):
                for row in blob:
                    d = row.get("d") or row.get("date")
                    v = row.get("SPX") or row.get("spx")
                    if d and v is not None:
                        rows.append((str(d)[:10], float(v)))
    if not rows:
        return {"error": "could not parse SPX history", "keys": list(data.keys())[:20] if isinstance(data, dict) else type(data).__name__}
    rows.sort()
    last_d, last_v = rows[-1]
    ath_v = max(r[1] for r in rows)
    ath_d = max((r for r in rows if r[1] == ath_v), key=lambda r: r[0])[0]
    cut = (datetime.strptime(last_d, "%Y-%m-%d") - timedelta(days=365)).strftime("%Y-%m-%d")
    win = [r for r in rows if r[0] >= cut]
    hi52_v = max(r[1] for r in win) if win else ath_v
    hi52_d = max((r for r in win if r[1] == hi52_v), key=lambda r: r[0])[0] if win else ath_d
    dd_ath = (last_v / ath_v - 1.0) * 100.0
    dd_52 = (last_v / hi52_v - 1.0) * 100.0
    return {
        "obs": last_d,
        "close": last_v,
        "ath": ath_v,
        "ath_date": ath_d,
        "hi52": hi52_v,
        "hi52_date": hi52_d,
        "dd_ath": round(dd_ath, 2),
        "dd_52": round(dd_52, 2),
        "n": len(rows),
        "method": "Drawdown = last official close / peak close - 1, using appended Yahoo/^GSPC history in market_history.json. 52-week window is 365 calendar days back from the latest observation.",
    }


def main() -> int:
    metrics: list[dict] = []
    notes: list[str] = []
    pulled = now_ct()

    # --- FRED series (fredgraph CSV, no API key) ---
    fred_ids = {
        "t10y3m": ("T10Y3M", "10-year minus 3-month Treasury yield"),
        "t10y2y": ("T10Y2Y", "10-year minus 2-year Treasury yield"),
        "sahm": ("SAHMREALTIME", "Sahm Rule recession indicator (real-time)"),
        "icsa": ("ICSA", "Initial claims, SA"),
        "ccsa": ("CCSA", "Continued claims, SA"),
        "unrate": ("UNRATE", "Unemployment rate (U-3)"),
        "indpro": ("INDPRO", "Industrial production index (2017=100)"),
        "permit": ("PERMIT", "Housing permits, SAAR"),
        "houst": ("HOUST", "Housing starts, SAAR"),
        "rrsfs": ("RRSFS", "Advance real retail and food services sales"),
        "rpi": ("W875RX1", "Real personal income excluding current transfer receipts"),
        "umcsent": ("UMCSENT", "University of Michigan consumer sentiment"),
        "oecd_cli_us": ("USALOLITOAASTSAM", "OECD CLI, United States (amplitude-adjusted)"),
        "oecd_cli_cn": ("CHNLOLITOAASTSAM", "OECD CLI, China (amplitude-adjusted)"),
        "oecd_cli_ea": ("EA19LOLITOAASTSAM", "OECD CLI, Euro area 19 (amplitude-adjusted)"),
        "hy": ("BAMLH0A0HYM2", "ICE BofA US High Yield OAS"),
        "ig": ("BAMLC0A0CM", "ICE BofA US Corporate OAS"),
        "nfci": ("NFCI", "Chicago Fed National Financial Conditions Index"),
        "dtwexbgs": ("DTWEXBGS", "Trade-weighted US dollar index, goods and services, broad"),
        "dexchus": ("DEXCHUS", "China / US foreign exchange rate (H.10)"),
        "ez_ip": ("EA19PRINTO01GYSAM", "Euro area 19 industrial production, YoY"),
    }
    raw_rows: dict[str, list[tuple[str, float]]] = {}
    for mid, (sid, name) in fred_ids.items():
        try:
            start = "2018-01-01" if mid == "t10y3m" else None
            rows = fred_series(sid, start=start)
            raw_rows[mid] = rows
            last, prev = last2(rows)
            if not last:
                metrics.append(rec(mid, name, False, src=f"FRED {sid}", url=f"https://fred.stlouisfed.org/series/{sid}", note="FRED CSV returned no observations"))
                continue
            metrics.append(rec(
                mid, name, True,
                v=last[1], obs=last[0],
                pv=prev[1] if prev else None, pobs=prev[0] if prev else None,
                src=f"FRED {sid} (fredgraph CSV)",
                url=f"https://fred.stlouisfed.org/series/{sid}",
                n=len(rows),
            ))
        except Exception as e:
            metrics.append(rec(mid, name, False, src=f"FRED {sid}", url=f"https://fred.stlouisfed.org/series/{sid}", note=str(e)))

    inv = inversion_stats(raw_rows.get("t10y3m") or [])
    tlast = last2(raw_rows.get("t10y3m") or [])[0]
    metrics.append(rec(
        "invdur_t10y3m",
        "10Y-3M inversion duration (computed from FRED T10Y3M history)",
        bool(raw_rows.get("t10y3m")),
        v=inv.get("inversion_duration_days"),
        obs=tlast[0] if tlast else None,
        src="Computed from FRED T10Y3M fredgraph CSV history",
        url="https://fred.stlouisfed.org/series/T10Y3M",
        note=(
            "Method: count calendar days from the first to the last observation in the current streak of T10Y3M < 0. "
            "Currently not inverted." if not inv.get("currently_inverted") else
            "Method: count calendar days from the first to the last observation in the current streak of T10Y3M < 0."
        ),
        extra=inv,
    ))

    # --- SPX drawdown from official appended closes ---
    dd = spx_drawdown(HIST_PATH)
    if dd and "dd_ath" in dd:
        metrics.append(rec(
            "spx_dd", "S&P 500 drawdown vs all-time and 52-week peak",
            True, v=dd["dd_ath"], obs=dd["obs"],
            src="Computed from appended S&P 500 official/Yahoo closes in market_history.json",
            url="https://finance.yahoo.com/quote/%5EGSPC/history/",
            extra=dd,
        ))
    else:
        metrics.append(rec("spx_dd", "S&P 500 drawdown vs all-time and 52-week peak", False, note=str(dd), url="https://finance.yahoo.com/quote/%5EGSPC/history/"))

    # --- CoinGecko (keyless) ---
    try:
        g = get_json("https://api.coingecko.com/api/v3/global", timeout=30)
        data = (g or {}).get("data") or {}
        mcap = (data.get("total_market_cap") or {}).get("usd")
        dom = (data.get("market_cap_percentage") or {}).get("btc")
        eth_dom = (data.get("market_cap_percentage") or {}).get("eth")
        updated = data.get("updated_at")
        obs = datetime.now(CT).strftime("%Y-%m-%d")
        if updated:
            try:
                obs = datetime.fromtimestamp(int(updated), tz=CT).strftime("%Y-%m-%d")
            except (TypeError, ValueError, OSError):
                pass
        if mcap is not None:
            metrics.append(rec("crypto_mcap", "Global crypto market capitalization (USD)", True, v=float(mcap), obs=obs, src="CoinGecko /api/v3/global (keyless)", url="https://www.coingecko.com/en/global-charts", unit="USD"))
        if dom is not None:
            metrics.append(rec("btc_dom", "Bitcoin share of total crypto market cap", True, v=float(dom), obs=obs, src="CoinGecko /api/v3/global (keyless)", url="https://www.coingecko.com/en/global-charts", unit="%"))
        if eth_dom is not None:
            metrics.append(rec("eth_dom", "Ether share of total crypto market cap", True, v=float(eth_dom), obs=obs, src="CoinGecko /api/v3/global (keyless)", url="https://www.coingecko.com/en/global-charts", unit="%"))
    except Exception as e:
        metrics.append(rec("crypto_mcap", "Global crypto market capitalization (USD)", False, note=str(e), url="https://www.coingecko.com"))
        metrics.append(rec("btc_dom", "Bitcoin share of total crypto market cap", False, note=str(e), url="https://www.coingecko.com"))

    try:
        prices = get_json(
            "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,ethereum,tether,usd-coin,dai&vs_currencies=usd&include_last_updated_at=true",
            timeout=30,
        )
        obs = datetime.now(CT).strftime("%Y-%m-%d")
        for cid, mid, name in [
            ("bitcoin", "btc_cg", "Bitcoin (CoinGecko last, USD)"),
            ("ethereum", "eth_cg", "Ether (CoinGecko last, USD)"),
            ("tether", "usdt_peg", "Tether (USDT) price vs USD"),
            ("usd-coin", "usdc_peg", "USD Coin (USDC) price vs USD"),
            ("dai", "dai_peg", "Dai (DAI) price vs USD"),
        ]:
            recp = prices.get(cid) or {}
            px = recp.get("usd")
            ts = recp.get("last_updated_at")
            o = obs
            if ts:
                try:
                    o = datetime.fromtimestamp(int(ts), tz=CT).strftime("%Y-%m-%d")
                except (TypeError, ValueError, OSError):
                    pass
            if px is None:
                metrics.append(rec(mid, name, False, note="CoinGecko price missing", url="https://www.coingecko.com"))
                continue
            dev_bp = (float(px) - 1.0) * 10000.0 if mid.endswith("_peg") else None
            metrics.append(rec(
                mid, name, True, v=float(px), obs=o,
                src="CoinGecko /api/v3/simple/price (keyless)",
                url="https://www.coingecko.com",
                extra={"dev_bp": None if dev_bp is None else round(dev_bp, 2)},
            ))
    except Exception as e:
        for mid, name in [("btc_cg", "Bitcoin (CoinGecko last, USD)"), ("eth_cg", "Ether (CoinGecko last, USD)"),
                          ("usdt_peg", "Tether (USDT) price vs USD"), ("usdc_peg", "USD Coin (USDC) price vs USD"),
                          ("dai_peg", "Dai (DAI) price vs USD")]:
            metrics.append(rec(mid, name, False, note=str(e), url="https://www.coingecko.com"))

    # --- DefiLlama (keyless) ---
    try:
        hist = get_json("https://api.llama.fi/v2/historicalChainTvl", timeout=30)
        last = hist[-1] if hist else None
        if last and "tvl" in last and "date" in last:
            d = datetime.fromtimestamp(int(last["date"]), tz=timezone.utc).strftime("%Y-%m-%d")
            metrics.append(rec("defi_tvl", "DefiLlama aggregate DeFi TVL (USD)", True, v=float(last["tvl"]), obs=d, src="DefiLlama /v2/historicalChainTvl (keyless)", url="https://defillama.com"))
        else:
            metrics.append(rec("defi_tvl", "DefiLlama aggregate DeFi TVL (USD)", False, note="unexpected payload", url="https://defillama.com"))
    except Exception as e:
        metrics.append(rec("defi_tvl", "DefiLlama aggregate DeFi TVL (USD)", False, note=str(e), url="https://defillama.com"))

    try:
        st = get_json("https://stablecoins.llama.fi/stablecoins?includePrices=true", timeout=30)
        assets = st.get("peggedAssets") or []
        obs = datetime.now(CT).strftime("%Y-%m-%d")
        for sym, mid in [("USDT", "stable_usdt_sup"), ("USDC", "stable_usdc_sup"), ("DAI", "stable_dai_sup")]:
            a = next((x for x in assets if x.get("symbol") == sym), None)
            if not a:
                metrics.append(rec(mid, f"{sym} circulating supply (DefiLlama, pegged USD)", False, note="symbol not in DefiLlama list", url="https://defillama.com/stablecoins"))
                continue
            circ = ((a.get("circulating") or {}).get("peggedUSD"))
            metrics.append(rec(
                mid, f"{sym} circulating supply (DefiLlama, pegged USD)",
                circ is not None, v=None if circ is None else float(circ), obs=obs,
                src="DefiLlama stablecoins API (keyless)",
                url="https://defillama.com/stablecoins",
                extra={"price": a.get("price")},
            ))
    except Exception as e:
        notes.append(f"DefiLlama stablecoins: {e}")

    # --- FDIC failed banks ---
    try:
        raw = get_json("https://banks.data.fdic.gov/api/failures?limit=50&sort_by=FAILDATE&sort_order=DESC&format=json", timeout=30)
        data = raw.get("data") or []
        recs = []
        for r in data:
            rr = r.get("data") if isinstance(r, dict) and "data" in r else r
            recs.append(rr)
        ytd = [r for r in recs if str(r.get("FAILDATE") or "").endswith("/2026") or str(r.get("FAILDATE") or "").startswith("2026")]
        latest = recs[0] if recs else None
        metrics.append(rec(
            "fdic_fail_ytd", "FDIC bank failures, 2026 year-to-date",
            True, v=len(ytd), obs=datetime.now(CT).strftime("%Y-%m-%d"),
            src="FDIC Bank Failures API (keyless)",
            url="https://www.fdic.gov/resources/resolutions/bank-failures/failed-bank-list/",
            extra={
                "latest_name": (latest or {}).get("NAME"),
                "latest_date": (latest or {}).get("FAILDATE"),
                "ytd_names": [(r.get("NAME"), r.get("FAILDATE")) for r in ytd],
                "api_total_historical": (raw.get("meta") or {}).get("total"),
            },
            note="Count of failures in the API list with a 2026 failure date, as of this pull. Historical total is the API meta count, not this metric.",
        ))
    except Exception as e:
        metrics.append(rec("fdic_fail_ytd", "FDIC bank failures, 2026 year-to-date", False, note=str(e), url="https://www.fdic.gov/resources/resolutions/bank-failures/failed-bank-list/"))

    # --- OFR FSI (previously 403 on CSV); try again, stay honest ---
    ofr_urls = [
        "https://www.financialresearch.gov/financial-stress-index/data/fsi.csv",
        "https://www.financialresearch.gov/financial-stress-index/data/OFR_FSI.csv",
        "https://www.financialresearch.gov/financial-stress-index/OFRFsi.csv",
    ]
    ofr_ok = False
    ofr_note = ""
    for u in ofr_urls:
        try:
            b, status = get_bytes(u, timeout=20)
            text = b[:200].decode("utf-8", "replace")
            if status == 200 and ("FSI" in text or "date" in text.lower() or "OFR" in text) and "<html" not in text.lower():
                ofr_ok = True
                ofr_note = f"Fetched {u}"
                break
            ofr_note = f"{u} status={status} body_start={text[:80]!r}"
        except Exception as e:
            ofr_note = f"{u}: {e}"
    metrics.append(rec(
        "ofr_fsi", "OFR Financial Stress Index",
        ofr_ok, note=ofr_note or "No keyless public file accepted this pull (prior CSV requests returned HTTP 403).",
        src="Office of Financial Research FSI",
        url="https://www.financialresearch.gov/financial-stress-index/",
    ))

    # --- CFTC COT public reporting ---
    cot_urls = [
        "https://publicreporting.cftc.gov/resource/6dca-aqww.json?$limit=5&$order=report_date%20DESC",
        "https://publicreporting.cftc.gov/resource/jun7-fc8e.json?$limit=5",
    ]
    cot_ok = False
    cot_note = ""
    cot_extra = None
    for u in cot_urls:
        try:
            payload = get_json(u, timeout=25)
            if isinstance(payload, list) and payload:
                cot_ok = True
                cot_extra = payload[0]
                cot_note = f"{len(payload)} rows from {u}"
                break
            cot_note = f"{u}: unexpected payload type {type(payload).__name__}"
        except Exception as e:
            cot_note = f"{u}: {e}"
    metrics.append(rec(
        "cftc_cot", "CFTC Commitments of Traders (latest public row)",
        cot_ok, note=cot_note if cot_ok else f"Public COT JSON not parsed this build ({cot_note}). Official weekly reports remain at CFTC.",
        src="CFTC public reporting (keyless)",
        url="https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm",
        extra=cot_extra,
        obs=(cot_extra or {}).get("report_date") if isinstance(cot_extra, dict) else None,
    ))

    # Equity breadth: no keyless official feed confirmed
    metrics.append(rec(
        "eq_breadth", "U.S. equity market breadth",
        False,
        note="No keyless official breadth feed was parsed this build (Stooq daily CSV previously returned a challenge page; Finviz is a public page, not a board feed). Link-only.",
        src="Not fetched",
        url="https://finviz.com/",
    ))

    ok = sum(1 for m in metrics if m.get("ok"))
    na = sum(1 for m in metrics if not m.get("ok"))
    payload = {
        "pulled": pulled,
        "ok": ok,
        "unavailable": na,
        "metrics": metrics,
        "notes": notes,
        "disclaimer": "Values are official or computed from official series as documented. Thresholds used on the board are common analytical reference points, not validated standalone predictions. NBER dates U.S. recessions retrospectively.",
    }
    out = sys.argv[1] if len(sys.argv) > 1 else OUT_DEFAULT
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    print(f"Wrote {out} ok={ok} unavailable={na} pulled={pulled}")
    for m in metrics:
        flag = "OK" if m.get("ok") else "NA"
        print(f"  {flag} {m['id']}: v={m.get('v')} obs={m.get('obs')} {m.get('note') or ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
