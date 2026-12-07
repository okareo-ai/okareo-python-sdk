import json
import os
import re
from typing import Any, Optional, Union

import httpx
import pytest
from okareo_tests.common import API_KEY, CODE_CHECKS_DISABLED, random_string
from pytest_httpx import HTTPXMock

from okareo import Okareo
from okareo.model_under_test import (
    CustomEndpointTarget,
    CustomModel,
    CustomMultiturnTarget,
    Driver,
    ModelInvocation,
    SessionConfig,
    Target,
    TurnConfig,
)
from okareo_api_client.models.scenario_set_create import ScenarioSetCreate
from okareo_api_client.models.seed_data import SeedData
from okareo_api_client.models.test_run_type import TestRunType

from .check_error_raise import Check

OKAREO_API_KEY = os.environ.get("OKAREO_API_KEY", "NOT SET")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "NOT SET")
base_url = os.environ.get("BASE_URL", "https://api.okareo.com")

MOCK_UUID = "0156f5d7-4ac4-4568-9d44-24750aa08d1a"


@pytest.fixture(scope="module")
def rnd() -> str:
    return random_string(5)


MOCK_ANSWERS = {
    ("GET", "/v0/projects"): [
        {
            "id": MOCK_UUID,
            "name": "Global",
            "onboarding_status": "onboarding_status",
            "tags": [],
            "additional_properties": {},
        }
    ],
    ("POST", "/v0/register_model"): {
        "id": MOCK_UUID,
        "project_id": MOCK_UUID,
        "version": 1,
        "name": "mocked target",
        "tags": [],
        "time_created": "2026-11-23T00:00:00",
    },
}


