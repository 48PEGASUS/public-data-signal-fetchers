#!/usr/bin/env python3
"""Keyless official emergency metrics for Pegasus Sentinel (NWS alerts, FEMA declarations)."""
from __future__ import annotations
import json, urllib.parse, urllib.request, time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UA = "PegasusSentinelFetcher/1.0 (+https://jgbrowning.com)"
OUT = Path(__file__).resolve().parent / "data" / "emergency_metrics_latest.json"
CT = ZoneInfo("America/Chicago")
STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())

def get_json(url: str, timeout: int = 60):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode()), r.status

def stamp():
    now = datetime.now(timezone.utc)
    return now.astimezone(CT).strftime("%a, %b %-d, %Y · %-I:%M %p CT"), now.strftime("%Y-%m-%dT%H:%M:%SZ")

def fetch_nws():
    d, _ = get_json("https://api.weather.gov/alerts/active/count")
    areas = {k: int(v) for k, v in (d.get("areas") or {}).items() if k in STATES}
    return {
        "ok": True,
        "total": int(d["total"]),
        "land": int(d["land"]),
        "marine": int(d["marine"]),
        "states": areas,
        "states_with_alerts": len(areas),
        "zero": sorted(STATES - set(areas)),
        "src": "api.weather.gov/alerts/active/count",
        "url": "https://api.weather.gov/alerts/active/count",
        "note": "Area-code counts may include marine alerts for coastal states. Land/marine split is the official national breakdown.",
    }

def fetch_nhc():
    d, _ = get_json("https://www.nhc.noaa.gov/CurrentStorms.json")
    storms = d.get("activeStorms") or d.get("currentStorms") or []
    if not storms and isinstance(d, dict):
        # file is typically { "activeStorms": [...] }
        for v in d.values():
            if isinstance(v, list):
                storms = v
                break
    n = len(storms) if isinstance(storms, list) else None
    return {"ok": n is not None, "n": n or 0, "src": "NHC CurrentStorms.json", "url": "https://www.nhc.noaa.gov/CurrentStorms.json"}

def fetch_fema():
    fields = "disasterNumber,femaDeclarationString,state,declarationType,declarationTitle,declarationDate,incidentType,incidentEndDate"
    base = "https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries"
    filt = "declarationDate gt '2026-01-01T00:00:00.000z'"
    skip = 0
    rows = []
    count = None
    rundate = None
    while True:
        url = f"{base}?$filter={urllib.parse.quote(filt)}&$select={fields}&$top=1000&$skip={skip}&$count=true"
        d, _ = get_json(url)
        rundate = d["metadata"]["rundate"]
        if count is None:
            count = d["metadata"]["count"]
        chunk = d.get("DisasterDeclarationsSummaries") or []
        rows.extend(chunk)
        if len(rows) >= count or not chunk:
            break
        skip += 1000
        time.sleep(0.15)
    uniq = {}
    by_state = {}
    open_by_state = {}
    types = {}
    decl = {}
    for r in rows:
        n = r["disasterNumber"]
        uniq[n] = r
        types[r.get("incidentType") or "?"] = types.get(r.get("incidentType") or "?", 0) + 1
        decl[r.get("declarationType") or "?"] = decl.get(r.get("declarationType") or "?", 0) + 1
        by_state.setdefault(r.get("state"), set()).add(n)
    # recount unique types
    types = {}
    decl = {}
    open_u = {}
    for r in uniq.values():
        types[r.get("incidentType") or "?"] = types.get(r.get("incidentType") or "?", 0) + 1
        decl[r.get("declarationType") or "?"] = decl.get(r.get("declarationType") or "?", 0) + 1
        if r.get("incidentEndDate") is None:
            open_u[r["disasterNumber"]] = r
            open_by_state.setdefault(r.get("state"), set()).add(r["disasterNumber"])
    recents = sorted(uniq.values(), key=lambda x: x["declarationDate"], reverse=True)
    return {
        "ok": True,
        "rundate": rundate,
        "ytd_designations": count,
        "ytd_unique": len(uniq),
        "ytd_open_unique": len(open_u),
        "ytd_by_type": types,
        "ytd_by_decl": decl,
        "ytd_by_state": {k: len(v) for k, v in sorted(by_state.items())},
        "ytd_open_by_state": {k: len(v) for k, v in sorted(open_by_state.items())},
        "ytd_fire": types.get("Fire", 0),
        "ytd_flood": types.get("Flood", 0),
        "ytd_dr": decl.get("DR", 0),
        "recent": [{
            "disasterNumber": r["disasterNumber"],
            "id": r["femaDeclarationString"],
            "state": r["state"],
            "type": r["declarationType"],
            "title": r["declarationTitle"],
            "incident": r["incidentType"],
            "declared": r["declarationDate"][:10],
            "incidentEnd": (r.get("incidentEndDate") or "")[:10] if r.get("incidentEndDate") else None,
            "href": f"https://www.fema.gov/disaster/{r['disasterNumber']}",
        } for r in recents[:20]],
        "src": "OpenFEMA DisasterDeclarationsSummaries v2",
        "url": "https://www.fema.gov/about/reports-and-data/openfema",
        "note": "Unique disaster numbers (DR/EM/FM), not county designation rows. 2026 calendar year is filtered on declarationDate. Open = unique 2026 declarations with a null incidentEndDate.",
    }

def main():
    local, z = stamp()
    out = {"generatedAt": local, "generatedAtUtc": z, "nws": None, "nhc": None, "fema": None, "errors": []}
    try:
        out["nws"] = fetch_nws()
    except Exception as e:
        out["errors"].append(f"nws: {e}")
        out["nws"] = {"ok": False, "error": str(e)}
    try:
        out["nhc"] = fetch_nhc()
    except Exception as e:
        out["errors"].append(f"nhc: {e}")
        out["nhc"] = {"ok": False, "error": str(e)}
    try:
        out["fema"] = fetch_fema()
    except Exception as e:
        out["errors"].append(f"fema: {e}")
        out["fema"] = {"ok": False, "error": str(e)}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2))
    print("wrote", OUT, "errors", out["errors"])
    if out.get("nws", {}).get("ok"):
        print("NWS", out["nws"]["total"], "land", out["nws"]["land"], "marine", out["nws"]["marine"], "states", out["nws"]["states_with_alerts"])
    if out.get("fema", {}).get("ok"):
        print("FEMA unique", out["fema"]["ytd_unique"], "open", out["fema"]["ytd_open_unique"], "designations", out["fema"]["ytd_designations"])

if __name__ == "__main__":
    main()
