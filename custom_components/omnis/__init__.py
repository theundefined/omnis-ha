import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType

from omnis.client import OmnisClient
from .const import DOMAIN, DEFAULT_BASE_URL
from .coordinator import OmnisCoordinator

SERVICE_RENEW_LOAN = "renew_loan"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_LOAN_ID = "loan_id"

SERVICE_RENEW_LOAN_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_LOAN_ID): cv.string,
    }
)

PLATFORMS = [Platform.SENSOR, Platform.CALENDAR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    hass.data.setdefault(DOMAIN, {})

    async def handle_renew_loan(call: ServiceCall) -> None:
        # Only loaded entries are kept in hass.data
        data = hass.data[DOMAIN].get(call.data[ATTR_CONFIG_ENTRY_ID])
        if data is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="entry_not_loaded"
            )
        await data["coordinator"].async_renew_loan(call.data[ATTR_LOAN_ID])

    hass.services.async_register(
        DOMAIN, SERVICE_RENEW_LOAN, handle_renew_loan, SERVICE_RENEW_LOAN_SCHEMA
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Each account gets its own HTTP client: the login session lives in cookies,
    # so sharing HA's client would mix sessions of accounts in the same library.
    # Created in the executor, as building the SSL context does blocking I/O.
    client = await hass.async_add_executor_job(
        OmnisClient, entry.data.get(CONF_URL, DEFAULT_BASE_URL)
    )
    coordinator = OmnisCoordinator(hass, entry, client)

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await client.close()
        raise

    hass.data[DOMAIN][entry.entry_id] = {
        "coordinator": coordinator,
        "client": client,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        await data["client"].close()

    return unload_ok
