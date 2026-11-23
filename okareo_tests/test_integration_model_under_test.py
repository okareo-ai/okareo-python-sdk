"""Live tests of the SDK's Target code: a custom model and a custom batch model that run in the test process,
through the blocking and the submit paths, and retrieval Targets that pair a Cohere embedding model with a
Pinecone index or a Qdrant collection.

Each test deletes the Scenarios, Targets and Runs it creates through the `created` fixtures. The retrieval
tests need COHERE_API_KEY, PINECONE_API_KEY and QDRANT_API_KEY; the Pinecone one with tags also checks that a
tag set on a row carries to the next Run of the same Target only. Marked `live`: they call a real Okareo
backend and skip when OKAREO_API_KEY is unset.
"""

import os
from typing import Any, Union

import pytest
from okareo_tests.common import API_KEY, random_string
from okareo_tests.live_artifacts import LiveArtifacts

from okareo import Okareo
from okareo.model_under_test import (
    CohereModel,
    CustomBatchModel,
    CustomModel,
    ModelInvocation,
    PineconeDb,
    QdrantDB,
)
from okareo_api_client.api.default import (
    find_test_data_points_v0_find_test_data_points_post,
    update_test_data_point_v0_update_test_data_point_post,
)
from okareo_api_client.models import ScenarioSetResponse
from okareo_api_client.models.test_run_item import TestRunItem
from okareo_api_client.models.test_run_item_model_metrics_type_0 import (
    TestRunItemModelMetricsType0,
)
from okareo_api_client.models.test_run_type import TestRunType

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def rnd() -> str:
    return random_string(5)


@pytest.fixture(scope="module")
def okareo() -> Okareo:
    return Okareo(api_key=API_KEY)


@pytest.fixture
def article_clf_scenario_set(
    rnd: str, okareo: Okareo, created: LiveArtifacts
) -> ScenarioSetResponse:
    file_path = os.path.join(
        os.path.dirname(__file__), "webbizz_3_test_article_classification.jsonl"
    )
    name = f"webbizz-clf-scenario-set-{rnd}-{random_string(5)}"
    articles: ScenarioSetResponse = okareo.upload_scenario_set(
        file_path=file_path, scenario_name=name
    )
    created.scenario(articles)

    return articles


def test_run_batch_model_classification(
    rnd: str,
    okareo: Okareo,
    article_clf_scenario_set: ScenarioSetResponse,
    created: LiveArtifacts,
) -> None:
    def classification_rules(model_input: str) -> str:
        if "customer support" in model_input:
            return "Support"
        elif "Safety and security" in model_input:
            return "Safety"
        elif "customer's feedback" in model_input:
            return "Feedback"
        else:
            return "Miscellaneous"

    class ClassificationModel(CustomModel):
        def invoke(self, input_value: Any) -> ModelInvocation:
            return ModelInvocation(
                model_prediction=classification_rules(input_value),
                model_input=input_value,
                model_output_metadata={"model_data": input_value},
            )

    mut = okareo.register_model(
        name=f"ci-custom-clf-{rnd}",
        model=ClassificationModel(
            name="test_run_batch_model_classification - ClassificationModel"
        ),
        update=True,
    )
    created.target(mut.mut_id)
    run_resp = mut.run_test(
        name=f"ci-custom-clf-{rnd}",
        scenario=article_clf_scenario_set,
        test_run_type=TestRunType.MULTI_CLASS_CLASSIFICATION,
    )
    created.run(run_resp.id)
    assert isinstance(run_resp, TestRunItem)
    assert isinstance(run_resp.model_metrics, TestRunItemModelMetricsType0)
    assert run_resp.status == "FINISHED"
    clf_avg_results = run_resp.model_metrics.additional_properties["weighted_average"]

    class BatchClassificationModel(CustomBatchModel):
        def invoke_batch(
            self, input_batch: list[dict[str, Any]]
        ) -> list[dict[str, Union[str, ModelInvocation]]]:
            invocations = []
            for i in range(min(len(input_batch), self.batch_size)):
                input_value = input_batch[i]["input_value"]
                batch_id = input_batch[i]["id"]
                invocation = ModelInvocation(
                    model_prediction=classification_rules(input_value),
                    model_input=input_value,
                    model_output_metadata={"model_data": input_value},
                )
                invocations.append({"id": batch_id, "model_invocation": invocation})
            return invocations

    batch_mut = okareo.register_model(
        name=f"ci-custom-clf-batch-{rnd}",
        model=BatchClassificationModel(
            name="test_run_batch_model_classification - BatchClassificationModel",
            batch_size=2,
        ),
        update=True,
    )
    created.target(batch_mut.mut_id)
    batch_run_resp = batch_mut.run_test(
        name=f"ci-custom-clf-batch-{rnd}",
        scenario=article_clf_scenario_set,
        test_run_type=TestRunType.MULTI_CLASS_CLASSIFICATION,
    )
    created.run(batch_run_resp.id)
    assert isinstance(batch_run_resp, TestRunItem)
    assert isinstance(batch_run_resp.model_metrics, TestRunItemModelMetricsType0)
    assert batch_run_resp.status == "FINISHED"
    clf_batch_avg_results = batch_run_resp.model_metrics.additional_properties[
        "weighted_average"
    ]

    for key in clf_avg_results.keys():
        assert clf_avg_results[key] == clf_batch_avg_results[key]


