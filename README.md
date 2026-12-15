# Tampere Sähkö – 15 min consumption (Home Assistant)

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)

Custom integration for Tampere Sähkö / Tampereen Sähköverkko metering data from `mittaus.omanrg.fi`. Not affiliated with Tampereen Energia or Tampereen Sähköverkko.

## What it does
- Polls every 15 minutes and reads today and yesterday. The service publishes data with a delay of several hours.
- If a past day has no 15 min data (for example before the smart meter started reporting it), it reads that day's hourly values (`PT1H`) instead.
- Imports external statistics `tampere_sahko:consumption_<GSRN>` for the Energy dashboard. Home Assistant statistics are hourly, so the dashboard shows hours; the sensors keep the 15 min values.

Sensors:
| Sensor | Meaning |
|---|---|
| Consumption (last 15 min) | kWh of the newest interval, with `interval_start` |
| Consumption today | kWh read for today so far |
| Consumption yesterday | kWh read for yesterday; attribute `complete` says whether every hour is in |
| Latest data time | End of the newest interval |
| Data delay | Minutes between now and the newest interval |

For the Energy dashboard, add the statistic **Tampere Sähkö &lt;GSRN&gt;** as grid consumption. Don't also add the sensors, or consumption is counted twice.

## Install
**HACS:** HACS → ⋮ → Custom repositories → add `https://github.com/Jameshooper/tampere-sahko-ha`, category *Integration*. Download **Tampere Sähkö**, then restart Home Assistant.

**Manual:** copy `custom_components/tampere_sahko` into your Home Assistant `config/custom_components/` and restart.

Then add **Tampere Sähkö** under Settings → Devices & services. Enter the GSRN (18 digits, in the mittaus.omanrg.fi link as `gsrn=...`) and your OmaNRG email and password. Only email + password login works; strong (bank ID) login is not supported.

The email and password are stored in Home Assistant's config entry storage (`.storage/core.config_entries`, unencrypted, like other integrations) and are sent only to `api.asiakas.omanrg.fi` to sign in. The integration signs in again when its token expires.

Languages: English, Finnish.

Each refresh rewrites the statistics for today and yesterday, so hours that were still incomplete and values corrected by the service are picked up. Invalid values (negative, or over 100 kWh in 15 min) are skipped and logged.

## Troubleshooting
Enable debug logging for the integration (Settings → Devices & services → Tampere Sähkö → Enable debug logging). Each refresh logs how many intervals each day returned. **Download diagnostics** on the same page gives a report with the email, password, GSRN and tokens removed.

## Status
The login flow and data endpoints were checked against the live service in December 2026.

## Development
Tests run against a local mock of the OmaNRG service with dummy data:
```bash
python3.13 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
python -m pytest tests/
```
Security issues: see [SECURITY.md](SECURITY.md).
