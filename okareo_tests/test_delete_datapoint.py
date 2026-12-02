"""Hermetic unit tests for `Okareo.delete_datapoint`.

Every network call is mocked. `Okareo.__init__` issues `GET /v0/projects`, so the
fixture queues that response first; assertions are made on the request actually
sent and on what the method raises.
"""

from typing import Any, Dict, List
from uuid import UUID

import pytest
from pytest_httpx import HTTPXMock

from okareo import Okareo

GLOBAL_ID = "0156f5d7-4ac4-4568-9d44-24750aa08d1a"
DATAPOINT_ID = "5a7c1e2b-3d4f-4a6b-8c9d-0e1f2a3b4c5d"
BASE = "http://mocked.com"
URL = f"{BASE}/v0/datapoints/{DATAPOINT_ID}"

PROJECTS_JSON: List[Dict[str, Any]] = [
    {
        "id": GLOBAL_ID,
        "name": "Global",
        "onboarding_status": "onboarding_status",
        "tags": [],
    }
]


@pytest.fixture
def okareo(httpx_mock: HTTPXMock) -> Okareo:
    httpx_mock.add_response(json=PROJECTS_JSON, status_code=201)
    return Okareo("api-key", BASE)


def test_a_204_deletes_without_raising(okareo: Okareo, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="DELETE", url=URL, status_code=204)

    okareo.delete_datapoint(DATAPOINT_ID)

    assert [r.method for r in httpx_mock.get_requests()] == ["GET", "DELETE"]


def test_the_request_is_a_delete_to_the_datapoint_with_the_api_key(
    okareo: Okareo, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(method="DELETE", url=URL, status_code=204)

    okareo.delete_datapoint(UUID(DATAPOINT_ID))

    request = httpx_mock.get_requests()[-1]
    assert request.method == "DELETE"
    assert str(request.url) == URL
    assert request.headers["api-key"] == "api-key"


def test_a_datapoint_in_a_test_run_is_refused_with_the_reason(
    okareo: Okareo, httpx_mock: HTTPXMock
) -> None:
    reason = "This datapoint belongs to a test run; delete it from the test run view."
    httpx_mock.add_response(
        method="DELETE", url=URL, json={"detail": reason}, status_code=409
    )

    with pytest.raises(ValueError) as excinfo:
        okareo.delete_datapoint(DATAPOINT_ID)

    assert str(excinfo.value) == f"delete_datapoint failed: 409 {reason}"


def test_an_unknown_datapoint_is_refused_with_the_reason(
    okareo: Okareo, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        method="DELETE",
        url=URL,
        json={"detail": "Datapoint does not exist."},
        status_code=404,
    )

    with pytest.raises(ValueError) as excinfo:
        okareo.delete_datapoint(DATAPOINT_ID)

    assert (
        str(excinfo.value) == "delete_datapoint failed: 404 Datapoint does not exist."
    )
