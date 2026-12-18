"""Live integration tests for `Okareo.calibrate_check`.

The tests run against the backend at BASE_URL, and the model-based drafts make real judge calls.

Against a small finished Run that this module creates, they cover:

- one entry per test datapoint, and each entry names its datapoint;
- the verdicts of a model-based draft;
- the arguments that a model-based draft and a code-based draft receive;
- inspect-only mode, which returns the arguments and no verdicts;
- the Check config, which comes back unchanged;
- a bad placeholder, which the server refuses before it runs anything;
- calibration, which saves no Check and no test datapoint.
"""

from typing import Any, Union
from uuid import UUID

import pytest
from okareo_tests.common import API_KEY, random_string

from okareo import Okareo
from okareo.checks import CheckOutputType, ModelBasedCheck
from okareo.model_under_test import CustomModel, ModelInvocation
from okareo_api_client.models.find_test_data_point_payload import (
    FindTestDataPointPayload,
)
from okareo_api_client.models.scenario_set_create import ScenarioSetCreate
from okareo_api_client.models.seed_data import SeedData
from okareo_api_client.models.test_run_type import TestRunType

pytestmark = pytest.mark.live

CODE_CHECK_CONTENTS = """
from okareo.checks import CodeBasedCheck


class Check(CodeBasedCheck):
    @staticmethod
    def evaluate(model_output: str, metadata: dict) -> bool:
        return len(model_output) > 0
"""


class _SimpleModel(CustomModel):
    def invoke(self, input_value: Union[dict, list, str]) -> ModelInvocation:
        return ModelInvocation(
            model_prediction=f"prediction::{str(input_value)}",
            model_input=input_value,
        )


@pytest.fixture(scope="module")
def rnd() -> str:
    return random_string(8)


@pytest.fixture(scope="module")
def okareo() -> Okareo:
    return Okareo(api_key=API_KEY)


@pytest.fixture(scope="module")
def finished_run(okareo: Okareo, rnd: str) -> Any:
    """A small finished NL_GENERATION run to calibrate against."""
    scenario = okareo.create_scenario_set(
        ScenarioSetCreate(
            name=f"calibrate-scenario-{rnd}",
            seed_data=[
                SeedData(input_=f"input-{i}", result=f"result-{i}") for i in range(3)
            ],
        )
    )
    mut = okareo.register_model(
        name=f"calibrate-model-{rnd}",
        model=_SimpleModel(name=f"calibrate-model-{rnd}"),
    )
    # The server refuses a run with no Checks. This predefined code Check makes
    # no model call and needs no secret.
    run = mut.run_test(
        name=f"calibrate-run-{rnd}",
        scenario=scenario,
        test_run_type=TestRunType.NL_GENERATION,
        checks=["levenshtein_distance"],
    )
    assert run.id is not None
    return run


def _test_data_point_ids(okareo: Okareo, run_id: Union[str, UUID]) -> set:
    tdps = okareo.find_test_data_points(
        FindTestDataPointPayload(test_run_id=UUID(str(run_id)), full_data_point=True)
    )
    assert isinstance(tdps, list)
    return {str(tdp.id) for tdp in tdps}


def _model_draft() -> ModelBasedCheck:
    return ModelBasedCheck(
        prompt_template="Return True if {model_output} mentions the word prediction.",
        check_type=CheckOutputType.PASS_FAIL,
    )


def test_model_draft_returns_one_self_identifying_entry_per_row(
    okareo: Okareo, finished_run: Any
) -> None:
    expected_ids = _test_data_point_ids(okareo, finished_run.id)

    response = okareo.calibrate_check(
        test_run_id=str(finished_run.id),
        check=_model_draft(),
        name="calibrate-model-draft",
    )

    assert response["check_flow"] == "model"
    assert response["truncated"] is False
    assert {row["test_data_point_id"] for row in response["rows"]} == expected_ids
    for row in response["rows"]:
        # FR-7: the full current variable set, not only what the prompt referenced.
        assert "model_output" in row["arguments"]
        assert "message_history" in row["arguments"]
        assert "generation" not in row["arguments"]
        assert row["result"] is not None
        assert row["result"]["score"] is not None or row["result"]["error"] is not None


@pytest.mark.usefixtures("code_checks_on")
def test_code_draft_reports_only_its_declared_arguments(
    okareo: Okareo, finished_run: Any
) -> None:
    response = okareo.calibrate_check(
        test_run_id=str(finished_run.id),
        check={"code_contents": CODE_CHECK_CONTENTS},
        name="calibrate-code-draft",
    )

    assert response["check_flow"] == "code"
    assert response["rows"]
    for row in response["rows"]:
        assert set(row["arguments"]) == {"model_output", "metadata"}


def test_inspect_only_returns_arguments_and_no_verdicts(
    okareo: Okareo, finished_run: Any
) -> None:
    response = okareo.calibrate_check(
        test_run_id=str(finished_run.id),
        check=_model_draft(),
        inspect_only=True,
    )

    assert response["inspect_only"] is True
    assert response["rows"]
    for row in response["rows"]:
        assert row["result"] is None
        assert row["arguments"]


def test_check_config_comes_back_verbatim(okareo: Okareo, finished_run: Any) -> None:
    config = {
        "prompt_template": "Return True if {model_output} is non-empty.",
        "type": "pass_fail",
        "a_key_the_server_ignores": "still here",
    }

    response = okareo.calibrate_check(
        test_run_id=str(finished_run.id), check=config, inspect_only=True
    )

    assert response["check_config"] == config


def test_invalid_placeholder_is_refused(okareo: Okareo, finished_run: Any) -> None:
    draft = ModelBasedCheck(
        prompt_template="Return True if {tool_call} happened.",
        check_type=CheckOutputType.PASS_FAIL,
    )

    with pytest.raises(ValueError) as excinfo:
        okareo.calibrate_check(test_run_id=str(finished_run.id), check=draft)

    message = str(excinfo.value)
    assert "422" in message
    assert "tool_call" in message


def test_calibration_persists_nothing(okareo: Okareo, finished_run: Any) -> None:
    tdps_before = _test_data_point_ids(okareo, finished_run.id)

    okareo.calibrate_check(
        test_run_id=str(finished_run.id),
        check=_model_draft(),
        name="calibrate-persists-nothing",
    )

    assert _test_data_point_ids(okareo, finished_run.id) == tdps_before
    assert "calibrate-persists-nothing" not in [
        check.name for check in okareo.get_all_checks()
    ]
