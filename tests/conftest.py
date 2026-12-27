"""Fixtures: a fake library server; only HTTP is mocked, omnis-py runs for real."""

import base64
import json

import httpx
import pytest
import respx

from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omnis.const import CONF_INSTITUTION, CONF_VIEW, DOMAIN

BASE_URL = "https://library.example"
# What Primo returns, with HTTP 200, for a session it doesn't accept
REJECTED = {
    "status": "failed",
    "reply-code": "0002",
    "reply-text": "The patron ID is invalid",
    "data": None,
}


def make_loan(loan_id="loan-1", due="20270115", branch="Filia 1", **extra):
    return {
        "loanid": loan_id,
        "mmsid": f"mms-{loan_id}",
        "title": f"Book {loan_id}",
        "author": "Author",
        "duedate": due,
        "duehour": "2359",
        "loandate": "20261215",
        "loanstatus": "Active",
        "ilsinstitutionname": "Library",
        "mainlocationname": branch,
        "itembarcode": f"barcode-{loan_id}",
        "renew": "Y",
        **extra,
    }


def make_hold(title, status, available):
    return {
        "requestid": f"request-{title}",
        "title": title,
        "holdstatus": status,
        "available": available,
        "cancel": "Y",
        "pickuplocationname": "Filia 1",
    }


class FakeLibrary:
    """Minimal Primo server, with switches for the failure modes."""

    def __init__(self, router):
        self.password = "secret"
        self.loans = [make_loan()]
        self.holds = []
        self.requests_error = None  # httpx.Response
        self.valid_tokens = set()
        self.logins = 0
        self.renewed = []
        self.expired_as_http_200 = False
        self.login_error = None  # Exception or httpx.Response
        self.renew_response = httpx.Response(200, json={"status": "ok"})

        account = "/primaws/rest/priv/myaccount"
        router.get("/discovery/search").respond(200)
        router.post("/primaws/suprimaLogin").mock(side_effect=self._login)
        router.get(f"{account}/counters").mock(side_effect=self._counters)
        router.get(f"{account}/loans").mock(side_effect=self._loans)
        router.get(f"{account}/requests").mock(side_effect=self._requests)
        router.post(f"{account}/renew_loans").mock(side_effect=self._renew)

    def expire_session(self):
        self.valid_tokens.clear()

    def _login(self, request):
        self.logins += 1
        if isinstance(self.login_error, Exception):
            raise self.login_error
        if self.login_error is not None:
            return self.login_error
        form = httpx.QueryParams(request.content.decode())
        if form["password"] != self.password:
            return httpx.Response(401)
        payload = {
            "displayName": "Test Reader",
            "userName": form["username"],
            "n": self.logins,
        }
        encoded = base64.b64encode(json.dumps(payload).encode()).decode()
        token = f"header.{encoded}.signature"
        self.valid_tokens.add(token)
        return httpx.Response(200, json={"jwtData": f'"{token}"'})

    def _unauthorized(self, request):
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token in self.valid_tokens:
            return None
        if self.expired_as_http_200:
            return httpx.Response(200, json=REJECTED)
        return httpx.Response(401)

    def _counters(self, request):
        actions = [
            {"type": "Loans", "value": str(len(self.loans))},
            {"type": "Requests", "value": "0"},
            {"type": "Fines", "value": "1.50"},
        ]
        return self._unauthorized(request) or httpx.Response(
            200, json={"data": {"listofactions": {"action": actions}}}
        )

    def _loans(self, request):
        return self._unauthorized(request) or httpx.Response(
            200, json={"data": {"loans": {"loan": self.loans, "showmore": []}}}
        )

    def _requests(self, request):
        # Without holds, Primo leaves the whole category out
        data = {"holds": {"hold": self.holds}} if self.holds else {}
        return (
            self._unauthorized(request)
            or self.requests_error
            or httpx.Response(200, json={"data": data})
        )

    def _renew(self, request):
        if error := self._unauthorized(request):
            return error
        self.renewed.append(json.loads(request.content)["id"])
        return self.renew_response


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def library():
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as router:
        yield FakeLibrary(router)


@pytest.fixture
def entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="entry1",
        title="Test Reader (card-1)",
        data={
            CONF_USERNAME: "card-1",
            CONF_PASSWORD: "secret",
            CONF_URL: BASE_URL,
            CONF_INSTITUTION: "TEST",
            CONF_VIEW: "TEST:VIEW",
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def loaded_entry(hass, library, entry):
    await hass.config.async_set_time_zone("Europe/Warsaw")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
