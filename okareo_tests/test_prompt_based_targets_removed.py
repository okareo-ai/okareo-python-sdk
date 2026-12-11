"""Okareo refuses prompt-based Targets, so the SDK offers no class that builds one."""

import pytest

from okareo import model_under_test


@pytest.mark.parametrize(
    "name",
    [
        "OpenAIModel",
        "GenerationModel",
        "CohereModel",
        "OpenAIAssistantModel",
        "OpenAIVoiceTarget",
        "DeepgramVoiceTarget",
    ],
)
def test_the_sdk_has_no_prompt_based_target_class(name: str) -> None:
    assert not hasattr(model_under_test, name)
