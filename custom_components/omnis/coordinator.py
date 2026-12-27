import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
import logging
from typing import Any

import httpx

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from omnis.client import Hold, OmnisClient
from .const import DOMAIN, CONF_INSTITUTION, CONF_VIEW

_LOGGER = logging.getLogger(__name__)


def is_invalid_credentials(err: Exception) -> bool:
    """Tell whether OmnisClient.login() failed because of a wrong login or password.

    omnis-py has no dedicated exception, and a plain ValueError check would also
    match JSON and pydantic errors (e.g. a maintenance page instead of JSON).
    """
    return isinstance(err, ValueError) and str(err).startswith("Invalid credentials")


class RequestRejected(Exception):
    """Primo answered HTTP 200, but with a failure envelope in the body."""


def _raise_if_rejected(response: Any) -> None:
    if not isinstance(response, dict):
        return
    code = response.get("reply-code")
    if response.get("status") == "failed" or code not in (None, "0000"):
        raise RequestRejected(response.get("reply-text") or f"reply-code {code}")


def _may_be_expired_session(err: Exception) -> bool:
    """Tell whether a new login could help.

    Besides 401/403, Primo answers an invalid session with HTTP 200 and
    {"status": "failed", "data": null}, which omnis-py trips over (AttributeError).
    """
    if isinstance(err, httpx.HTTPStatusError):
        return err.response.status_code in (401, 403)
    return isinstance(err, (AttributeError, RequestRejected))


class OmnisCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches account data and keeps the login session alive."""

    config_entry: ConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: OmnisClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(hours=1),  # Library data doesn't change often
        )
        self.client = client
        # The session is shared by polling and services; don't log in concurrently.
        self._lock = asyncio.Lock()
        # Repeating a rejected password could get the account locked. A successful
        # reauth reloads the entry, which creates a new coordinator.
        self._credentials_rejected = False

    async def _async_login(self) -> None:
        if self._credentials_rejected:
            raise ConfigEntryAuthFailed("The library rejected the saved password")

        data = self.config_entry.data
        try:
            await self.client.login(
                data[CONF_USERNAME],
                data[CONF_PASSWORD],
                data.get(CONF_INSTITUTION),
                data.get(CONF_VIEW),
            )
        except ValueError as err:
            if is_invalid_credentials(err):
                self._credentials_rejected = True
                raise ConfigEntryAuthFailed(str(err)) from err
            raise

    async def _async_call[_T](self, func: Callable[[], Awaitable[_T]]) -> _T:
        """Run func while logged in, logging in again once if the session expired."""
        async with self._lock:
            if self.client.token:
                try:
                    return await func()
                except Exception as err:
                    if not _may_be_expired_session(err):
                        raise
                    _LOGGER.debug("Session may have expired, logging in again")
                    self.client.token = None

            await self._async_login()
            return await func()

    async def _async_get_holds(self) -> list[Hold] | None:
        """Return holds, or None if unknown: loans matter more, so don't fail."""
        try:
            requests = await self.client.get_requests()
        except Exception as err:
            _LOGGER.warning("Could not fetch holds: %s", err)
            return None
        holds = [request.hold for request in requests if request.category == "hold"]
        if None in holds:
            # omnis-py couldn't parse it; a count without it would be misleading
            _LOGGER.warning("Unexpected format of %s hold(s)", holds.count(None))
            return None
        return holds

    async def _async_update_data(self) -> dict[str, Any]:
        async def fetch() -> dict[str, Any]:
            return {
                "user_info": await self.client.get_user_info(),
                "loans": await self.client.get_loans(),
                "holds": await self._async_get_holds(),
            }

        try:
            return await self._async_call(fetch)
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            self.client.token = None  # Force re-login on next update
            raise UpdateFailed(f"Error communicating with API: {err}") from err

    async def async_renew_loan(self, loan_id: str) -> None:
        """Renew a loan and refresh the data."""

        async def renew() -> None:
            _raise_if_rejected(await self.client.renew_loan(loan_id))

        try:
            await self._async_call(renew)
        except ConfigEntryAuthFailed:
            self.config_entry.async_start_reauth(self.hass)
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="renew_failed",
                translation_placeholders={"error": str(err) or type(err).__name__},
            ) from err

        await self.async_refresh()
