"""Hermetic unit tests: a caller cannot choose the model or the temperature of a Driver.

Okareo picks both. `Driver`, `MultiTurnDriver` and `generate_driver_prompt` still accept
the old arguments, ignore the values and warn once. The SDK sends no Driver model. A
Driver reply carries the temperature Okareo runs the Driver at and, from a server
released before this change, a `model_id`; the SDK reads both shapes. Servers released
before Okareo picked both require a temperature on a new Driver, so the SDK sends the
value those servers used by default, 0.8; later servers ignore it. These tests mock the
HTTP layer (no server, no network).
"""

import json
import warnings
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Union
from uuid import UUID

import pytest
from pytest_httpx import HTTPXMock

from okareo.model_under_test import CustomMultiturnTarget, Driver, MultiTurnDriver
from okareo.okareo import Okareo
from okareo_api_client.models.driver_model_response import DriverModelResponse
from okareo_api_client.models.scenario_set_response import ScenarioSetResponse
from okareo_api_client.models.scenario_type import ScenarioType
from okareo_api_client.models.voice_driver_model_response import (
    VoiceDriverModelResponse,
)

MOCK_UUID = "0156f5d7-4ac4-4568-9d44-24750aa08d1a"
TEMPERATURE_OLDER_SERVERS_REQUIRE = 0.8
CALLER_TEMPERATURE = 0.3

DRIVER_FROM_A_SERVER_THAT_RETURNS_A_MODEL: Dict[str, Any] = {
    "id": MOCK_UUID,
    "name": "driver",
    "temperature": 0.8,
    "model_id": "gpt-4o-mini",
    "prompt_template": "Ask where the order is.",
    "time_created": "2026-12-09T00:00:00",
}
DRIVER_FROM_A_SERVER_THAT_PICKS_THE_MODEL: Dict[str, Any] = {
    "id": MOCK_UUID,
    "name": "driver",
    "temperature": 0.8,
    "prompt_template": "Ask where the order is.",
    "time_created": "2026-12-09T00:00:00",
}
DRIVER_RESPONSES = pytest.mark.parametrize(
    "driver_response",
    [
        DRIVER_FROM_A_SERVER_THAT_RETURNS_A_MODEL,
        DRIVER_FROM_A_SERVER_THAT_PICKS_THE_MODEL,
    ],
    ids=["with-model", "without-model"],
)


class _Agent(CustomMultiturnTarget):
    def invoke(
        self,
        messages: List[dict[str, str]],
        scenario_input: Optional[Union[dict, list, str]] = None,
        session_id: Optional[str] = None,
    ) -> Any:
        return "Hello"


@pytest.fixture
def okareo_client(httpx_mock: HTTPXMock) -> Okareo:
    httpx_mock.add_response(
        json=[
            {
                "id": MOCK_UUID,
                "name": "Global",
                "onboarding_status": "onboarding_status",
                "tags": [],
                "additional_properties": {},
            }
        ],
        status_code=201,
    )
    return Okareo("foo", "http://mocked.com")


def _request_body(httpx_mock: HTTPXMock, method: str, path: str) -> Any:
    requests = [
        r
        for r in httpx_mock.get_requests()
        if r.method == method and r.url.path == path
    ]
    assert len(requests) == 1
    return json.loads(requests[0].content.decode("utf-8"))


