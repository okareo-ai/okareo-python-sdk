"""Hermetic unit tests for the server's `warning` on `Okareo.create_or_update_check`.

Every network call is mocked. `Okareo.__init__` issues `GET /v0/projects`, so the
fixture queues that response first; the Check save is scripted per test.
"""

from typing import Any, Dict, List

import pytest
from pytest_httpx import HTTPXMock

from okareo import Okareo
from okareo.checks import CheckOutputType, ModelBasedCheck

GLOBAL_ID = "0156f5d7-4ac4-4568-9d44-24750aa08d1a"
CHECK_ID = "7d2f4a1c-9b3e-4c5d-8e6f-1a2b3c4d5e6f"
BASE = "http://mocked.com"
URL = f"{BASE}/v0/check_create_or_update"

PROJECTS_JSON: List[Dict[str, Any]] = [
    {
        "id": GLOBAL_ID,
        "name": "Global",
        "onboarding_status": "onboarding_status",
        "tags": [],
    }
]

SAVED_CHECK_JSON: Dict[str, Any] = {
    "id": CHECK_ID,
    "name": "my_check",
    "description": "a check",
    "output_data_type": "bool",
    "version": 1,
}


@pytest.fixture
def okareo(httpx_mock: HTTPXMock) -> Okareo:
    httpx_mock.add_response(json=PROJECTS_JSON, status_code=201)
    return Okareo("api-key", BASE)


def _save(okareo: Okareo) -> Any:
    return okareo.create_or_update_check(
        name="my_check",
        description="a check",
        check=ModelBasedCheck(
            prompt_template="Is this polite? {model_output}",
            check_type=CheckOutputType.PASS_FAIL,
        ),
    )


def test_a_saved_check_with_a_warning_returns_it_and_prints_it(
    okareo: Okareo, httpx_mock: HTTPXMock, capsys: pytest.CaptureFixture[str]
) -> None:
    text = "server advice about the prompt"
    httpx_mock.add_response(
        method="POST", url=URL, json={**SAVED_CHECK_JSON, "warning": text}
    )

    response = _save(okareo)

    assert response.warning == text
    assert str(response.id) == CHECK_ID
    assert text in capsys.readouterr().out


@pytest.mark.parametrize(
    "extra", [{}, {"warning": None}], ids=["warning absent", "warning null"]
)
def test_a_saved_check_without_a_warning_prints_nothing(
    okareo: Okareo,
    httpx_mock: HTTPXMock,
    capsys: pytest.CaptureFixture[str],
    extra: Dict[str, Any],
) -> None:
    httpx_mock.add_response(method="POST", url=URL, json={**SAVED_CHECK_JSON, **extra})

    response = _save(okareo)

    assert str(response.id) == CHECK_ID
    assert capsys.readouterr().out == ""
