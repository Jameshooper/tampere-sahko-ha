"""Fixtures: HA test instance + local mock of the OmaNRG service (dummy data only)."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from aiohttp import CookieJar
from aiohttp.test_utils import TestServer
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tampere_sahko import api as api_mod
from custom_components.tampere_sahko.const import CONF_EMAIL, CONF_GSRN, CONF_PASSWORD, DOMAIN

from .mock_omanrg import DUMMY_EMAIL, DUMMY_GSRN, DUMMY_PASSWORD, MockState, catch_all_app, make_app


@pytest.fixture(autouse=True)
async def _env(recorder_mock, enable_custom_integrations, hass):
    await hass.config.async_set_time_zone("Europe/Helsinki")
    yield


@pytest.fixture
async def mock_service(hass, socket_enabled):
    state = MockState()
    server = TestServer(make_app(state), host="127.0.0.1")
    await server.start_server()
    base = f"http://127.0.0.1:{server.port}"
    # Test-only: aiohttp's default jar ignores cookies from IP hosts; the real service uses hostnames.
    with patch.object(api_mod, "AUTH_BASE", base), patch.object(api_mod, "API_BASE", base + "/api/gen"), \
         patch.object(api_mod, "CookieJar", lambda: CookieJar(unsafe=True)):
        state.base = base
        yield state
    await server.close()


@pytest.fixture
async def other_origin(hass, mock_service):
    server = TestServer(catch_all_app(mock_service), host="127.0.0.1")
    await server.start_server()
    yield f"http://127.0.0.1:{server.port}"
    await server.close()


def make_entry(gsrn=DUMMY_GSRN, password=DUMMY_PASSWORD) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN, unique_id=gsrn, title=f"Tampere Sähkö {gsrn}",
        data={CONF_GSRN: gsrn, CONF_EMAIL: DUMMY_EMAIL, CONF_PASSWORD: password},
    )


async def setup_entry(hass, entry):
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry.runtime_data
