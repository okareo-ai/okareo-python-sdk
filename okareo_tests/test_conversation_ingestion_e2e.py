"""Live test of conversation ingestion with audio only: the backend transcribes and diarizes it.

The server suite has this test (``ingestion/test_conversation_ingest.py``) but has not yet run it, so it stays
here until it has. Marked `live`: it calls a real Okareo backend and skips when OKAREO_API_KEY is unset. The
datapoints it makes belong to no Run; each is deleted afterwards, and its stored audio with it.
"""

import base64
import os
import time
from collections.abc import Mapping
from typing import Any, cast

import pytest
from okareo_tests.common import API_KEY, default_project_id, random_string
from okareo_tests.live_artifacts import LiveArtifacts

from okareo import Okareo
from okareo_api_client.models.datapoint_list_item import DatapointListItem
from okareo_api_client.models.datapoint_search import DatapointSearch
from okareo_api_client.models.error_response import ErrorResponse
from okareo_api_client.types import Unset

pytestmark = pytest.mark.live

TEST_AUDIO_FILE = os.path.join(os.path.dirname(__file__), "audio", "call_times.mp3")


@pytest.fixture(scope="module")
def okareo_client() -> Okareo:
    """Initialize Okareo client with API key."""
    return Okareo(api_key=API_KEY)


@pytest.fixture(scope="module")
def test_project(okareo_client: Okareo) -> str:
    """Get a test project for conversation ingestion tests."""
    # For monitoring path, we just need a project - no MUT required. Select the
    # default Project BY NAME: the read-back side of these tests queries without a
    # project and resolves to the default, so ingesting into an arbitrary [0] puts
    # the two sides of the assertion in different Projects.
    return default_project_id(okareo_client)


@pytest.fixture(scope="module")
def test_audio_bytes() -> bytes:
    """Load test audio file."""
    if not os.path.exists(TEST_AUDIO_FILE):
        pytest.skip(f"Test audio file not found: {TEST_AUDIO_FILE}")

    with open(TEST_AUDIO_FILE, "rb") as f:
        return f.read()


def _require_datapoints(
    response: list[DatapointListItem] | ErrorResponse,
) -> list[DatapointListItem]:
    """Narrow SDK search responses for test assertions."""
    assert not isinstance(response, ErrorResponse), response.detail
    return response


def _metadata_mapping(dp: DatapointListItem) -> Mapping[str, Any]:
    """Normalize SDK metadata union types to a mapping."""
    metadata = dp.model_metadata
    if isinstance(metadata, Unset) or metadata is None:
        return {}
    if hasattr(metadata, "additional_properties"):
        return cast(Mapping[str, Any], metadata.additional_properties)
    assert isinstance(
        metadata, Mapping
    ), f"Unexpected metadata type: {type(metadata)!r}"
    return cast(Mapping[str, Any], metadata)


def _has_content(value: object) -> bool:
    """Check whether a datapoint field has usable transcript content."""
    if isinstance(value, Unset) or value is None:
        return False
    if isinstance(value, (str, bytes, list, tuple, dict)):
        return len(value) > 0
    return bool(value)


class TestConversationIngestionE2E:
    """End-to-end tests for conversation ingestion and monitoring."""

    def test_ingest_audio_only_with_diarization(
        self,
        okareo_client: Okareo,
        test_project: str,
        test_audio_bytes: bytes,
        created: LiveArtifacts,
    ) -> None:
        """Test ingesting audio-only conversation (triggers diarization)."""

        # Encode audio as base64
        audio_b64 = base64.b64encode(test_audio_bytes).decode("utf-8")

        # Ingest without transcript - will trigger diarization
        call_id = f"e2e_audio_only_{random_string(8)}"
        response = okareo_client.ingest_conversations(
            project_id=test_project,
            conversations=[
                {
                    "source_platform": "custom",
                    "call_id": call_id,
                    "audio": {
                        "type": "inline_b64",
                        "inline_b64": audio_b64,
                    },
                    "diarization": True,
                    "first_turn": "assistant",  # Specify who spoke first
                    "tags": ["e2e-test", "audio-only"],
                    "metadata": {
                        "test_type": "diarization",
                    },
                }
            ],
        )

        assert response["status"] == "accepted"

        # Wait longer for diarization + ASR processing
        time.sleep(20)

        # Query datapoints by context_token
        search = DatapointSearch(context_token=call_id)
        datapoints = _require_datapoints(okareo_client.find_datapoints(search))
        # Recorded before any assertion, so a failing test still deletes them.
        for dp in datapoints:
            if dp.context_token == call_id:
                created.datapoint(dp.id)

        # Verify datapoints were created
        # Note: We can't expect exact turn count since diarization may differ
        # But we should get at least some turns
        assert len(datapoints) > 0, "No datapoints created from audio-only ingestion"

        # Verify all datapoints have transcribed content
        for dp in datapoints:
            # At least one of input_ or result should have content
            assert _has_content(dp.input_) or _has_content(
                dp.result
            ), "Datapoint has no transcribed content"

            # Verify audio was stored
            assert "voice_file_id" in _metadata_mapping(dp)
