#!/usr/bin/env python3
"""Fetch keyless public cyber-threat series for Pegasus Sentinel.

Sources (official / public, no API key):
  - CISA Known Exploited Vulnerabilities JSON
  - FIRST.org EPSS API (documented filters only; the default page is not a ranking)
  - Feodo Tracker public IP blocklist JSON
  - CISA ICS advisories RSS and CISA alerts RSS

URLhaus public exports return 410 / API 401, ThreatFox API 401, and
ransomware.live JSON paths 404 as of this script's last probe. Those rows
are marked unavailable and the official sites are linked. Never invent
values; never circumvent a 401/410/404.
"""
from __future__ import annotations

import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

UA = "PegasusSentinelFetcher/1.0 (+https://jgbrowning.com)"
CTX = ssl.create_default_context()
OUT_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "cyber_metrics_latest.json")
CT = timezone(timedelta(hours=-6))

KEV_JSON = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
EPSS_API = "https://api.first.org/data/v1/epss"
FEODO_JSON = "https://feodotracker.abuse.ch/downloads/ipblocklist.json"
ICS_RSS = "https://www.cisa.gov/cybersecurity-advisories/ics-advisories.xml"
ALERTS_RSS = "https://www.cisa.gov/uscert/ncas/current-activity.xml"  # redirects to official alerts feed

# Probes that are expected to be unavailable; recorded honestly.
UNAVAIL_PROBES = [
    ("urlhaus_recent", "https://urlhaus.abuse.ch/downloads/json_recent/", "https://urlhaus.abuse.ch/", "URLhaus recent JSON export"),
    ("threatfox_iocs", "https://threatfox-api.abuse.ch/api/v1/", "https://threatfox.abuse.ch/", "ThreatFox API"),
    ("ransom_recent", "https://ransomware.live/api/recent", "https://www.ransomware.live/", "ransomware.live recent API"),
]


def now_ct() -> str:
    return datetime.now(CT).strftime("%Y-%m-%dT%H:%M:%S-06:00")


def today_ct():
    return datetime.now(CT).date()


