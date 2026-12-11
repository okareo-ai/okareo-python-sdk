"""The listener's NATS connection reads replies on the run's own inbox when its
credentials allow it, and on NATS's default inbox otherwise."""

import asyncio
import base64
import json
from typing import Any

import pytest

from okareo import model_under_test as mut_module
from okareo.model_under_test import _run_inbox

INVOKE_ID = "6f1c2b9e-1d2a-4c3b-9e8f-0a1b2c3d4e5f_abc"


def user_jwt(sub_allow: list) -> str:
    def part(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    claims = {"nats": {"pub": {"allow": sub_allow}, "sub": {"allow": sub_allow}}}
    return f"{part({'alg': 'ed25519-nkey'})}.{part(claims)}.sig"


def test_credentials_granting_the_runs_own_inbox_use_it() -> None:
    jwt = user_jwt([f"invoke.{INVOKE_ID}", f"_INBOX_{INVOKE_ID}.>"])

    assert _run_inbox(jwt, INVOKE_ID) == {"inbox_prefix": f"_INBOX_{INVOKE_ID}"}


@pytest.mark.parametrize(
    "jwt",
    [
        user_jwt([f"invoke.{INVOKE_ID}", "_INBOX.>", "_INBOX.*.*"]),
        "not-a-jwt",
        "",
    ],
)
def test_other_credentials_keep_the_default_inbox(jwt: str) -> None:
    assert _run_inbox(jwt, INVOKE_ID) == {}


def test_no_invoke_id_keeps_the_default_inbox() -> None:
    assert _run_inbox(user_jwt([f"_INBOX_{INVOKE_ID}.>"]), None) == {}


def test_the_cloud_connection_passes_the_runs_inbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_connect(**kwargs: Any) -> object:
        captured.update(kwargs)
        return object()

    class FakeKey:
        def sign(self, nonce: bytes) -> bytes:
            return b"sig"

    monkeypatch.setattr(mut_module.nats, "connect", fake_connect)
    monkeypatch.setattr(mut_module, "from_seed", lambda _seed: FakeKey())
    mut = mut_module.ModelUnderTest.__new__(mut_module.ModelUnderTest)
    mut._custom_model_listener_stats = {}
    jwt = user_jwt([f"invoke.{INVOKE_ID}", f"_INBOX_{INVOKE_ID}.>"])

    asyncio.run(mut.connect_nats(jwt, "seed", "", INVOKE_ID))

    assert captured["inbox_prefix"] == f"_INBOX_{INVOKE_ID}"
