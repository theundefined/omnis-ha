import httpx
import pytest

from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from custom_components.omnis.config_flow import CUSTOM_LIBRARY_NAME
from custom_components.omnis.const import DOMAIN

from .conftest import BASE_URL

CUSTOM = {"url": BASE_URL, "institution": "TEST", "view": "TEST:VIEW"}


async def submit(hass, username="card-1", password="secret", custom=CUSTOM):
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert flow["step_id"] == "user"
    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {"username": username, "password": password, "library": CUSTOM_LIBRARY_NAME},
    )
    assert flow["step_id"] == "custom"
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], custom)
    await hass.async_block_till_done()
    return result


async def test_creates_entry(hass, library):
    result = await submit(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test Reader (card-1)"
    assert result["data"] == {
        "username": "card-1",
        "password": "secret",
        "library": CUSTOM_LIBRARY_NAME,
        **CUSTOM,
    }


async def test_trailing_slash_in_url(hass, library):
    result = await submit(hass, custom={**CUSTOM, "url": f"{BASE_URL}/ "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["url"] == BASE_URL


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (httpx.Response(401), "auth"),
        (httpx.ConnectTimeout("timeout"), "cannot_connect"),
        (httpx.Response(503), "cannot_connect"),
        (httpx.Response(200, text="<html>Maintenance</html>"), "unknown"),
    ],
)
async def test_error_is_shown_and_flow_can_be_finished(hass, library, error, key):
    library.login_error = error
    result = await submit(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": key}

    library.login_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"username": "card-1", "password": "secret", "library": CUSTOM_LIBRARY_NAME},
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CUSTOM)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_same_account_cannot_be_added_twice(hass, library, loaded_entry):
    result = await submit(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    result = await submit(hass, username="card-2")
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reauth(hass, library, loaded_entry):
    library.password = "changed"
    library.expire_session()
    result = await loaded_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["username"] == "card-1"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "typo"}
    )
    assert result["errors"] == {"base": "auth"}
    assert loaded_entry.data["password"] == "secret"

    old_data = dict(loaded_entry.data)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "changed"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert loaded_entry.data == {**old_data, "password": "changed"}
    assert loaded_entry.state.name == "LOADED"
