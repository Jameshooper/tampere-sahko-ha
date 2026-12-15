# Tampere Sähkö – 15 min consumption (Home Assistant)

Custom integration for Tampere Sähkö / Tampereen Sähköverkko metering data from `mittaus.omanrg.fi`.

- Polls every 15 min, backfills the last 3 days.
- Sensor `Consumption (last 15 min)` (kWh, with `interval_start`).
- Imports external statistics `tampere_sahko:consumption_<GSRN>` for the Energy dashboard (HA statistics are hourly buckets, so the dashboard shows hourly; the sensor and its history keep the 15 min values).

## Install
Copy `custom_components/tampere_sahko` into your HA config (or add this repo to HACS as a custom repository), restart, then add **Tampere Sähkö** under Settings → Devices & services. Enter the GSRN and your OmaNRG email and password. The integration signs in itself and signs in again when the token expires. Strong (bank ID) login is not supported, only email + password.

## Status: untested against the live service
The login flow (`api.asiakas.omanrg.fi`: CSRF cookie, `credentials-authentication`, user type, `/v2/bearer`) and the data call (`/api/gen/meter_reading_yh?gsrn=…&year=YYYY-MM-DD&timestep=PT15M`) were read from the sites' JavaScript and never run with real credentials. Check the first refresh in the HA log; `custom_components.tampere_sahko` debug logging will show where it fails.
