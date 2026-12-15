"""Config flow: every path, against the mock service."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tampere_sahko import api as api_mod
from custom_components.tampere_sahko.const import DOMAIN

from .conftest import make_entry, setup_entry
from .mock_omanrg import DUMMY_EMAIL, DUMMY_GSRN, DUMMY_PASSWORD, OTHER_GSRN

GOOD = {"gsrn": DUMMY_GSRN, "email": DUMMY_EMAIL, "password": DUMMY_PASSWORD}


async def _submit(hass, data):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert r["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(r["flow_id"], data)


async def test_success_creates_entry(hass, mock_service):
    r = await _submit(hass, {**GOOD, "gsrn": f"  {DUMMY_GSRN} "})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    assert r["data"]["gsrn"] == DUMMY_GSRN  # stripped
    assert r["result"].unique_id == DUMMY_GSRN
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_wrong_password(hass, mock_service):
    r = await _submit(hass, {**GOOD, "password": "wrong"})
    assert r["errors"] == {"base": "invalid_auth"}


async def test_wrong_email(hass, mock_service):
    r = await _submit(hass, {**GOOD, "email": "nobody@example.invalid"})
    assert r["errors"] == {"base": "invalid_auth"}


@pytest.mark.parametrize("gsrn", ["", "123", "64300000000000000X", "6430000000000000011", "643000000000000001/../x", "643000000000000001\n"])
async def test_invalid_gsrn(hass, mock_service, gsrn):
    r = await _submit(hass, {**GOOD, "gsrn": gsrn})
    if gsrn.strip() == DUMMY_GSRN:
        pytest.skip("whitespace is stripped by design")
    assert r["errors"] == {"gsrn": "invalid_gsrn"}
    assert mock_service.calls["/api/csrf-token"] == 0  # no network call for bad input


async def test_gsrn_not_on_account(hass, mock_service):
    r = await _submit(hass, {**GOOD, "gsrn": OTHER_GSRN})
    assert r["errors"] == {"base": "gsrn_not_found"}


async def test_duplicate_aborts(hass, mock_service):
    make_entry().add_to_hass(hass)
    r = await _submit(hass, GOOD)
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "already_configured"


@pytest.mark.parametrize("path,status", [("/api/csrf-token", 500), ("/api/customerships", 502), ("/api/auth/access/token/user-123/v2/bearer", 503), ("/api/gen/customer_data_with_token", 500)])
async def test_service_errors(hass, mock_service, path, status):
    mock_service.fail[path] = [status]
    r = await _submit(hass, GOOD)
    assert r["errors"] == {"base": "cannot_connect"}


async def test_login_429_rate_limited(hass, mock_service):
    mock_service.fail["/api/auth/login/credentials-authentication"] = [429]
    r = await _submit(hass, GOOD)
    assert r["errors"] == {"base": "cannot_connect"}


async def test_html_instead_of_json(hass, mock_service):
    mock_service.raw["/api/customerships"] = "<html>maintenance</html>"
    r = await _submit(hass, GOOD)
    assert r["errors"] == {"base": "cannot_connect"}


async def test_network_down(hass, mock_service):
    with patch.object(api_mod, "AUTH_BASE", "http://127.0.0.1:9"):
        r = await _submit(hass, GOOD)
    assert r["errors"] == {"base": "cannot_connect"}


async def test_reauth_updates_password(hass, mock_service):
    entry = make_entry(password="old")
    entry.add_to_hass(hass)
    r = await entry.start_reauth_flow(hass)
    assert r["step_id"] == "reauth_confirm"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"email": DUMMY_EMAIL, "password": "wrong"})
    assert r["errors"] == {"base": "invalid_auth"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"email": DUMMY_EMAIL, "password": DUMMY_PASSWORD})
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "reauth_successful"
    assert entry.data["password"] == DUMMY_PASSWORD
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_old_metering_point_rejected(hass, mock_service):
    mock_service.old_gsrns = [OTHER_GSRN]
    r = await _submit(hass, {**GOOD, "gsrn": OTHER_GSRN})
    assert r["errors"] == {"base": "gsrn_not_found"}


async def test_failed_attempts_close_sessions(hass, mock_service):
    """Each validation uses its own session and closes it."""
    from custom_components.tampere_sahko import config_flow as cf
    created = []
    orig = cf.new_session

    def spy(h, **kw):
        s = orig(h, **kw)
        created.append(s)
        return s

    with patch.object(cf, "new_session", spy):
        r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        for _ in range(3):
            r = await hass.config_entries.flow.async_configure(r["flow_id"], {**GOOD, "password": "wrong"})
            assert r["errors"] == {"base": "invalid_auth"}
    assert len(created) == 3
    assert all(s.closed for s in created)
