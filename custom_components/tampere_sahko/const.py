"""Constants for Tampere Sähkö."""
DOMAIN = "tampere_sahko"
CONF_GSRN = "gsrn"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
AUTH_BASE = "https://api.asiakas.omanrg.fi"
API_BASE = "https://public.mittaus.omanrg.fi/api/gen"
SCAN_INTERVAL_MINUTES = 15
BACKFILL_DAYS = 1  # yesterday + today; the data endpoint is slow (~50 s per day)