def generation_rules(model_input: str) -> str:
    # simple generation rules to ensure consistent model outputs
    out = [s.split(" ")[0] for s in model_input.split(". ")]
    return " ".join(out)


class TestGenerationModel(CustomModel):
    def invoke(self, input_value: Any) -> ModelInvocation:
        return ModelInvocation(
            model_prediction=generation_rules(input_value),
            model_input=input_value,
            model_output_metadata={"model_data": input_value},
            tool_calls=[{"function": "function"}],
        )


def test_submit_model_generation(
    rnd: str,
    okareo: Okareo,
    article_clf_scenario_set: ScenarioSetResponse,
    created: LiveArtifacts,
) -> None:
    mut = okareo.register_model(
        name=f"ci-custom-nlg-batch-submit-{rnd}",
        model=TestGenerationModel(
            name="test_submit_model_generation - GenerationModel"
        ),
        update=True,
    )
    created.target(mut.mut_id)
    submit_response = mut.submit_test(
        name=f"ci-custom-nlg-submit-{rnd}",
        scenario=article_clf_scenario_set,
        test_run_type=TestRunType.NL_GENERATION,
        checks=["latency"],
    )
    created.run(submit_response.id)

    num_tries = 5
    backoff = 3
    for i in range(1, num_tries + 1):
        test_run = mut.get_test_run(submit_response.id)
        if test_run.status == "FINISHED":
            break
        else:
            import time

            time.sleep(i * backoff)
    assert test_run.status == "FINISHED"


@pytest.fixture(scope="module")
def question_scenario_set(
    rnd: str, okareo: Okareo, created_in_module: LiveArtifacts
) -> ScenarioSetResponse:
    file_path = os.path.join(
        os.path.dirname(__file__), "webbizz_retrieval_questions.jsonl"
    )
    name = f"ci-pinecone-cohere-{rnd}"
    articles: ScenarioSetResponse = okareo.upload_scenario_set(
        file_path=file_path, scenario_name=name
    )
    created_in_module.scenario(articles)

    return articles


def test_run_test_cohere_pinecone_ir(
    rnd: str,
    okareo: Okareo,
    question_scenario_set: ScenarioSetResponse,
    created: LiveArtifacts,
) -> None:
    mut = okareo.register_model(
        name=f"ci-pinecone-cohere-english-light-v3.0-{rnd}",
        model=[
            CohereModel(
                model_id="embed-english-light-v3.0",
                model_type="embed",
                input_type="search_query",
            ),
            PineconeDb(
                index_name="okareo-ci",
                region="aped-4627-b74a",
                project_id="ggr8s2p",
                top_k=3,
            ),
        ],
    )
    created.target(mut.mut_id)

    run_resp = mut.run_test(
        name=f"ci-pinecone-cohere-embed-{rnd}",
        scenario=question_scenario_set,
        calculate_metrics=True,
        test_run_type=TestRunType.INFORMATION_RETRIEVAL,
        api_keys={
            "cohere": os.environ["COHERE_API_KEY"],
            "pinecone": os.environ["PINECONE_API_KEY"],
        },
        metrics_kwargs={
            "mrr_at_k": [2, 4, 8],
            "map_at_k": [1, 2],
        },
    )
    created.run(run_resp.id)
    assert run_resp.name == f"ci-pinecone-cohere-embed-{rnd}"
    assert run_resp.status == "FINISHED"


def _pinecone_target(
    okareo: Okareo, name: str, top_k: int, created: LiveArtifacts
) -> Any:
    mut = okareo.register_model(
        name=name,
        model=[
            CohereModel(
                model_id="embed-english-light-v3.0",
                model_type="embed",
                input_type="search_query",
            ),
            PineconeDb(
                index_name="okareo-ci",
                region="aped-4627-b74a",
                project_id="ggr8s2p",
                top_k=top_k,
            ),
        ],
        update=True,
    )
    created.target(mut.mut_id)
    return mut