def get_bytes(url: str, timeout: int = 60) -> tuple[bytes, int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json,application/xml,text/xml,*/*"})
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        return r.read(), int(getattr(r, "status", 200) or 200), r.geturl()


def rec_fail(ident: str, url: str, err: Exception) -> dict[str, Any]:
    code = getattr(err, "code", None)
    return {
        "id": ident,
        "status": "unavailable",
        "url": url,
        "error": f"{type(err).__name__}" + (f" {code}" if code else ""),
        "detail": str(err)[:300],
        "obs": today_ct().isoformat(),
    }


def parse_rss(url: str) -> list[dict[str, Any]]:
    raw, status, final = get_bytes(url, timeout=90)
    text = raw.decode("utf-8", "replace")
    items = re.findall(r"<item>(.*?)</item>", text, re.S | re.I)
    recs: list[dict[str, Any]] = []
    for it in items:
        def tag(name: str) -> str:
            m = re.search(rf"<{name}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{name}>", it, re.S | re.I)
            return re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else ""
        title, link, pub = tag("title"), tag("link"), tag("pubDate")
        dt: Optional[datetime] = None
        if pub:
            try:
                dt = parsedate_to_datetime(pub)
            except Exception:
                try:
                    dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
                except Exception:
                    dt = None
        recs.append({
            "title": title,
            "link": link,
            "pub": pub,
            "date": dt.astimezone(CT).date().isoformat() if dt else None,
        })
    return recs


def fetch_kev() -> dict[str, Any]:
    raw, status, final = get_bytes(KEV_JSON)
    data = json.loads(raw.decode("utf-8"))
    vulns = data.get("vulnerabilities") or []
    today = today_ct()
    cut = today - timedelta(days=30)

    def dadd(v: dict) -> Optional[Any]:
        try:
            return datetime.strptime((v.get("dateAdded") or "")[:10], "%Y-%m-%d").date()
        except Exception:
            return None

    months: Counter = Counter()
    adds_30 = 0
    recent = []
    for v in vulns:
        d = dadd(v)
        if d:
            months[d.strftime("%Y-%m")] += 1
            if d >= cut:
                adds_30 += 1
            if d >= datetime(2026, 10, 31).date():
                recent.append(v)
    recent.sort(key=lambda v: v.get("dateAdded") or "", reverse=True)
    nov = [v for v in vulns if dadd(v) and dadd(v) >= datetime(2026, 11, 1).date()]
    return {
        "id": "kev",
        "status": "ok",
        "url": KEV_JSON,
        "catalogVersion": data.get("catalogVersion"),
        "dateReleased": data.get("dateReleased"),
        "total": len(vulns),
        "adds_30d": adds_30,
        "window": f"{cut.isoformat()} to {today.isoformat()}",
        "obs": today.isoformat(),
        "months": {k: months[k] for k in sorted(months)[-6:]},
        "nov_mtd": len(nov),
        "added_since_oct31": [
            {
                "cve": v.get("cveID"),
                "vendor": v.get("vendorProject"),
                "product": v.get("product"),
                "name": v.get("vulnerabilityName"),
                "dateAdded": v.get("dateAdded"),
                "dueDate": v.get("dueDate"),
                "ransomware": v.get("knownRansomwareCampaignUse"),
            }
            for v in recent
        ],
    }


def fetch_epss() -> dict[str, Any]:
    def q(params: str) -> dict:
        raw, _, _ = get_bytes(f"{EPSS_API}?{params}", timeout=45)
        return json.loads(raw.decode("utf-8"))

    meta = q("limit=1")
    total = meta.get("total")
    date = ((meta.get("data") or [{}])[0] or {}).get("date")
    gt70 = q("epss-gt=0.7&limit=1").get("total")
    gt95 = q("epss-gt=0.95&limit=1").get("total")
    gt99_payload = q("epss-gt=0.99&limit=300")
    gt99 = gt99_payload.get("total")
    rows = gt99_payload.get("data") or []
    ceiling = None
    ties = 0
    if rows:
        best = max(float(x["epss"]) for x in rows)
        tied = [x for x in rows if float(x["epss"]) == best]
        ties = len(tied)
        ceiling = {"epss": best, "ties": ties, "sample_cves": [x["cve"] for x in tied[:8]], "date": date}
    return {
        "id": "epss",
        "status": "ok",
        "url": EPSS_API,
        "obs": date or today_ct().isoformat(),
        "scored": total,
        "gt70": gt70,
        "gt95": gt95,
        "gt99": gt99,
        "gt99_fetched": len(rows),
        "ceiling": ceiling,
        "note": "The default EPSS API page is not a high-score ranking. Counts use documented epss-gt filters. order=!epss did not return a descending ranking in this pull.",
    }


def fetch_feodo() -> dict[str, Any]:
    raw, status, final = get_bytes(FEODO_JSON)
    rows = json.loads(raw.decode("utf-8"))
    if not isinstance(rows, list):
        raise ValueError("Feodo JSON was not a list")
    by_status = Counter((r.get("status") or "unknown") for r in rows)
    by_mal = Counter((r.get("malware") or "unknown") for r in rows)
    online = [r for r in rows if (r.get("status") or "").lower() == "online"]
    last_online = [r.get("last_online") for r in online if r.get("last_online")]
    return {
        "id": "feodo",
        "status": "ok",
        "url": FEODO_JSON,
        "obs": today_ct().isoformat(),
        "listed": len(rows),
        "by_status": dict(by_status),
        "by_malware": dict(by_mal),
        "online": len(online),
        "online_last_online_fields": last_online,
        "note": (
            f"Public JSON listed {len(rows)} entries this pull "
            f"({by_status.get('online', 0)} status=online, {by_status.get('offline', 0)} offline). "
            "This is the official public file, not a historic botnet census. "
            "The board shows counts only and links to Feodo Tracker; IP addresses are not republished."
        ),
    }


def fetch_rss_metric(ident: str, url: str, label: str) -> dict[str, Any]:
    recs = parse_rss(url)
    today = today_ct()
    cut = today - timedelta(days=30)
    dated = [r for r in recs if r.get("date")]
    in30 = [r for r in dated if r["date"] >= cut.isoformat()]
    return {
        "id": ident,
        "status": "ok",
        "url": url,
        "obs": today.isoformat(),
        "feed_items": len(recs),
        "dated": len(dated),
        "in_last_30d": len(in30),
        "newest": dated[0]["date"] if dated else None,
        "recent": recs[:12],
        "note": (
            f"CISA {label} RSS returned the {len(recs)} most recent items; "
            f"{len(in30)} have pubDates in the last 30 days ({cut.isoformat()} to {today.isoformat()}). "
            "If more than this feed length were published in the window, older items would have rolled off."
        ),
    }


def probe_unavailable(ident: str, url: str, site: str, label: str) -> dict[str, Any]:
    try:
        get_bytes(url, timeout=20)
        return {
            "id": ident,
            "status": "unexpected_ok",
            "url": url,
            "site": site,
            "obs": today_ct().isoformat(),
            "note": f"{label} responded unexpectedly; inspect before shipping a live count.",
        }
    except Exception as e:
        rec = rec_fail(ident, url, e)
        rec["site"] = site
        rec["label"] = label
        rec["note"] = f"{label} is not available keyless this pull. Official site remains {site}."
        return rec


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else OUT_DEFAULT
    rows: dict[str, Any] = {"pulled": now_ct(), "metrics": {}}
    errors: list[str] = []

    try:
        rows["metrics"]["kev"] = fetch_kev()
    except Exception as e:
        rows["metrics"]["kev"] = rec_fail("kev", KEV_JSON, e)
        errors.append(f"kev: {e}")

    try:
        rows["metrics"]["epss"] = fetch_epss()
    except Exception as e:
        rows["metrics"]["epss"] = rec_fail("epss", EPSS_API, e)
        errors.append(f"epss: {e}")

    try:
        rows["metrics"]["feodo"] = fetch_feodo()
    except Exception as e:
        rows["metrics"]["feodo"] = rec_fail("feodo", FEODO_JSON, e)
        errors.append(f"feodo: {e}")

    try:
        rows["metrics"]["ics"] = fetch_rss_metric("ics_adv30", ICS_RSS, "ICS advisories")
    except Exception as e:
        rows["metrics"]["ics"] = rec_fail("ics_adv30", ICS_RSS, e)
        errors.append(f"ics: {e}")

    try:
        rows["metrics"]["alerts"] = fetch_rss_metric("cisa_alerts30", ALERTS_RSS, "alerts")
    except Exception as e:
        rows["metrics"]["alerts"] = rec_fail("cisa_alerts30", ALERTS_RSS, e)
        errors.append(f"alerts: {e}")

    unavail = []
    for ident, url, site, label in UNAVAIL_PROBES:
        rec = probe_unavailable(ident, url, site, label)
        unavail.append(rec)
        rows["metrics"][ident] = rec
    rows["errors"] = errors

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(rows, f, indent=2)
        f.write("\n")
    print(f"wrote {out_path}")
    kev = rows["metrics"].get("kev", {})
    epss = rows["metrics"].get("epss", {})
    feodo = rows["metrics"].get("feodo", {})
    ics = rows["metrics"].get("ics", {})
    alerts = rows["metrics"].get("alerts", {})
    print("KEV", kev.get("status"), "total", kev.get("total"), "adds_30d", kev.get("adds_30d"), "catalog", kev.get("catalogVersion"))
    print("EPSS", epss.get("status"), "scored", epss.get("scored"), "gt70", epss.get("gt70"), "gt95", epss.get("gt95"), "gt99", epss.get("gt99"))
    print("FEODO", feodo.get("status"), "listed", feodo.get("listed"), "online", feodo.get("online"))
    print("ICS", ics.get("status"), "feed", ics.get("feed_items"), "in30", ics.get("in_last_30d"), "newest", ics.get("newest"))
    print("ALERTS", alerts.get("status"), "feed", alerts.get("feed_items"), "in30", alerts.get("in_last_30d"), "newest", alerts.get("newest"))
    for rec in unavail:
        print("UNAVAIL", rec["id"], rec.get("status"), rec.get("error"))
    if errors:
        print("ERRORS", errors)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
