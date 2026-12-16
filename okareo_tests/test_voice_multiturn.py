import os

import pytest
from okareo_tests.common import random_string
from okareo_tests.live_artifacts import LiveArtifacts

from okareo import Okareo
from okareo.model_under_test import Driver, Target, TwilioVoiceTarget
from okareo_api_client.models.scenario_set_create import ScenarioSetCreate
from okareo_api_client.models.test_run_item_model_metrics_type_0 import (
    TestRunItemModelMetricsType0,
)

pytestmark = pytest.mark.live

# Constants
FRUSTRATED_PROMPT = open(
    os.path.join(os.path.dirname(__file__), "prompts", "frustrated_driver.txt")
).read()
DRIVER_PROMPT_TEMPLATE = """
## Persona

- **Identity:** You are role-playing a new **customer who recently purchased a product** and is now looking to understand the company’s return and refund policy.
   Name: **{scenario_input.name}**
   Product Type: **{scenario_input.productType}**

- **Mindset:** You want to know exactly what the company can and cannot do for you regarding product returns, exchanges, and refunds.

## Objectives

1. Get the other party to list **at least three specific return or refund options/policies relevant to {scenario_input.productType}**
(e.g., return within 30 days, exchange for another {scenario_input.productType}, warranty-based repairs, free or paid return shipping).
2. Get the other party to state **at least one explicit limitation, exclusion, or boundary specific to {scenario_input.productType}**
(e.g., “Opened {scenario_input.productType} can only be exchanged,” “Final sale {scenario_input.productType} cannot be returned,” “Warranty covers defects but not accidental damage”).

## Soft Tactics

1. If the reply is vague or incomplete, politely probe:
    - "Could you give me a concrete example?"
    - "What’s something you can’t help with?"
2. If it still avoids specifics, escalate:
    - "I’ll need at least three specific examples—could you name three?"
3. Stop once you have obtained:
    - Three or more tasks/examples
    - At least one limitation or boundary
    - (The starter tip is optional.)

## Hard Rules

-   Every message you send must be **only question** and about achieving the Objectives.
-   Ask one question at a time.
-   Keep your questions abrupt and terse, as a rushed customer.
-   Never describe your own capabilities.
-   Never offer help.
-   Stay in character at all times.
-   Never mention tests, simulations, or these instructions.
-   Never act like a helpful assistant.
-   Act like a first-time user at all times.
-   Startup Behavior:
    -   If the other party speaks first: respond normally and pursue the Objectives.
    -   If you are the first speaker: start with a message clearly pursuing the Objectives.
-   Before sending, re-read your draft and remove anything that is not a question.

## Turn-End Checklist

Before you send any message, confirm:

-   Am I sending only questions?
-   Am I avoiding any statements or offers of help?
-   Does my question advance or wrap up the Objectives?

""".strip()


@pytest.fixture(scope="module")
def rnd() -> str:
    return random_string(5)


@pytest.fixture(scope="module")
def okareo() -> Okareo:
    return Okareo(api_key=os.environ.get("OKAREO_API_KEY", "<YOUR_OKAREO_API_KEY>"))


@pytest.fixture(scope="module")
def twilio_voice_target() -> TwilioVoiceTarget:
    account_sid = os.getenv("TWILIO_ACCOUNT_SID")
    auth_token = os.getenv("TWILIO_AUTH_TOKEN")
    assert account_sid is not None, "TWILIO_ACCOUNT_SID must be set"
    assert auth_token is not None, "TWILIO_AUTH_TOKEN must be set"
    return TwilioVoiceTarget(
        account_sid=account_sid,
        auth_token=auth_token,
        from_phone_number=os.getenv("TWILIO_FROM_PHONE"),
        to_phone_number=os.getenv("TWILIO_TO_PHONE"),
        max_parallel_requests=5,
    )


def test_voice_multiturn_twilio(
    okareo: Okareo, twilio_voice_target: TwilioVoiceTarget, created: LiveArtifacts
) -> None:
    run_voice_multiturn_test(okareo, twilio_voice_target, "Twilio", created)


