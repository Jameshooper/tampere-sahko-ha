# Security policy

## Reporting a vulnerability
Please report security issues privately through GitHub: **Security → Report a vulnerability** on this repository. Don't open a public issue.

Include what you found, how to reproduce it, and which version you tested. You'll get an answer within a week.

## Scope
- The integration code in `custom_components/tampere_sahko`.
- How it handles your OmaNRG email, password, tokens, GSRN and consumption data.

The OmaNRG service itself (`omanrg.fi`) is run by Tampereen Energia and Tampereen Sähköverkko and is out of scope. Report issues with it to them.

## How credentials are handled
- The email and password are stored in Home Assistant's config entry storage (`.storage/core.config_entries`), like other integrations' credentials. Protect your Home Assistant configuration directory and backups accordingly.
- They are sent only to `https://api.asiakas.omanrg.fi`, in a JSON request body over HTTPS with certificate verification.
- Access tokens are kept in memory only and are never logged.
- The password is used only to start an OmaNRG web session. Data tokens (valid about 2 hours) are renewed from that session, so the password is sent again only when the session has ended. **Download diagnostics** shows how often the password was used and how long the session cookie lives (names and lifetimes only, never values).
- Diagnostics downloads remove the email, password, GSRN and tokens.
