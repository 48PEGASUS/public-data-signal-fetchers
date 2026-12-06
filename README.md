# Public-data signal fetchers

**Label:** Working script

## What it is

Small Python scripts that pull free, official public data into tidy JSON files. They are the data layer behind Pegasus Sentinel, a concept dashboard of public signals.

| Script | What it pulls |
|---|---|
| `fetch_cyber_metrics.py` | CISA Known Exploited Vulnerabilities, FIRST EPSS, Feodo Tracker blocklist, CISA advisories |
| `fetch_econ_warning_metrics.py` | Public economic early-warning series |
| `fetch_defense_metrics.py` | Public defense and conflict series, including the Geopolitical Risk index |
| `fetch_airquality_metrics.py` | Official air-quality data |
| `fetch_emergency_metrics.py` | National Weather Service alerts and FEMA declarations |
| `fetch_infra_metrics.py` | Critical-infrastructure status from public sources |
| `fetch_shortage_metrics.py` | openFDA drug-shortage counts |
| `fetch_gap_metrics.py` | Additional official series that fill gaps in the others |

Rules the scripts follow: use official or public sources only, never invent a value, and never get around a 401, 403, 404 or 410. When a source fails, the series is marked `unavailable` with the reason.

## How to run

Python 3.10 or newer. Most scripts use only the standard library.

```bash
cd fetchers
python fetch_cyber_metrics.py
```

Output goes to `fetchers/data/` (ignored by git).

Optional settings:

- `AIRNOW_API_KEY`: if set, `fetch_gap_metrics.py` also pulls AirNow. Without it, AirNow is skipped.
- `XLRD_PYTHON`: path to a Python that has `xlrd` 1.2 installed, for the Geopolitical Risk `.xls` files (`pip install -r requirements.txt`). Without it, those series are marked unavailable.
- `GPR_CACHE_DIR`: where to keep the downloaded `.xls` files.

Never commit API keys. Put them in your environment or a local `.env` file, which git ignores.

## Screenshots

Screenshots coming soon.

---

Built by 48PEGASUS · [jgbrowning.com](https://jgbrowning.com)