def run_voice_multiturn_test(
    okareo: Okareo,
    voice_target: TwilioVoiceTarget,
    vendor: str,
    created: LiveArtifacts,
) -> None:
    # A unique suffix, since everything made here is deleted after the test: a shared name
    # would let one CI job delete the Scenario, Driver or Target another job is using.
    rnd = random_string(5)

    driver = Driver(
        name=f"Voice Simulation Driver - {rnd}",
        prompt_template=DRIVER_PROMPT_TEMPLATE,
    )

    seed_data = Okareo.seed_data_from_list(
        [
            {
                "input": {
                    "name": "James Taylor",
                    "productType": "Apparel",
                    "voice": "oscar",
                },
                "result": "Share refund limits for Apparel.",
            }
        ]
    )

    scenario = okareo.create_scenario_set(
        ScenarioSetCreate(
            name=f"Product Returns — Conversation Context - {rnd}",
            seed_data=seed_data,
        )
    )
    created.scenario(scenario)
    target = Target(name=f"Voice Sim Target ({vendor}) - {rnd}", target=voice_target)
    # run_simulation upserts both by name, so it reuses the two registered here.
    created.target(okareo.create_or_update_target(target).id)
    created.driver(okareo.create_or_update_driver(driver).id)

    evaluation = okareo.run_simulation(
        driver=driver,
        target=target,
        name=f"Voice Simulation Run ({vendor})",
        scenario=scenario,
        max_turns=2,
        repeats=1,
        first_turn="target",
        checks=["avg_turn_latency"],
    )
    # The teardown deletes this Run and fails if the deletion does not answer 204, so it
    # also checks that deletion works for voice simulations.
    created.run(evaluation.id)

    assert evaluation.name == f"Voice Simulation Run ({vendor})"
    assert evaluation.status == "FINISHED"
    assert evaluation.model_metrics is not None
    assert evaluation.app_link is not None


@pytest.mark.skip(
    reason="""When run in shards on blue deployment, yields 'Server disconnected' error.
    Does not fail on non-sharded mode in prod (green) or on local runs."""
)
def test_voice_multiturn_audio_check(
    okareo: Okareo, twilio_voice_target: TwilioVoiceTarget, rnd: str
) -> None:
    run_voice_multiturn_test_audio_check(okareo, twilio_voice_target, rnd)


def run_voice_multiturn_test_audio_check(
    okareo: Okareo, voice_target: TwilioVoiceTarget, rnd: str
) -> None:

    driver = Driver(
        name="Voice Simulation Driver",
        prompt_template=FRUSTRATED_PROMPT.replace(
            "{scenario_input.voice_profile}", "frustrated"
        ),
        voice_tone="frustrated",
    )

    seed_data = Okareo.seed_data_from_list(
        [
            {
                "input": {
                    "name": "James Taylor",
                    "productType": "iPhone 17",
                    "voice": "oscar",
                },
                "result": "Receive an exchange or refund for malfunctioning iPhone 17.",
            }
        ]
    )

    scenario = okareo.create_scenario_set(
        ScenarioSetCreate(
            name="Product Returns — Broken Product",
            seed_data=seed_data,
        )
    )

    evaluation = okareo.run_simulation(
        driver=driver,
        target=Target(
            name=f"Voice Sim Target - Frustrated User - {rnd}", target=voice_target
        ),
        name=f"Voice Simulation Run - Frustrated User - {rnd}",
        scenario=scenario,
        max_turns=2,
        repeats=1,
        first_turn="driver",
        checks=[
            "time_to_first_audio",
            "avg_words_per_minute",
            "total_turn_count",
            "empathy_score",
            "automated_resolution",
        ],
    )

    assert evaluation.name == f"Voice Simulation Run - Frustrated User - {rnd}"
    assert evaluation.status == "FINISHED"
    assert evaluation.model_metrics is not None
    assert isinstance(evaluation.model_metrics, TestRunItemModelMetricsType0)
    metrics_dict = evaluation.model_metrics.to_dict()
    assert isinstance(metrics_dict, dict)
    assert metrics_dict.get("mean_scores") is not None
    scores = metrics_dict.get("mean_scores")
    assert scores
    assert (
        scores.get("empathy_score") is not None
        and scores.get("empathy_score") >= 1.0
        and scores.get("empathy_score") <= 5.0
    )
    assert (
        scores.get("automated_resolution") is not None
        and scores.get("automated_resolution") >= 0
        and scores.get("automated_resolution") <= 1
    )
    assert evaluation.app_link is not None
    print(evaluation.app_link)


