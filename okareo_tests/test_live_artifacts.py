"""Offline tests of LiveArtifacts, the record of what a live test made that the `created` fixtures delete:
what it refuses to record, the order its removals go out in, how a Check is removed, and how a removal that
fails or is cut short is reported. The removal client is the one the fixtures use, with its network replaced
by a scripted transport, so no backend is reached.
"""

from datetime import datetime
from typing import Callable, Dict, Iterator, List, Union
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx
import pytest
from okareo_tests.live_artifacts import (
    DATAPOINT_REMOVAL_TIME_OUT,
    LiveArtifacts,
    removal_client,
)

from okareo.common import HTTPX_TIME_OUT
from okareo_api_client.models.scenario_set_response import ScenarioSetResponse
from okareo_api_client.types import UNSET, Unset

MOCK_BASE_URL = "http://mocked.com"
NAME_IN_USE = (
    "Warning: The name for a scenario must be unique. The scenario name Product Returns "
    "is already in use, and has been returned from this call."
)

Answer = Union[httpx.Response, BaseException]


class Interrupted(BaseException):
    """Stands in for pytest-timeout's failure or Ctrl-C: raised mid-removal, and not an Exception."""


class Backend:
    """Answers every removal 204 unless its path is given another answer, and keeps each request."""

    def __init__(self) -> None:
        self.answers: Dict[str, Answer] = {}
        self.requests: List[httpx.Request] = []

    @property
    def paths(self) -> List[str]:
        return [request.url.path for request in self.requests]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.get(request.url.path, httpx.Response(204))
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def backend() -> Backend:
    return Backend()


@pytest.fixture
def artifacts(backend: Backend) -> Iterator[LiveArtifacts]:
    transport = httpx.MockTransport(backend.handle)
    with removal_client(MOCK_BASE_URL, transport=transport) as client:
        yield LiveArtifacts(client, api_key="foo")


def scenario_response(
    scenario_id: Union[UUID, None, Unset],
    name: str,
    warning: Union[None, str, Unset] = None,
) -> ScenarioSetResponse:
    return ScenarioSetResponse(
        project_id=uuid4(),
        time_created=datetime.now(),
        type_="SEED",
        scenario_id=scenario_id,
        name=name,
        warning=warning,
    )


