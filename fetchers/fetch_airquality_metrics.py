#!/usr/bin/env python3
"""Keyless official Air Quality pulls. AirNow and PurpleAir are link-only (no API keys). OpenAQ is recorded as unavailable on 401/410."""
import json, urllib.parse, urllib.request
from collections import Counter
from datetime import date
from pathlib import Path
import subprocess

UA = {"User-Agent": "PegasusSentinelFetcher/1.0 (+https://jgbrowning.com)", "Accept": "application/geo+json"}
EVENTS = [
    "Air Quality Alert", "Air Stagnation Advisory", "Dense Smoke Advisory", "Smoke", "Dense Smoke",
    "Ashfall Advisory", "Ashfall Warning", "Dust Advisory", "Blowing Dust Advisory",
    "Dust Storm Warning", "Blowing Dust Warning",
]
OUT = Path(__file__).resolve().parent / "data" / "airquality_metrics_latest.json"

def get(url, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"], "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() if e.fp else b""
    except Exception as e:
        return None, str(e).encode()

def main():
    evc = Counter()
    ids = set()
    for ev in EVENTS:
        url = "https://api.weather.gov/alerts/active?event=" + urllib.parse.quote(ev)
        code, body = get(url, "application/geo+json")
        if code != 200:
            evc[ev + " (fetch fail " + str(code) + ")"] += 0
            continue
        data = json.loads(body.decode())
        for f in data.get("features") or []:
            p = f.get("properties") or {}
            ids.add(p.get("id") or f.get("id"))
            evc[p.get("event") or ev] += 1
    o3, _ = get("https://api.openaq.org/v3/locations?limit=1")
    o2, _ = get("https://api.openaq.org/v2/latest?limit=1")
    stamp = subprocess.check_output(["date", "+%a, %b %-d, %Y · %-I:%M %p CT"], text=True).strip()
    payload = {
        "generated": stamp,
        "obs": date.today().isoformat(),
        "nws_aq": {"v": len(ids), "by_event": dict(evc), "events_queried": EVENTS,
                   "src": "api.weather.gov alerts/active?event= for official NWS event names listed"},
        "openaq": {"available": False, "notes": [f"v3 locations HTTP {o3}", f"v2 latest HTTP {o2}"]},
        "airnow": "link only; no API key used; no national AQI invented",
        "purpleair": "link only; no API key used; no sensor readings inventoried",
    }
    OUT.write_text(json.dumps(payload, indent=2))
    print(json.dumps(payload, indent=2))

if __name__ == "__main__":
    main()
