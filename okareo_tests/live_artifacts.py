"""Records what a live test creates on the Okareo backend and deletes it afterwards.

Removal runs in dependency order: Runs first (deleting a Run also removes its datapoints), then datapoints
that belong to no Run, then Scenarios, Targets, Drivers and Checks. Deleting a Target removes, and deleting a
Check archives, every version of its name, so one record per name is enough. Each removal goes through the
generated API client passed in, or its HTTP client for the datapoint route the generated client lacks, and
must answer 204; the ones that do not come back as messages so the caller can fail with them.
"""

import sys
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Union
from uuid import UUID

import httpx
import pytest

from okareo.common import BASE_URL, HTTPX_TIME_OUT
from okareo_api_client import Client
from okareo_api_client.api.default import (
    check_delete_v0_check_check_id_delete,
    delete_driver_model_v0_driver_driver_id_delete,
    delete_model_under_test_v0_models_under_test_mut_id_delete,
    delete_scenario_set_v0_scenario_sets_scenario_id_delete,
    delete_test_run_v0_test_runs_delete,
)
from okareo_api_client.errors import UnexpectedStatus
from okareo_api_client.models.body_check_delete_v0_check_check_id_delete import (
    BodyCheckDeleteV0CheckCheckIdDelete,
)
from okareo_api_client.models.scenario_set_response import ScenarioSetResponse
from okareo_api_client.types import Response, Unset

Id = Union[str, UUID, None, Unset]
Kind = Literal["Run", "Datapoint", "Scenario", "Target", "Driver", "Check"]

# Deleting a datapoint also deletes its audio, which the server finds by scanning; on production that has run
# past HTTPX_TIME_OUT.
DATAPOINT_REMOVAL_TIME_OUT = 120.0


def removal_client(
    base_url: str = str(BASE_URL), transport: Optional[httpx.BaseTransport] = None
) -> Client:
    """The client the `created` fixtures remove through; `transport` replaces the network in offline tests.

    Each request gives up after the SDK's own HTTPX_TIME_OUT, a small part of the time limit a live test runs
    under, so a removal that hangs is reported as a failure and the removals after it still go. A datapoint's
    removal is given DATAPOINT_REMOVAL_TIME_OUT instead.
    """
    return Client(
        base_url=base_url,
        raise_on_unexpected_status=True,
        timeout=httpx.Timeout(HTTPX_TIME_OUT),
        httpx_args={} if transport is None else {"transport": transport},
    )


@dataclass(frozen=True)
class _Record:
    kind: Kind
    id: UUID
    # Scenarios and Checks are removed by id and name, the other kinds by id alone.
    name: str = ""

    @property
    def label(self) -> str:
        return f"{self.kind} {self.id}" + (f" ({self.name})" if self.name else "")


_Remove = Callable[[Client, str, _Record], Union[Response[Any], httpx.Response]]

# One removal call per kind, listed in the order they go out (see the module docstring).
_REMOVALS: Dict[Kind, _Remove] = {
    "Run": lambda client, api_key, run: delete_test_run_v0_test_runs_delete.sync_detailed(
        test_run_ids=[run.id], client=client, api_key=api_key
    ),
    # Ingested conversations make datapoints that belong to no Run; deleting one deletes its audio too.
    "Datapoint": lambda client, api_key, datapoint: client.get_httpx_client().request(
        "DELETE",
        f"/v0/datapoints/{datapoint.id}",
        headers={"api-key": api_key},
        timeout=DATAPOINT_REMOVAL_TIME_OUT,
    ),
    "Scenario": lambda client, api_key, scenario: delete_scenario_set_v0_scenario_sets_scenario_id_delete.sync_detailed(
        scenario.id, name=scenario.name, client=client, api_key=api_key
    ),
    "Target": lambda client, api_key, target: delete_model_under_test_v0_models_under_test_mut_id_delete.sync_detailed(
        target.id, client=client, api_key=api_key
    ),
    "Driver": lambda client, api_key, driver: delete_driver_model_v0_driver_driver_id_delete.sync_detailed(
        driver.id, client=client, api_key=api_key
    ),
    "Check": lambda client, api_key, check: check_delete_v0_check_check_id_delete.sync_detailed(
        check.id,
        body=BodyCheckDeleteV0CheckCheckIdDelete(name=check.name),
        client=client,
        api_key=api_key,
    ),
}


