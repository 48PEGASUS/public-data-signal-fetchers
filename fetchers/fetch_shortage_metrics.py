#!/usr/bin/env python3
"""Official shortage pulls from openFDA JSON only. Do not parse FDA HTML."""
import json, urllib.request, subprocess
from datetime import date
from pathlib import Path

UA = "PegasusSentinelFetcher/1.0 (+https://jgbrowning.com)"
OUT = Path(__file__).resolve().parent / "data" / "shortage_metrics_latest.json"

def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

def main():
    counts = get("https://api.fda.gov/drug/shortages.json?count=status")
    meta1 = get("https://api.fda.gov/drug/shortages.json?limit=1")
    status = {row["term"]: row["count"] for row in (counts.get("results") or []) if "term" in row and "count" in row}
    stamp = subprocess.check_output(["date", "+%a, %b %-d, %Y · %-I:%M %p CT"], text=True).strip()
    payload = {
        "generated": stamp,
        "obs": date.today().isoformat(),
        "openfda": {
            "endpoint": "https://api.fda.gov/drug/shortages.json?count=status",
            "last_updated": (counts.get("meta") or {}).get("last_updated"),
            "status": status,
            "total_records_limit1_meta": ((meta1.get("meta") or {}).get("results") or {}).get("total"),
            "disclaimer": "openFDA: Do not rely on openFDA to make decisions regarding medical care. Results should be treated as unvalidated.",
        },
        "not_used": "FDA HTML was not parsed. A prior HTML parse that appeared to say ok 2025 is not shipped.",
        "formula": "No keyless official national infant-formula shortage count was parsed. Official FDA infant-formula page is linked.",
        "devices": "No keyless official medical-device shortage list was parsed. Official FDA medical-device safety page is linked.",
    }
    OUT.write_text(json.dumps(payload, indent=2))
    print(json.dumps(payload, indent=2))

if __name__ == "__main__":
    main()
