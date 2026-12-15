# Tampere Sähkö – 15 min consumption (Home Assistant)

Custom integration for Tampere Sähkö / Tampereen Sähköverkko metering data from `mittaus.omanrg.fi`.

- Polls every 15 min, backfills the last 3 days.
- Sensor `Consumption (last 15 min)` (kWh, with `interval_start`).
- Imports external statistics `tampere_sahko:consumption_<GSRN>` for the Energy dashboard (HA statistics are hourly buckets, so the dashboard shows hourly; the sensor and its history keep the 15 min values).

## Install
Copy `custom_components/tampere_sahko` into your HA config (or add this repo to HACS as a custom repository), restart, then add **Tampere Sähkö** under Settings → Devices & services. Enter the GSRN and your OmaNRG email and password. The integration signs in itself and signs in again when the token expires. Strong (bank ID) login is not supported, only email + password.

## Status
The login flow and data endpoints were checked against the live service (15 Dec 2026) from a logged-in browser session; the Home Assistant side has not been run yet. The service only holds 15 min data from when the smart meter started reporting it. For older days the integration falls back to hourly values (`PT1H`), so the Energy dashboard still gets them. Check the first refresh in the HA log; `custom_components.tampere_sahko` debug logging shows each step.