def _deprecation_warnings(call: Callable[[], Any]) -> tuple[Any, list]:
    """What ``call`` returns, and the DeprecationWarnings it emitted."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = call()
    return result, [w for w in caught if issubclass(w.category, DeprecationWarning)]


def _assert_one_warning_at_the_caller(caught: list, argument: str) -> None:
    assert len(caught) == 1, [str(w.message) for w in caught]
    message = str(caught[0].message)
    assert argument in message
    assert "ignored" in message
    assert "Okareo picks" in message
    assert caught[0].filename == __file__


@pytest.mark.parametrize(
    "setting",
    [
        {"temperature": CALLER_TEMPERATURE},
        {"model_id": "openai/gpt-4o"},
        {"model_id": "openai/gpt-4o", "temperature": CALLER_TEMPERATURE},
    ],
    ids=["temperature", "model_id", "both"],
)
def test_driver_accepts_a_model_setting_ignores_it_and_warns_once(
    setting: Dict[str, Any],
) -> None:
    driver, caught = _deprecation_warnings(lambda: Driver(name="driver", **setting))

    _assert_one_warning_at_the_caller(caught, next(iter(setting)))
    assert "model_id" not in driver.to_dict()
    assert "temperature" not in driver.to_dict()
    assert driver == Driver(name="driver", time_created=driver.time_created)


def test_a_driver_with_no_model_setting_does_not_warn() -> None:
    _, caught = _deprecation_warnings(lambda: Driver(name="driver"))

    assert caught == []


@pytest.mark.parametrize(
    "setting",
    [
        {"driver_temperature": CALLER_TEMPERATURE},
        {"driver_model_id": "openai/gpt-4o"},
        {"driver_model_id": "openai/gpt-4o", "driver_temperature": CALLER_TEMPERATURE},
    ],
    ids=["driver_temperature", "driver_model_id", "both"],
)
def test_multiturn_driver_accepts_a_model_setting_ignores_it_and_warns_once(
    setting: Dict[str, Any],
) -> None:
    driver, caught = _deprecation_warnings(
        lambda: MultiTurnDriver(target=_Agent(name="agent"), **setting)
    )

    _assert_one_warning_at_the_caller(caught, next(iter(setting)))
    sent = driver.params()["deprecated_params"]
    assert "driver_model_id" not in sent
    assert sent["driver_temperature"] == TEMPERATURE_OLDER_SERVERS_REQUIRE


def test_a_multiturn_driver_with_no_model_setting_does_not_warn() -> None:
    _, caught = _deprecation_warnings(
        lambda: MultiTurnDriver(target=_Agent(name="agent"))
    )

    assert caught == []


def test_multiturn_driver_sends_no_model_and_the_temperature_older_servers_require() -> (
    None
):
    sent = MultiTurnDriver(target=_Agent(name="agent")).params()["deprecated_params"]

    assert "driver_model_id" not in sent
    assert sent["driver_temperature"] == TEMPERATURE_OLDER_SERVERS_REQUIRE


def test_a_driver_made_with_a_temperature_is_saved_without_it(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        json=DRIVER_FROM_A_SERVER_THAT_PICKS_THE_MODEL, status_code=201
    )
    with pytest.warns(DeprecationWarning):
        driver = Driver(
            name="driver",
            prompt_template="Ask where the order is.",
            temperature=CALLER_TEMPERATURE,
        )

    saved = okareo_client.create_or_update_driver(driver)

    body = _request_body(httpx_mock, "POST", "/v0/driver")
    assert "model_id" not in body
    assert body["temperature"] == TEMPERATURE_OLDER_SERVERS_REQUIRE
    assert str(saved.id) == MOCK_UUID


def test_generate_driver_prompt_accepts_a_temperature_ignores_it_and_warns_once(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        json={"driver_prompt": "Ask where the order is.", "suggested_name": "Asker"},
        status_code=200,
    )

    driver, caught = _deprecation_warnings(
        lambda: okareo_client.generate_driver_prompt(
            "someone asking about an order",
            temperature=CALLER_TEMPERATURE,
            voice_tone="calm",
        )
    )

    _assert_one_warning_at_the_caller(caught, "temperature")
    assert driver.name == "Asker"
    assert driver.voice_tone == "calm"
    assert "temperature" not in driver.to_dict()
    sent = _request_body(httpx_mock, "POST", "/v0/generate_driver_prompt")
    assert "temperature" not in sent


def test_create_or_update_driver_sends_no_model_and_the_temperature_older_servers_require(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        json=DRIVER_FROM_A_SERVER_THAT_RETURNS_A_MODEL, status_code=201
    )

    okareo_client.create_or_update_driver(Driver(name="driver"))

    body = _request_body(httpx_mock, "POST", "/v0/driver")
    assert "model_id" not in body
    assert body["temperature"] == TEMPERATURE_OLDER_SERVERS_REQUIRE


def test_run_simulation_without_a_driver_sends_no_driver_model(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        json=DRIVER_FROM_A_SERVER_THAT_RETURNS_A_MODEL, status_code=201
    )
    httpx_mock.add_response(
        json={
            "id": MOCK_UUID,
            "name": "target",
            "target": {
                "type": "custom_endpoint",
                "next_message_params": {"url": "https://agent.example.com/chat"},
            },
        },
        status_code=200,
    )
    httpx_mock.add_response(
        json={
            "id": MOCK_UUID,
            "project_id": MOCK_UUID,
            "mut_id": MOCK_UUID,
            "scenario_set_id": MOCK_UUID,
            "name": "sim",
            "type": "MULTI_TURN",
        },
        status_code=201,
    )

    okareo_client.run_simulation(
        name="sim",
        scenario=ScenarioSetResponse(
            scenario_id=UUID(MOCK_UUID),
            project_id=UUID(MOCK_UUID),
            name="scenario",
            time_created=datetime.now(),
            type_=ScenarioType.SEED,
        ),
        target="target",
    )

    driver_body = _request_body(httpx_mock, "POST", "/v0/driver")
    assert driver_body["name"] == "default_driver"
    assert "model_id" not in driver_body
    assert driver_body["temperature"] == TEMPERATURE_OLDER_SERVERS_REQUIRE
    run_body = _request_body(httpx_mock, "POST", "/v0/test_run")
    assert "driver_model_id" not in run_body["simulation_params"]
    assert "driver_temperature" not in run_body["simulation_params"]


@DRIVER_RESPONSES
@pytest.mark.parametrize(
    "response_class", [DriverModelResponse, VoiceDriverModelResponse]
)
def test_a_driver_reply_is_read_with_its_temperature(
    response_class: Any, driver_response: Dict[str, Any]
) -> None:
    response = response_class.from_dict(driver_response)

    assert str(response.id) == MOCK_UUID
    assert response.temperature == 0.8
    assert response.prompt_template == "Ask where the order is."


@pytest.mark.parametrize(
    "response_class", [DriverModelResponse, VoiceDriverModelResponse]
)
def test_a_driver_reply_has_no_model_field(response_class: Any) -> None:
    response = response_class.from_dict(DRIVER_FROM_A_SERVER_THAT_PICKS_THE_MODEL)

    assert not hasattr(response, "model_id")
    assert "model_id" not in response.to_dict()


@DRIVER_RESPONSES
def test_create_or_update_driver_reads_the_driver(
    okareo_client: Okareo, httpx_mock: HTTPXMock, driver_response: Dict[str, Any]
) -> None:
    httpx_mock.add_response(json=driver_response, status_code=201)

    driver = okareo_client.create_or_update_driver(Driver(name="driver"))

    assert str(driver.id) == MOCK_UUID
    assert driver.prompt_template == "Ask where the order is."
    assert "temperature" not in driver.to_dict()


@DRIVER_RESPONSES
def test_get_driver_by_name_reads_the_driver(
    okareo_client: Okareo, httpx_mock: HTTPXMock, driver_response: Dict[str, Any]
) -> None:
    httpx_mock.add_response(json=driver_response, status_code=200)

    driver = okareo_client.get_driver_by_name("driver")

    assert str(driver.id) == MOCK_UUID
    assert driver.prompt_template == "Ask where the order is."