@pytest.fixture
def okareo(httpx_mock: HTTPXMock) -> Okareo:
    """A client on a mocked host that answers the Project list and a Target registration.

    One callback answers both, so a test that fails before registering a Target leaves nothing unrequested.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201, json=MOCK_ANSWERS[(request.method, request.url.path)]
        )

    httpx_mock.add_callback(answer)
    return Okareo("api-key", "http://mocked.com")


@pytest.fixture(scope="module")
def live_okareo() -> Okareo:
    return Okareo(api_key=API_KEY)


@pytest.fixture
def basic_scenario(rnd: str, live_okareo: Okareo) -> Any:
    scenario_set_create = ScenarioSetCreate(
        name=f"Test Scenario - {rnd}",
        seed_data=[SeedData(input_="Test input", result="Test result")],
    )
    return live_okareo.create_scenario_set(scenario_set_create)


class CustomModelWithDict(CustomMultiturnTarget):
    def invoke(self, messages: Any) -> Any:  # type: ignore
        return ModelInvocation(
            "Invalid response", messages, {"result": "dict response"}
        )


class EchoModel(CustomModel):
    def invoke(self, input_value: Union[dict, list, str]) -> ModelInvocation:
        return ModelInvocation(
            model_prediction=str(input_value), model_input=input_value
        )


class TestMultiturnErrors:
    """Tests for the errors the SDK raises itself, and for the errors a Simulation reaches the server with."""

    def _create_basic_target(self) -> Any:
        """Helper method to create a basic custom endpoint Target"""
        return CustomEndpointTarget(
            None, TurnConfig(url="https://api.example.com/message", method="POST")
        )

    def _create_basic_custom_target(self) -> Any:
        """Helper method to create a basic custom multiturn target"""
        return CustomModelWithDict(name="custom_target_with_dict")

    def _create_basic_stop_check(self) -> Any:
        """Helper method to create a basic stop check configuration"""
        return {"check_name": "model_refusal", "stop_on": False}

    def _create_basic_api_keys(self) -> Any:
        """Helper method to create basic API keys configuration"""
        return {"driver": OPENAI_API_KEY}

    def _register_and_expect_error(
        self,
        okareo: Any,
        target_config: Any,
        expected_error: str,
        driver_config: Any = None,
        run_config: Any = None,
        run_test: bool = False,
        basic_scenario: Any = None,
        api_keys: Any = None,
        checks: Any = None,
        sensitive_fields: Optional[list[str]] = None,
    ) -> None:
        """
        Helper method to register a model and optionally run a test, expecting an error.

        Args:
            okareo: Okareo instance
            target_config: Configuration for Target
            expected_error: Expected error message pattern
            driver_config: Configuration for Driver
            run_config: Configuration for test run
            run_test: Whether to run a test after registration
            basic_scenario: Scenario for test run
            api_keys: API keys for test run
            checks: Checks for test run
            sensitive_fields: Sensitive fields to redact in responses/error messages
        """

        if run_test:
            target = Target(**target_config)
            driver = Driver(**driver_config) if driver_config else None
            # Register target and driver
            target_mut = okareo.create_or_update_target(target)
            driver_mut = okareo.create_or_update_driver(driver) if driver else None

            extra_run_config = {
                "target": target_mut,
                "driver": driver_mut,
                "scenario": basic_scenario,
                "api_keys": api_keys or self._create_basic_api_keys(),
                "name": "Test Run",
                "checks": checks or ["model_refusal"],
                "sensitive_fields": sensitive_fields,
            }

            all_config = {**extra_run_config, **(run_config or {})}

            with pytest.raises(Exception, match=expected_error):
                okareo.run_simulation(**all_config)
        else:
            # Expect error during registration
            with pytest.raises(Exception, match=expected_error):
                target = Target(**target_config)
                driver = Driver(**driver_config) if driver_config else None
                # Register target and driver
                target_mut = okareo.create_or_update_target(target)
                driver_mut = okareo.create_or_update_driver(driver) if driver else None

    def test_missing_target(self, rnd: str, okareo: Any) -> None:
        """Test failure when target is missing"""
        target_config = {
            "name": f"Missing Target {rnd}"
            # target is missing
        }

        self._register_and_expect_error(
            okareo=okareo,
            target_config=target_config,
            expected_error=re.escape(
                "Target.__init__() missing 1 required positional argument: 'target'"
            ),
        )

    @pytest.mark.live
    def test_invalid_first_turn(
        self, rnd: str, basic_scenario: Any, live_okareo: Okareo
    ) -> None:
        """Test failure when first_turn is invalid"""
        run_config = {
            "max_turns": 2,
            "repeats": 1,
            "first_turn": "invalid",  # Should be 'driver' or 'target'
            "stop_check": self._create_basic_stop_check(),
        }
        target_config = {
            "target": self._create_basic_custom_target(),
            "name": f"Invalid First Turn {rnd}",
        }

        self._register_and_expect_error(
            live_okareo,
            target_config=target_config,
            run_config=run_config,
            expected_error="Invalid 'first_turn' value: 'invalid'. Must be either 'target' or 'driver'",
            run_test=True,
            basic_scenario=basic_scenario,
        )

    @pytest.mark.live
    def test_empty_stop_check(
        self, rnd: str, live_okareo: Okareo, basic_scenario: Any
    ) -> None:
        """Test failure when no checks are provided"""
        run_config = {
            "max_turns": 2,
            "repeats": 1,
            "stop_check": {"check_name": "", "stop_on": False},
        }

        target_config = {
            "target": self._create_basic_custom_target(),
            "name": f"Missing Checks {rnd}",
        }

        self._register_and_expect_error(
            okareo=live_okareo,
            target_config=target_config,
            run_config=run_config,
            expected_error="Invalid 'stop_check' configuration",
            run_test=True,
            basic_scenario=basic_scenario,
            checks=[],  # Empty list of checks
        )

    def test_invalid_stop_check(self, rnd: str, okareo: Any) -> None:
        """Test failure when stop_check is invalid"""
        run_config = {
            "max_turns": 2,
            "repeats": 1,
            "stop_check": {"invalid_field": "model_refusal"},  # Missing check_name
        }

        target_config = {
            "target": self._create_basic_target(),
            "name": f"Invalid Stop Check {rnd}",
        }

        self._register_and_expect_error(
            okareo=okareo,
            target_config=target_config,
            run_config=run_config,
            expected_error="got an unexpected keyword argument 'invalid_field'",
            run_test=True,
        )

    @pytest.mark.live
    def test_invalid_max_turns(
        self, rnd: str, basic_scenario: Any, live_okareo: Okareo
    ) -> None:
        """Test failure when max_turns is invalid"""
        max_turns_test_cases: Any = [
            {
                "name": f"Negative Max Turns {rnd}",
                "max_turns": 0,  # Zero value
                "error": "max_turns must be greater than 0",
            },
            {
                "name": f"Too High Max Turns {rnd}",
                "max_turns": 1000,  # Too high
                "error": "max_turns must be greater than 0 and less than 999",
            },
            {
                "name": f"Non-Integer Max Turns {rnd}",
                "max_turns": "many",  # Not an integer
                "error": "Invalid max_turns value",
            },
        ]

        for test_case in max_turns_test_cases:

            target_config = {
                "name": test_case["name"],
                "target": self._create_basic_custom_target(),
            }

            run_config = {
                "max_turns": test_case["max_turns"],
                "repeats": 1,
                "stop_check": self._create_basic_stop_check(),
            }

            self._register_and_expect_error(
                okareo=live_okareo,
                target_config=target_config,
                run_config=run_config,
                expected_error=test_case["error"],
                run_test=True,
                basic_scenario=basic_scenario,
            )

    def _create_custom_endpoint_configs(
        self,
        start_status_code: int = 201,
        next_status_code: int = 200,
        api_key: str = OKAREO_API_KEY,
    ) -> Any:
        """Helper method to create custom endpoint configurations"""
        api_headers = json.dumps(
            {"api-key": api_key, "Content-Type": "application/json; charset=utf-8"}
        )

        start_config = SessionConfig(
            url=f"{base_url}/v0/custom_endpoint_stub/create",
            method="POST",
            headers=api_headers,
            status_code=start_status_code,
            response_session_id_path="response.thread_id",
        )

        next_config = TurnConfig(
            url=f"{base_url}/v0/custom_endpoint_stub/message",
            method="POST",
            headers=api_headers,
            body=json.dumps(
                {"thread_id": "{session_id}", "message": "{latest_message}"}
            ),
            status_code=next_status_code,
            response_message_path="response.assistant_response",
        )

        end_config = SessionConfig(
            url=f"{base_url}/v0/custom_endpoint_stub/end",
            method="POST",
            headers=api_headers,
            body=json.dumps({"thread_id": "{session_id}"}),
            status_code=start_status_code,
        )

        return start_config, next_config, end_config

    @pytest.mark.live
    def test_custom_endpoint_status_code_mismatch(
        self, rnd: str, basic_scenario: Any, live_okareo: Okareo
    ) -> None:
        """Test failure when expected status code doesn't match actual response status code"""
        # Create configs with mismatched status code
        start_config, next_config, end_config = self._create_custom_endpoint_configs(
            next_status_code=2000
        )  # Invalid status code

        target_config = {
            "target": CustomEndpointTarget(start_config, next_config, end_config),
            "name": f"Status Code Mismatch {rnd}",
        }

        run_config = {
            "max_turns": 2,
            "repeats": 1,
            "stop_check": self._create_basic_stop_check(),
        }

        self._register_and_expect_error(
            okareo=live_okareo,
            target_config=target_config,
            run_config=run_config,
            expected_error="did not match expected status code",
            run_test=True,
            basic_scenario=basic_scenario,
            api_keys={"openai": OPENAI_API_KEY},
        )

    @pytest.mark.live
    def test_custom_endpoint_sensitive_fields(
        self, rnd: str, basic_scenario: Any, live_okareo: Okareo
    ) -> None:
        """Test failure ensuring that sensitive fields are not leaked in error messages"""
        # Create configs with mismatched status code
        # Status code mismatch will be used to trigger an error, but assertions will target
        # the sensitive fields redaction in the error message.
        start_config, next_config, end_config = self._create_custom_endpoint_configs(
            start_status_code=2000
        )

        run_config = {
            "max_turns": 2,
            "repeats": 1,
            "stop_check": self._create_basic_stop_check(),
        }

        target_config = {
            "name": "Sensitive Fields Test " + rnd,
            "target": CustomEndpointTarget(start_config, next_config, end_config),
        }
        redacted_str = re.escape("*" * 16)
        exception_str_template = (
            "Response status code {status_code} did not match expected status code 2000. Response: .*. Request: [A-Z]+ https?://.*?, Headers: {'api-key': '"
            + redacted_str
            + "', 'Content-Type': 'application/json.*'}, Body: {}."
        )
        exception_str_match = exception_str_template.replace("{status_code}", "201")

        # Register the model with a custom endpoint that will fail.
        # Anticipate a redacted api-key
        self._register_and_expect_error(
            okareo=live_okareo,
            target_config=target_config,
            run_config=run_config,
            expected_error=exception_str_match,
            run_test=True,
            basic_scenario=basic_scenario,
            api_keys={"openai": OPENAI_API_KEY},
            sensitive_fields=["api-key"],
        )

        # Register the model using redacted api-key field with same sensitive fields.
        # Anticipate same failure as above
        start_config, next_config, end_config = self._create_custom_endpoint_configs(
            start_status_code=2000, api_key="****************"
        )

        run_config = {
            "max_turns": 2,
            "repeats": 1,
            "stop_check": self._create_basic_stop_check(),
        }

        target_config = {
            "target": CustomEndpointTarget(start_config, next_config, end_config),
            "name": "Sensitive Fields Test " + rnd,
        }

        exception_str_match = exception_str_template.replace("{status_code}", "201")
        # Register the model with a custom endpoint that will fail.
        # Anticipate a redacted api-key
        self._register_and_expect_error(
            okareo=live_okareo,
            target_config=target_config,
            run_config=run_config,
            expected_error=exception_str_match,
            run_test=True,
            basic_scenario=basic_scenario,
            api_keys={"openai": OPENAI_API_KEY},
            sensitive_fields=["api-key"],
        )

        # Register the model with an api-key that is not valid and no sensitive fields.
        # The value is not asterisks, so it replaces the key saved above and is sent as is.
        # Anticipate an auth error failure due to bad api-key, with the api-key still redacted
        start_config, next_config, end_config = self._create_custom_endpoint_configs(
            start_status_code=2000, api_key="not-a-valid-okareo-api-key"
        )

        target_config = {
            "target": CustomEndpointTarget(start_config, next_config, end_config),
            "name": "Sensitive Fields Test " + rnd,
        }

        exception_str_match = exception_str_template.replace("{status_code}", "401")
        self._register_and_expect_error(
            okareo=live_okareo,
            target_config=target_config,
            run_config=run_config,
            expected_error=exception_str_match,
            run_test=True,
            basic_scenario=basic_scenario,
            api_keys={"openai": OPENAI_API_KEY},
            sensitive_fields=[],  # a key that is not valid gets a 401, and the error does not show the key
        )

    @pytest.mark.live
    def test_nl_generation_no_checks(
        self, rnd: str, basic_scenario: Any, live_okareo: Okareo
    ) -> None:
        """Test failure when no checks are provided for NL_GENERATION test run"""
        target = EchoModel(name=f"No Checks NL Gen {rnd}")
        model_name = f"No Checks NL Gen {rnd}"

        # Register the model
        mut = live_okareo.register_model(name=model_name, model=target, update=True)

        # Run test with empty checks list
        with pytest.raises(Exception, match="No checks were provided"):
            mut.run_test(
                scenario=basic_scenario,
                name="Test Run",
                test_run_type=TestRunType.NL_GENERATION,
                checks=[],
            )

    @pytest.mark.live
    def test_nl_generation_invalid_checks(
        self, rnd: str, basic_scenario: Any, live_okareo: Okareo
    ) -> None:
        """Test failure when no checks are provided for NL_GENERATION test run"""
        target = EchoModel(name=f"No Checks NL Gen {rnd}")
        model_name = f"No Checks NL Gen {rnd}"

        # Register the model
        mut = live_okareo.register_model(name=model_name, model=target, update=True)

        # Run test with empty checks list
        with pytest.raises(
            Exception, match="One of more of the checks entered was invalid"
        ):
            mut.run_test(
                scenario=basic_scenario,
                name="Test Run",
                test_run_type=TestRunType.NL_GENERATION,
                checks=["asdf"],
            )

    @pytest.mark.live
    def test_custom_model_raises_value_error(
        self, rnd: str, live_okareo: Okareo
    ) -> None:
        """Test failure when custom model raises a ValueError during invocation."""

        # Define a custom model that raises a ValueError
        class ErrorRaisingModel(CustomMultiturnTarget):
            def invoke(self, messages: list[dict[str, str]]) -> ModelInvocation:  # type: ignore
                # Always raise a ValueError with a specific message
                raise ValueError("This is a deliberate error from the custom model")

        # Create the model instance
        custom_model = ErrorRaisingModel(name=f"error_model_{rnd}")

        target = Target(
            name=f"Error Model Test {rnd}",
            target=custom_model,
        )

        # Create a basic scenario
        seeds = [
            SeedData(
                input_="Hello, how are you today?",
                result="appropriate greeting response",
            ),
        ]

        scenario_set_create = ScenarioSetCreate(
            name=f"Error Model Test Scenario - {rnd}", seed_data=seeds
        )
        scenario = live_okareo.create_scenario_set(scenario_set_create)

        # Run the test and expect an error
        with pytest.raises(
            Exception, match="This is a deliberate error from the custom model"
        ):
            live_okareo.run_simulation(
                target=target,
                name=f"Error Model Test - {rnd}",
                api_key=OPENAI_API_KEY,
                scenario=scenario,
                max_turns=3,
                repeats=1,
                stop_check={"check_name": "model_refusal", "stop_on": False},
                checks=["task_completed"],
            )

    @pytest.mark.live
    def test_custom_model_parsing_error_from_return(
        self, rnd: str, live_okareo: Okareo
    ) -> None:
        """Test failure when custom model raises a ValueError during invocation."""

        # Define a custom model that raises a ValueError
        class ErrorRaisingModel(CustomMultiturnTarget):
            def invoke(self, messages: list[dict[str, str]]) -> Any:  # type: ignore
                # Always raise a ValueError with a specific message
                return "Not a modelinvocation object"

        # Create the model instance
        custom_model = ErrorRaisingModel(name=f"error_model_{rnd}")

        target = Target(
            name=f"Error Model Test {rnd}",
            target=custom_model,
        )

        # Create a basic scenario
        seeds = [
            SeedData(
                input_="Hello, how are you today?",
                result="appropriate greeting response",
            ),
        ]

        scenario_set_create = ScenarioSetCreate(
            name=f"Error Model Test Scenario - {rnd}", seed_data=seeds
        )
        scenario = live_okareo.create_scenario_set(scenario_set_create)

        # Run the test and expect an error
        with pytest.raises(
            Exception,
            match="CustomModel did not return a response, or we were unable to parse it.",
        ):
            live_okareo.run_simulation(
                target=target,
                name=f"Error Model Test - {rnd}",
                api_key=OPENAI_API_KEY,
                scenario=scenario,
                max_turns=3,
                repeats=1,
                stop_check={"check_name": "model_refusal", "stop_on": False},
                checks=[
                    "compression_ratio",
                    "are_all_params_expected",
                    "reverse_qa_quality",
                ],
            )

    @pytest.mark.live
    @CODE_CHECKS_DISABLED
    def test_multiturn_error_checks(self, rnd: str, live_okareo: Okareo) -> None:
        """Test that a crashing check is isolated and does not fail the run.

        Per-check crashes are now non-fatal: the simulation completes and the
        error is recorded in the check results rather than raising an exception.
        """
        # Create a custom check that raises an error
        live_okareo.create_or_update_check(
            name="error_check",
            description="error_check",
            check=Check(),
        )

        target = Target(
            name=f"Error Check MT {rnd}",
            target=self._create_basic_custom_target(),
        )

        # Create a basic scenario
        seeds = [
            SeedData(
                input_="Test input",
                result="Test result",
            ),
        ]

        scenario_set_create = ScenarioSetCreate(
            name=f"Error Check Test Scenario - {rnd}", seed_data=seeds
        )
        scenario = live_okareo.create_scenario_set(scenario_set_create)

        # Run test with crashing check — should complete without raising
        result = live_okareo.run_simulation(
            target=target,
            scenario=scenario,
            name="Test Run",
            max_turns=3,
            repeats=1,
            stop_check={"check_name": "model_refusal", "stop_on": False},
            checks=["error_check"],
        )
        assert result is not None