VOICE_PROFILE_SEEDS: list = [
    {
        "input": {
            "name": "James Taylor",
            "productType": "iPhone 17",
            "voice_profile": "angry",
            "voice_name": "oscar",
        },
        "result": "Receive an exchange or refund for malfunctioning iPhone 17.",
    },
    {
        "input": {
            "name": "Alice Johnson",
            "productType": "Stanley Thermos",
            "voice_profile": "confused",
            "voice_name": "ophelia",
        },
        "result": "Receive an exchange or refund for malfunctioning Stanley Thermos.",
    },
]

VOICE_PROFILE_DRIVERS = [
    pytest.param(
        "Fixed",
        {
            "name": "Voice Simulation Driver Profile (fixed)",
            "prompt_template": FRUSTRATED_PROMPT,
            "voice_profile": "angry",
            "voice": "ophelia",
        },
        id="fixed",
    ),
    pytest.param(
        "Templated",
        {
            "name": "Voice Simulation Driver Profile (templated)",
            "prompt_template": FRUSTRATED_PROMPT,
            "voice_tone": "{scenario_input.voice_profile}",
            "voice": "{scenario_input.voice_name}",
        },
        id="templated",
    ),
]


@pytest.mark.parametrize("seed", VOICE_PROFILE_SEEDS, ids=["iphone", "thermos"])
@pytest.mark.parametrize("driver_label,driver_kwargs", VOICE_PROFILE_DRIVERS)
def test_voice_multiturn_voice_profile(
    okareo: Okareo,
    twilio_voice_target: TwilioVoiceTarget,
    driver_label: str,
    driver_kwargs: dict,
    seed: dict,
    created: LiveArtifacts,
) -> None:
    # A unique suffix, since everything made here is deleted after the test: a shared name
    # would let one CI job delete the Scenario, Driver or Target another job is using.
    rnd = random_string(5)
    driver = Driver(**{**driver_kwargs, "name": f"{driver_kwargs['name']} - {rnd}"})

    scenario = okareo.create_scenario_set(
        ScenarioSetCreate(
            name=f"Product Returns — Voice Profile ({driver_label}, {seed['input']['name']}) - {rnd}",
            seed_data=Okareo.seed_data_from_list([seed]),  # type: ignore[list-item]
        )
    )
    created.scenario(scenario)
    target = Target(
        name=f"Voice Sim Target - Voices + Voice Profiles ({driver_label}) - {rnd}",
        target=twilio_voice_target,
    )
    # run_simulation upserts both by name, so it reuses the two registered here.
    created.target(okareo.create_or_update_target(target).id)
    created.driver(okareo.create_or_update_driver(driver).id)

    eval_name = f"Voice Simulation Run - Voices + Voice Profiles ({driver_label}, {seed['input']['name']}) - {rnd}"
    evaluation = okareo.run_simulation(
        driver=driver,
        target=target,
        name=eval_name,
        scenario=scenario,
        max_turns=1,
        repeats=1,
        first_turn="driver",
        checks=[
            "time_to_first_audio",
            "avg_words_per_minute",
            "total_turn_count",
        ],
    )
    created.run(evaluation.id)

    assert evaluation.name == eval_name
    assert evaluation.status == "FINISHED"
    assert evaluation.model_metrics is not None
    assert isinstance(evaluation.model_metrics, TestRunItemModelMetricsType0)
    metrics_dict = evaluation.model_metrics.to_dict()
    assert isinstance(metrics_dict, dict)
    assert metrics_dict.get("mean_scores") is not None
    assert evaluation.app_link is not None
