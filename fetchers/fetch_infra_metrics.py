#!/usr/bin/env python3
"""Critical infrastructure fetch. PowerOutage.us has returned 403 to this fetcher; no outage count is invented."""
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import urllib.request
UA="PegasusSentinelFetcher/1.0 (+https://jgbrowning.com)"
OUT=Path(__file__).resolve().parent / "data" / "infra_metrics_latest.json"
CT=ZoneInfo("America/Chicago")
def main():
    now=datetime.now(timezone.utc)
    status={"ok":False,"error":"not fetched"}
    try:
        req=urllib.request.Request("https://poweroutage.us", headers={"User-Agent":UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            status={"ok":False,"http":r.status,"error":"no keyless machine-readable national outage count parsed"}
    except Exception as e:
        status={"ok":False,"error":str(e)[:200]}
    out={
        "generatedAt": now.astimezone(CT).strftime("%a, %b %-d, %Y · %-I:%M %p CT"),
        "generatedAtUtc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "poweroutage": status,
        "note": "National customer-outage counts are unavailable (PowerOutage.us did not yield a keyless official series). Energy tiles on the page are reused EIA/FRED registry metrics. No outage total is estimated.",
        "reused": ["ngstor","diesel","refutil","nws","gasstk"],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2))
    print("wrote", OUT, "poweroutage", status)
if __name__=="__main__":
    main()