def _pinecone_run(
    mut: Any, name: str, scenario: ScenarioSetResponse, created: LiveArtifacts
) -> Any:
    run_resp = mut.run_test(
        name=name,
        scenario=scenario,
        calculate_metrics=True,
        test_run_type=TestRunType.INFORMATION_RETRIEVAL,
        api_keys={
            "cohere": os.environ["COHERE_API_KEY"],
            "pinecone": os.environ["PINECONE_API_KEY"],
        },
        metrics_kwargs={
            "mrr_at_k": [2, 4, 8],
            "map_at_k": [1, 2],
        },
    )
    created.run(run_resp.id)
    return run_resp


def test_run_test_cohere_pinecone_ir_tags(
    rnd: str,
    okareo: Okareo,
    question_scenario_set: ScenarioSetResponse,
    created: LiveArtifacts,
) -> None:
    mut = _pinecone_target(
        okareo,
        f"ci-pinecone-cohere-english-light-tags-test-v3.0-{rnd}-{1}",
        3,
        created,
    )
    run_resp = _pinecone_run(
        mut, f"ci-pinecone-cohere-embed-{rnd}", question_scenario_set, created
    )
    test_data_points = find_test_data_points_v0_find_test_data_points_post.sync(
        client=okareo.client,
        body=find_test_data_points_v0_find_test_data_points_post.FindTestDataPointPayload(
            test_run_id=run_resp.id
        ),
        api_key=API_KEY,
    )
    assert isinstance(test_data_points, list)
    # Update tags for each test data point individually
    for dp in test_data_points:
        update_test_data_point_v0_update_test_data_point_post.sync(
            client=okareo.client,
            body=update_test_data_point_v0_update_test_data_point_post.UpdateTestDataPointPayload(
                tags=[["ci-testing"]],
                ids=[dp.id],
            ),
            api_key=API_KEY,
        )
    run_resp = _pinecone_run(
        mut, f"ci-pinecone-cohere-embed-{rnd}", question_scenario_set, created
    )
    new_test_data_points = find_test_data_points_v0_find_test_data_points_post.sync(
        client=okareo.client,
        body=find_test_data_points_v0_find_test_data_points_post.FindTestDataPointPayload(
            test_run_id=run_resp.id
        ),
        api_key=API_KEY,
    )
    assert isinstance(new_test_data_points, list)
    assert test_data_points[0].id != new_test_data_points[0].id
    assert new_test_data_points[0].tags == ["ci-testing"]
    assert run_resp.name == f"ci-pinecone-cohere-embed-{rnd}"
    other = _pinecone_target(
        okareo,
        f"ci-pinecone-cohere-english-light-tags-test-v3.0-{rnd}-{5}",
        1,
        created,
    )
    run_resp = _pinecone_run(
        other, f"ci-pinecone-cohere-embed-{rnd}", question_scenario_set, created
    )
    new_test_data_points_no_tag = find_test_data_points_v0_find_test_data_points_post.sync(
        client=okareo.client,
        body=find_test_data_points_v0_find_test_data_points_post.FindTestDataPointPayload(
            test_run_id=run_resp.id
        ),
        api_key=API_KEY,
    )
    assert isinstance(new_test_data_points_no_tag, list)
    assert new_test_data_points_no_tag[0].tags != ["ci-testing"]
    assert run_resp.status == "FINISHED"


def test_run_test_cohere_qdrant_ir(
    rnd: str,
    okareo: Okareo,
    question_scenario_set: ScenarioSetResponse,
    created: LiveArtifacts,
) -> None:
    mut = okareo.register_model(
        name=f"ci-qdrant-cohere-english-light-v3.0-{rnd}",
        model=[
            CohereModel(
                model_id="embed-english-light-v3.0",
                model_type="embed",
                input_type="search_query",
            ),
            QdrantDB(
                collection_name="ci_test_collection",
                url="https://d59789f4-3a07-4cbe-8ae1-6f74c0c233a6.us-east4-0.gcp.cloud.qdrant.io:6333",
                top_k=10,
            ),
        ],
    )
    created.target(mut.mut_id)

    run_resp = mut.run_test(
        name=f"ci-qdrant-cohere-embed-{rnd}",
        scenario=question_scenario_set,
        calculate_metrics=True,
        test_run_type=TestRunType.INFORMATION_RETRIEVAL,
        api_keys={
            "cohere": os.environ["COHERE_API_KEY"],
            "qdrant": os.environ["QDRANT_API_KEY"],
        },
        metrics_kwargs={
            "mrr_at_k": [2, 4, 8, 16],
            "map_at_k": [1, 3, 5, 10, 20],
        },
    )
    created.run(run_resp.id)
    assert run_resp.name == f"ci-qdrant-cohere-embed-{rnd}"
    assert run_resp.status == "FINISHED"