def test_a_scenario_the_server_returned_instead_of_creating_is_refused(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    returned = scenario_response(uuid4(), "Product Returns", warning=NAME_IN_USE)

    with pytest.raises(ValueError, match="Scenario 'Product Returns'"):
        artifacts.scenario(returned)

    assert artifacts.remove_all() == []
    assert backend.requests == []


@pytest.mark.parametrize(
    "warning", [None, UNSET], ids=["warning-none", "warning-unset"]
)
def test_a_created_scenario_is_recorded_and_removed_by_its_id_and_its_name(
    artifacts: LiveArtifacts, backend: Backend, warning: Union[None, Unset]
) -> None:
    scenario_id = uuid4()
    artifacts.scenario(scenario_response(scenario_id, "a-scenario", warning=warning))

    assert artifacts.remove_all() == []

    [request] = backend.requests
    assert request.method == "DELETE"
    assert request.url.path == f"/v0/scenario_sets/{scenario_id}"
    assert request.url.params["name"] == "a-scenario"


def test_removals_go_out_runs_scenarios_targets_drivers_then_checks(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    run_id, scenario_id, target_id, driver_id, check_id = (uuid4() for _ in range(5))
    # Recorded in reverse, so the order of the requests can only come from remove_all.
    artifacts.check(check_id, "a-check")
    artifacts.driver(driver_id)
    artifacts.target(target_id)
    artifacts.scenario(scenario_response(scenario_id, "a-scenario"))
    artifacts.run(run_id)

    failures = artifacts.remove_all()

    assert failures == []
    assert [request.method for request in backend.requests] == ["DELETE"] * 5
    assert backend.paths == [
        "/v0/test_runs",
        f"/v0/scenario_sets/{scenario_id}",
        f"/v0/models_under_test/{target_id}",
        f"/v0/driver/{driver_id}",
        f"/v0/check/{check_id}",
    ]
    assert backend.requests[0].url.params.get_list("test_run_ids") == [str(run_id)]


def test_a_datapoint_is_removed_by_its_id_after_the_runs_and_before_the_scenarios(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    run_id, datapoint_id, scenario_id = uuid4(), uuid4(), uuid4()
    # Recorded in reverse, so the order of the requests can only come from remove_all.
    artifacts.scenario(scenario_response(scenario_id, "a-scenario"))
    artifacts.datapoint(datapoint_id)
    artifacts.run(run_id)

    assert artifacts.remove_all() == []

    assert backend.paths == [
        "/v0/test_runs",
        f"/v0/datapoints/{datapoint_id}",
        f"/v0/scenario_sets/{scenario_id}",
    ]
    removal = backend.requests[1]
    assert removal.method == "DELETE"
    assert removal.headers["api-key"] == "foo"


def test_a_datapoint_removal_is_given_longer_than_the_other_removals(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    artifacts.run(uuid4())
    artifacts.datapoint(uuid4())

    assert artifacts.remove_all() == []

    run_removal, datapoint_removal = backend.requests
    assert run_removal.extensions["timeout"]["read"] == HTTPX_TIME_OUT
    assert datapoint_removal.extensions["timeout"]["read"] == DATAPOINT_REMOVAL_TIME_OUT
    assert DATAPOINT_REMOVAL_TIME_OUT > HTTPX_TIME_OUT


def test_a_datapoint_that_was_not_removed_is_reported(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    datapoint_id = uuid4()
    artifacts.datapoint(datapoint_id)
    backend.answers[f"/v0/datapoints/{datapoint_id}"] = httpx.Response(
        404, json={"detail": "Datapoint not found"}
    )

    failures = artifacts.remove_all()

    assert len(failures) == 1
    assert failures[0].startswith(f"Datapoint {datapoint_id}: answered 404")


def test_a_check_is_removed_by_its_id_and_its_name(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    check_id = uuid4()
    artifacts.check(str(check_id), "a-check")

    assert artifacts.remove_all() == []

    [request] = backend.requests
    assert request.url.path == f"/v0/check/{check_id}"
    assert parse_qs(request.content.decode()) == {"name": ["a-check"]}


def test_a_check_that_was_not_removed_is_reported_and_the_next_still_goes(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    missing_id, present_id = uuid4(), uuid4()
    artifacts.check(missing_id, "missing-check")
    artifacts.check(present_id, "present-check")
    backend.answers[f"/v0/check/{missing_id}"] = httpx.Response(
        404, json={"detail": "Check not found"}
    )

    failures = artifacts.remove_all()

    assert len(failures) == 1
    assert failures[0].startswith(f"Check {missing_id} (missing-check): answered 404")
    assert backend.paths == [f"/v0/check/{missing_id}", f"/v0/check/{present_id}"]


def test_an_undocumented_status_is_reported_and_the_rest_still_go(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    driver_id, check_id = uuid4(), uuid4()
    artifacts.driver(driver_id)
    artifacts.check(check_id, "a-check")
    backend.answers[f"/v0/driver/{driver_id}"] = httpx.Response(
        500, text="Internal Server Error"
    )

    failures = artifacts.remove_all()

    assert failures == [f"Driver {driver_id}: answered 500: b'Internal Server Error'"]
    assert backend.paths == [f"/v0/driver/{driver_id}", f"/v0/check/{check_id}"]


def test_failed_removals_fail_the_test_naming_each_one(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    run_id, target_id, driver_id = uuid4(), uuid4(), uuid4()
    artifacts.run(run_id)
    artifacts.target(target_id)
    artifacts.driver(driver_id)
    backend.answers["/v0/test_runs"] = httpx.Response(500, text="boom")
    backend.answers[f"/v0/driver/{driver_id}"] = httpx.Response(
        404, json={"detail": "Driver not found"}
    )

    with pytest.raises(pytest.fail.Exception) as failure:
        artifacts.remove_all_or_fail()

    lines = str(failure.value).splitlines()
    assert lines[0] == "Cleanup failed:"
    assert lines[1] == f"Run {run_id}: answered 500: b'boom'"
    assert lines[2].startswith(f"Driver {driver_id}: answered 404")
    assert len(lines) == 3
    assert len(backend.requests) == 3


def test_removals_that_all_answer_204_do_not_fail_the_test(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    artifacts.run(uuid4())
    artifacts.check(uuid4(), "a-check")

    artifacts.remove_all_or_fail()

    assert len(backend.requests) == 2


@pytest.mark.parametrize(
    "register",
    [
        lambda artifacts, value: artifacts.run(value),
        lambda artifacts, value: artifacts.target(value),
        lambda artifacts, value: artifacts.driver(value),
        lambda artifacts, value: artifacts.check(value, "a-check"),
        lambda artifacts, value: artifacts.datapoint(value),
        lambda artifacts, value: artifacts.scenario(
            scenario_response(value, "a-scenario")
        ),
    ],
    ids=["run", "target", "driver", "check", "datapoint", "scenario"],
)
@pytest.mark.parametrize("not_an_id", [None, UNSET], ids=["none", "unset"])
def test_registering_something_without_an_id_is_refused(
    artifacts: LiveArtifacts,
    backend: Backend,
    register: Callable[[LiveArtifacts, Union[None, Unset]], None],
    not_an_id: Union[None, Unset],
) -> None:
    with pytest.raises(ValueError, match="not an id"):
        register(artifacts, not_an_id)

    assert artifacts.remove_all() == []
    assert backend.requests == []


def test_the_removal_client_gives_up_on_a_request_after_the_sdk_timeout() -> None:
    with removal_client(MOCK_BASE_URL) as client:
        assert client.get_httpx_client().timeout == httpx.Timeout(HTTPX_TIME_OUT)


def test_a_removal_that_times_out_is_reported_and_the_rest_still_go(
    artifacts: LiveArtifacts, backend: Backend
) -> None:
    scenario_id, target_id = uuid4(), uuid4()
    artifacts.scenario(scenario_response(scenario_id, "a-scenario"))
    artifacts.target(target_id)
    backend.answers[f"/v0/scenario_sets/{scenario_id}"] = httpx.ReadTimeout("timed out")

    failures = artifacts.remove_all()

    assert failures == [f"Scenario {scenario_id} (a-scenario): ReadTimeout: timed out"]
    assert backend.paths == [
        f"/v0/scenario_sets/{scenario_id}",
        f"/v0/models_under_test/{target_id}",
    ]


def test_an_interruption_names_what_it_cut_off_and_is_raised_again(
    artifacts: LiveArtifacts, backend: Backend, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario_id, target_id, driver_id, check_id = (uuid4() for _ in range(4))
    artifacts.scenario(scenario_response(scenario_id, "a-scenario"))
    artifacts.target(target_id)
    artifacts.driver(driver_id)
    artifacts.check(check_id, "a-check")
    backend.answers[f"/v0/scenario_sets/{scenario_id}"] = httpx.Response(
        404, json={"detail": "Scenario not found"}
    )
    backend.answers[f"/v0/models_under_test/{target_id}"] = Interrupted()

    with pytest.raises(Interrupted):
        artifacts.remove_all()

    assert backend.paths == [
        f"/v0/scenario_sets/{scenario_id}",
        f"/v0/models_under_test/{target_id}",
    ]
    report = capsys.readouterr().err.splitlines()
    assert report[:4] == [
        f"Cleanup was interrupted while removing Target {target_id}. Left on the backend:",
        f"  Target {target_id} (interrupted)",
        f"  Driver {driver_id} (not attempted)",
        f"  Check {check_id} (a-check) (not attempted)",
    ]
    assert report[4] == "Failed before the interruption:"
    assert report[5].startswith(f"  Scenario {scenario_id} (a-scenario): answered 404")