class LiveArtifacts:
    """What one live test, or one module's fixtures, made on the backend, removed through `client`."""

    def __init__(self, client: Client, api_key: str) -> None:
        self.client = client
        self.api_key = api_key
        self.records: List[_Record] = []

    def run(self, run_id: Id) -> None:
        """Record a Run the test made."""
        self.records.append(_Record("Run", self._uuid("Run", run_id)))

    def datapoint(self, datapoint_id: Id) -> None:
        """Record a datapoint the test made that belongs to no Run, such as an ingested conversation's."""
        self.records.append(_Record("Datapoint", self._uuid("Datapoint", datapoint_id)))

    def scenario(self, response: ScenarioSetResponse) -> None:
        """Record the Scenario a create call made; refuse one the server returned instead.

        The server answers a create with an existing Scenario of the same name, and says so in `warning`.
        Removing that one would delete a Scenario, and every Run on it, that another job is using.
        """
        if response.warning:
            raise ValueError(
                f"Scenario {response.name!r} ({response.scenario_id}) was not created by this test: the "
                f"server returned an existing Scenario of that name ({response.warning}). Give it a unique "
                "name, so the test removes only what it made."
            )
        if not isinstance(response.name, str):
            raise TypeError(
                f"Scenario {response.scenario_id} has no name: {response.name!r}"
            )
        scenario_id = self._uuid("Scenario", response.scenario_id)
        self.records.append(_Record("Scenario", scenario_id, response.name))

    def target(self, mut_id: Id) -> None:
        """Record a Target the test made."""
        self.records.append(_Record("Target", self._uuid("Target", mut_id)))

    def driver(self, driver_id: Id) -> None:
        """Record a Driver the test made."""
        self.records.append(_Record("Driver", self._uuid("Driver", driver_id)))

    def check(self, check_id: Id, name: str) -> None:
        """Record a Check the test made, under the name it was made with."""
        self.records.append(_Record("Check", self._uuid("Check", check_id), name))

    def remove_all_or_fail(self) -> None:
        """Remove everything recorded; fail the running test, naming each removal that did not answer 204."""
        failures = self.remove_all()
        if failures:
            pytest.fail("Cleanup failed:\n" + "\n".join(failures))

    def remove_all(self) -> List[str]:
        """Remove everything recorded; return one message per removal that did not answer 204.

        An interruption that is not an Exception, such as pytest-timeout's failure or Ctrl-C, is raised again
        after the removals it cut off are written to stderr, which pytest shows with the test's report.
        """
        failures: List[str] = []
        removals = [
            record
            for kind in _REMOVALS
            for record in self.records
            if record.kind == kind
        ]
        for position, record in enumerate(removals):
            try:
                failure = self._remove(record)
            except BaseException:
                self._report_interruption(record, removals[position + 1 :], failures)
                raise
            if failure is not None:
                failures.append(failure)
        return failures

    def _remove(self, record: _Record) -> Optional[str]:
        try:
            response = _REMOVALS[record.kind](self.client, self.api_key, record)
        except UnexpectedStatus as error:
            return f"{record.label}: answered {error.status_code}: {error.content!r}"
        except Exception as error:  # one failed removal must not stop the rest
            return f"{record.label}: {type(error).__name__}: {error}"
        if response.status_code != 204:
            return f"{record.label}: answered {int(response.status_code)}: {response.content!r}"
        return None

    def _report_interruption(
        self,
        interrupted: _Record,
        not_attempted: Sequence[_Record],
        failures: List[str],
    ) -> None:
        lines = [
            f"Cleanup was interrupted while removing {interrupted.label}. Left on the backend:",
            f"  {interrupted.label} (interrupted)",
        ]
        lines += [f"  {record.label} (not attempted)" for record in not_attempted]
        if failures:
            lines += ["Failed before the interruption:"] + [
                f"  {failure}" for failure in failures
            ]
        sys.stderr.write("\n".join(lines) + "\n")

    def _uuid(self, kind: Kind, value: Id) -> UUID:
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            return UUID(value)
        raise ValueError(f"{kind}: not an id: {value!r}")
