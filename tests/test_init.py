import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
import voluptuous as vol

from custom_components.omnis.const import DOMAIN

from .conftest import REJECTED, make_loan

ROOT = Path(__file__).parent.parent


async def poll(hass):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=61))
    await hass.async_block_till_done(wait_background_tasks=True)


def state(hass, unique_id, domain="sensor"):
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    return hass.states.get(entity_id) if entity_id else None


async def renew(hass, **data):
    await hass.services.async_call(DOMAIN, "renew_loan", data, blocking=True)


def reauth_flows(hass):
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_setup_and_unload(hass, library, loaded_entry):
    assert loaded_entry.state is ConfigEntryState.LOADED
    client = hass.data[DOMAIN]["entry1"]["client"]

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    assert loaded_entry.state is ConfigEntryState.NOT_LOADED
    assert client.client.is_closed
    assert "entry1" not in hass.data[DOMAIN]


async def test_unique_ids_are_stable(hass, loaded_entry):
    """Changing these would lose the users' history and customizations."""
    entities = er.async_entries_for_config_entry(er.async_get(hass), "entry1")
    assert {entity.unique_id for entity in entities} == {
        "entry1_total_loans",
        "entry1_fines",
        "entry1_next_due",
        "entry1_holds_ready",
        "entry1_Filia 1",
        "entry1_calendar",
    }


@pytest.mark.parametrize("expired_as_http_200", [False, True])
async def test_expired_session_is_renewed_in_same_update(
    hass, library, loaded_entry, expired_as_http_200
):
    library.expired_as_http_200 = expired_as_http_200
    library.expire_session()
    library.loans.append(make_loan("loan-2"))

    await poll(hass)

    assert state(hass, "entry1_total_loans").state == "2"
    assert library.logins == 2


async def test_session_is_reused_between_updates(hass, library, loaded_entry):
    await poll(hass)
    assert library.logins == 1


async def test_wrong_password_at_setup_starts_reauth(hass, library, entry):
    library.password = "changed"
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass)) == 1


async def test_password_changed_while_running_starts_reauth(
    hass, library, loaded_entry
):
    library.password = "changed"
    library.expire_session()
    await poll(hass)

    assert state(hass, "entry1_total_loans").state == "unavailable"
    assert len(reauth_flows(hass)) == 1


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("no route"),
        httpx.Response(503),
        httpx.Response(200, text="<html>Maintenance</html>"),
    ],
)
async def test_library_failure_is_not_an_auth_failure(hass, library, entry, error):
    library.login_error = error
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not reauth_flows(hass)


async def test_renew_loan(hass, library, loaded_entry):
    library.loans = [make_loan(due="20270214")]
    await renew(hass, config_entry_id="entry1", loan_id="loan-1")

    assert library.renewed == ["loan-1"]
    assert state(hass, "entry1_next_due").attributes["due_date_str"] == "20270214"


async def test_renew_loan_with_expired_session(hass, library, loaded_entry):
    library.expire_session()
    await renew(hass, config_entry_id="entry1", loan_id="loan-1")
    assert library.renewed == ["loan-1"]


async def test_renew_loan_after_failed_update(hass, library, loaded_entry):
    library.expire_session()
    library.login_error = httpx.ConnectError("no route")
    await poll(hass)
    library.login_error = None

    await renew(hass, config_entry_id="entry1", loan_id="loan-1")
    assert library.renewed == ["loan-1"]


@pytest.mark.parametrize(
    "response", [httpx.Response(200, json=REJECTED), httpx.Response(500)]
)
async def test_failed_renewal_is_reported(hass, library, loaded_entry, response):
    library.renew_response = response
    with pytest.raises(HomeAssistantError) as err:
        await renew(hass, config_entry_id="entry1", loan_id="loan-1")
    assert err.value.translation_key == "renew_failed"


async def test_renew_loan_with_wrong_password_starts_reauth(
    hass, library, loaded_entry
):
    library.password = "changed"
    library.expire_session()
    with pytest.raises(HomeAssistantError):
        await renew(hass, config_entry_id="entry1", loan_id="loan-1")
    await hass.async_block_till_done()
    assert len(reauth_flows(hass)) == 1


async def test_rejected_password_is_not_retried_until_reauth(
    hass, library, loaded_entry
):
    """Repeated logins with a wrong password could lock the account."""
    library.password = "changed"
    library.expire_session()
    logins = library.logins
    for _ in range(5):
        with pytest.raises(HomeAssistantError):
            await renew(hass, config_entry_id="entry1", loan_id="loan-1")
    await poll(hass)
    assert library.logins == logins + 1

    [flow] = reauth_flows(hass)
    await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"password": "changed"}
    )
    await hass.async_block_till_done()
    await renew(hass, config_entry_id="entry1", loan_id="loan-1")
    assert library.renewed == ["loan-1"]
    assert not reauth_flows(hass)


async def test_renew_loan_validates_input(hass, library, loaded_entry):
    with pytest.raises(vol.Invalid):
        await renew(hass, config_entry_id="entry1")
    with pytest.raises(ServiceValidationError):
        await renew(hass, config_entry_id="other", loan_id="loan-1")

    # The service stays registered, so automations using it remain valid
    await hass.config_entries.async_unload("entry1")
    with pytest.raises(ServiceValidationError):
        await renew(hass, config_entry_id="entry1", loan_id="loan-1")


def test_tests_use_omnis_py_from_manifest():
    manifest = json.loads(
        (ROOT / "custom_components/omnis/manifest.json").read_text("utf-8")
    )
    requirements = (ROOT / "requirements_test.txt").read_text("utf-8").splitlines()
    assert set(manifest["requirements"]) <= set(requirements)


def test_translations_have_the_same_keys():
    def keys(node, path=""):
        if not isinstance(node, dict):
            return {path}
        return {k for key in node for k in keys(node[key], f"{path}/{key}")}

    en, pl = (
        json.loads(
            (ROOT / f"custom_components/omnis/translations/{lang}.json").read_text(
                "utf-8"
            )
        )
        for lang in ("en", "pl")
    )
    assert keys(en) == keys(pl)
