import base64
import copy
import datetime
import json
import os
import warnings
from http import HTTPStatus
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Protocol,
    TypedDict,
    TypeVar,
    Union,
    cast,
)
from uuid import UUID

import httpx
import pydantic
from pydantic import BaseModel as PydanticBaseModel
from tqdm import tqdm  # type: ignore

from okareo.augmentations import Augmentation
from okareo.checks import BaseCheck, CodeBasedCheck
from okareo.error import TestRunError
from okareo.model_under_test import (
    _DRIVER_TEMPERATURE_OLDER_SERVERS_REQUIRE,
    RECEIVING_CALL_DIRECTION,
    Driver,
    Simulation,
    StopConfig,
    Target,
    _warn_ignored_driver_settings,
    describe_listener_for_run,
    fetch_test_run,
    stop_listener_for_run,
    wait_for_test_run,
)
from okareo_api_client import Client
from okareo_api_client.api.default import (
    add_model_to_group_v0_groups_group_id_models_post,
    check_create_or_update_v0_check_create_or_update_post,
    check_delete_v0_check_check_id_delete,
    check_generate_v0_check_generate_post,
    create_group_v0_groups_post,
    create_project_v0_projects_post,
    create_scenario_set_v0_scenario_sets_post,
    create_trace_eval_v0_groups_group_id_trace_eval_post,
    delete_datapoint_v0_datapoints_datapoint_id_delete,
    find_test_data_points_v0_find_test_data_points_post,
    generate_driver_prompt_v0_generate_driver_prompt_post,
    generate_scenario_set_v0_scenario_sets_generate_post,
    get_all_checks_v0_checks_get,
    get_all_projects_v0_projects_get,
    get_check_v0_check_check_id_get,
    get_datapoints_filter_v0_find_datapoints_filter_post,
    get_datapoints_v0_find_datapoints_post,
    get_driver_v0_driver_identifier_get,
    get_model_under_test_by_name_and_version_v0_models_under_test_name_version_get,
    get_project_v0_projects_project_id_get,
    get_scenario_set_data_points_v0_scenario_data_points_scenario_id_get,
    get_target_model_by_name_v0_target_target_model_name_get,
    patch_project_v0_projects_project_id_patch,
    re_evaluate_v0_test_runs_test_run_id_re_evaluate_post,
    register_driver_model_v0_driver_post,
    register_model_v0_register_model_post,
    scenario_sets_upload_v0_scenario_sets_upload_post,
    upload_voice_file_v0_voice_upload_post,
)
from okareo_api_client.api.voice import (
    get_line_v0_outbound_lines_test_run_id_get,
    list_lines_v0_outbound_lines_get,
    turn_line_off_v0_outbound_lines_test_run_id_off_post,
    turn_line_on_v0_outbound_lines_post,
)
from okareo_api_client.errors import UnexpectedStatus
from okareo_api_client.models.body_check_delete_v0_check_check_id_delete import (
    BodyCheckDeleteV0CheckCheckIdDelete,
)
from okareo_api_client.models.body_scenario_sets_upload_v0_scenario_sets_upload_post import (
    BodyScenarioSetsUploadV0ScenarioSetsUploadPost,
)
from okareo_api_client.models.check_create_update_schema import CheckCreateUpdateSchema
from okareo_api_client.models.check_create_update_schema_check_config_type_0 import (
    CheckCreateUpdateSchemaCheckConfigType0,
)
from okareo_api_client.models.create_group_v0_groups_post_body_type_0 import (
    CreateGroupV0GroupsPostBodyType0,
)
from okareo_api_client.models.datapoint_filter_search_payload import (
    DatapointFilterSearchPayload,
)
from okareo_api_client.models.datapoint_list_item import DatapointListItem
from okareo_api_client.models.datapoint_search import DatapointSearch
from okareo_api_client.models.driver_model_response import DriverModelResponse
from okareo_api_client.models.driver_model_schema import DriverModelSchema
from okareo_api_client.models.driver_prompt_request import DriverPromptRequest
from okareo_api_client.models.driver_prompt_response import DriverPromptResponse
from okareo_api_client.models.error_response import ErrorResponse
from okareo_api_client.models.evaluator_brief_response import EvaluatorBriefResponse
from okareo_api_client.models.evaluator_detailed_response import (
    EvaluatorDetailedResponse,
)
from okareo_api_client.models.evaluator_generate_response import (
    EvaluatorGenerateResponse,
)
from okareo_api_client.models.evaluator_spec_request import EvaluatorSpecRequest
from okareo_api_client.models.find_test_data_point_payload import (
    FindTestDataPointPayload,
)
from okareo_api_client.models.full_data_point_item import FullDataPointItem
from okareo_api_client.models.http_validation_error import HTTPValidationError
from okareo_api_client.models.model_under_test_response import ModelUnderTestResponse
from okareo_api_client.models.model_under_test_response_models_type_0 import (
    ModelUnderTestResponseModelsType0,
)
from okareo_api_client.models.model_under_test_schema import ModelUnderTestSchema
from okareo_api_client.models.outbound_line_item import OutboundLineItem
from okareo_api_client.models.outbound_line_request import OutboundLineRequest
from okareo_api_client.models.project_patch_schema import ProjectPatchSchema
from okareo_api_client.models.project_response import ProjectResponse
from okareo_api_client.models.project_schema import ProjectSchema
from okareo_api_client.models.re_evaluate_payload import ReEvaluatePayload
from okareo_api_client.models.scenario_data_poin_response import (
    ScenarioDataPoinResponse,
)
from okareo_api_client.models.scenario_set_create import ScenarioSetCreate
from okareo_api_client.models.scenario_set_generate import ScenarioSetGenerate
from okareo_api_client.models.scenario_set_generate_generation_schema_type_0 import (
    ScenarioSetGenerateGenerationSchemaType0,
)
from okareo_api_client.models.scenario_set_response import ScenarioSetResponse
from okareo_api_client.models.scenario_type import ScenarioType
from okareo_api_client.models.seed_data import SeedData
from okareo_api_client.models.target_model_response import TargetModelResponse
from okareo_api_client.models.test_data_point_item import TestDataPointItem
from okareo_api_client.models.test_run_item import TestRunItem
from okareo_api_client.models.test_run_type import TestRunType
from okareo_api_client.models.voice_driver_model_response import (
    VoiceDriverModelResponse,
)
from okareo_api_client.models.voice_upload_request import VoiceUploadRequest
from okareo_api_client.models.voice_upload_response import VoiceUploadResponse
from okareo_api_client.types import UNSET, File, Unset

from .common import BASE_URL, CALIBRATE_TIME_OUT
from .model_under_test import BaseModel, ModelUnderTest

CHECK_DEPRECATION_WARNING = (
    "The `evaluator` naming convention is deprecated and will not be supported in a future release. "
    "Please use `check` in place of `evaluator` when invoking this method."
)

# Error message for empty generation
# TODO: Determine warning criteria by status_code = 422
_EMPTY_GENERATION_MESSAGE = "No scenario rows generated for scenario_id"

CUSTOM_MODEL_STRS = ["custom", "custom_batch"]


class ProjectScopedPayload(Protocol):
    """Any generated request body that carries a ``project_id`` field."""

    project_id: Any


# The two Project helpers are type-preserving: what a caller hands in is the shape
# it gets back. Typing them with these instead of `Any` keeps mypy checking every
# call site that reassigns a typed variable from them.
PayloadT = TypeVar("PayloadT", bound=ProjectScopedPayload)
ProjectIdT = TypeVar("ProjectIdT", bound=Union[str, UUID, Unset, None])


def check_deprecation_warning() -> None:
    warnings.warn(CHECK_DEPRECATION_WARNING, DeprecationWarning, stacklevel=2)


class SeedDataRow(TypedDict):
    input: Union[dict, list, str]
    result: Union[dict, list, str]


class BaseGenerationSchema(PydanticBaseModel):
    """A base schema class for specifying structured outputs to synthetic data generators."""

    @classmethod
    def to_dict(cls) -> dict:
        version_major = int(pydantic.VERSION.split(".")[0])
        if version_major >= 2:
            return cls.model_json_schema()
        else:
            # Workaround for older pydantic versions
            return cls.schema()


class Okareo:
    """A class for interacting with Okareo API and for formatting request data."""

    def __init__(
        self,
        api_key: str,
        base_path: str = BASE_URL,  # type: ignore
        timeout: Optional[float] = None,
        project: Union[str, UUID, None] = None,
    ):
        """
        Args:
            api_key: Your Okareo API key.
            base_path: Okareo API base URL.
            timeout: HTTP timeout in seconds for every request this client makes
                that does not set its own, including the Project lookup this
                constructor does. Omit it (None) for no timeout. These calls set
                their own timeout, which replaces this one: `calibrate_check` (its
                `timeout` argument, 720 s by default), `download_call_recording`,
                `download_voice` and `ingest_conversations` (120 s each), and the
                Run status polls in `wait_for_test_run` (30 s each). Some calls hold
                their request open while the server works: `run_test`,
                `run_simulation`, `evaluate`, `re_evaluate`, `generate_scenario_set`,
                `generate_check`, `generate_driver_prompt` and `create_trace_eval`. A
                `run_test` can take an hour. A timeout shorter than one of these
                calls cuts it off, so pass no timeout, or one longer than the longest
                of them.
            project: The Project this client works in — its **name** or its id.
                Omit to keep the server's default Project (the pre-Projects
                behavior). Resolved and validated here, at construction.
        """
        self.api_key = api_key
        self.client = Client(
            base_url=base_path,
            # otherwise everything except 201 and 422 is swallowed
            raise_on_unexpected_status=True,
            timeout=httpx.Timeout(timeout) if timeout is not None else None,
        )
        response = get_all_projects_v0_projects_get.sync(
            client=self.client,
            api_key=self.api_key,
        )
        self.validate_response(response)
        # Client-level Project (G5): applied wherever a per-call value is not given.
        # Precedence everywhere: per-call / explicitly-set field > client-level >
        # server default. Resolved against the projects list the connectivity
        # check just fetched, so a bad name or id fails HERE with a clear message
        # instead of silently scattering data — and a name costs no extra call.
        # Archived Projects resolve on purpose — they stay fully usable.
        self.project_id: Optional[str] = None
        if project is not None:
            assert isinstance(response, list)
            self.project_id = self._resolve_project(project, response)

    def set_project(self, project: Union[str, UUID, None]) -> None:
        """Switch the client-level Project mid-script by name or id (None clears it).

        Fetches a fresh Project list to resolve against — freshness over the cost
        of one extra call on an infrequent operation.
        """
        if project is None:
            self.project_id = None
            return
        self.project_id = self._resolve_project(project, self.get_projects())

    @staticmethod
    def _resolve_project(
        project: Union[str, UUID], projects: List[ProjectResponse]
    ) -> str:
        """Resolve a Project name or id to its id.

        A value that parses as a UUID is matched as an id and never falls back to
        a name lookup — so a wrong id fails rather than quietly matching something
        else. Anything else is matched as a name, case-insensitively and ignoring
        surrounding whitespace; Project names are unique per organization, so a
        name identifies exactly one Project.
        """
        value = str(project).strip()
        try:
            wanted_id: Optional[UUID] = UUID(value)
        except ValueError:
            wanted_id = None

        for candidate in projects:
            if wanted_id is not None:
                if UUID(str(candidate.id)) == wanted_id:
                    return str(wanted_id)
            elif str(candidate.name).strip().casefold() == value.casefold():
                return str(UUID(str(candidate.id)))

        names = ", ".join(f"{p.name} ({p.id})" for p in projects)
        raise ValueError(f"Unknown project {value!r}. Available Projects: {names}")

    @staticmethod
    def _validate_project_name(name: str) -> None:
        """Reject a Project name the server would reject, before the round trip.

        Leading or trailing whitespace is not part of a name — it makes two
        Projects look identical in the picker while being distinct rows, so the
        server refuses it. Catch it here so the caller gets a local error.
        """
        if name != name.strip():
            raise ValueError(
                f"Project name {name!r} has leading or trailing whitespace. "
                f"Use {name.strip()!r} instead."
            )

    def _resolved_project_id(self, per_call: ProjectIdT) -> Union[ProjectIdT, str]:
        """Per-call value when given; else the client-level Project; else the
        caller's own unset sentinel (None or UNSET), which the server resolves to
        the default Project.

        The return type is the caller's own type widened only by ``str`` (the
        client-level id), so each call site stays type-checked.
        """
        if per_call is not None and not isinstance(per_call, Unset):
            return per_call
        if self.project_id is not None:
            return self.project_id
        return per_call

    def _with_client_project(
        self, payload: PayloadT, as_uuid: bool = False
    ) -> PayloadT:
        """Return ``payload``, or a copy with ``project_id`` filled from the
        client level when the field is UNSET (an explicitly-set field — including
        an explicit None — wins). The caller's object is never mutated."""
        if self.project_id is None:
            return payload
        if not isinstance(payload.project_id, Unset):
            return payload
        filled = copy.copy(payload)
        filled.project_id = UUID(self.project_id) if as_uuid else self.project_id
        return filled

    @staticmethod
    def seed_data_from_list(data_list: List[SeedDataRow]) -> List[SeedData]:
        """
        Create a list of SeedData objects from a list of dictionaries.

        Each dictionary in the input list must have 'input' and 'result' keys.

        Args:
            data_list (List[SeedDataRow]): A list of dictionaries, where each dictionary
                                        contains 'input' and 'result' keys.

        Returns:
            List[SeedData]: A list of SeedData objects created from the input dictionaries.
        """
        seed_data_list = []
        for data in data_list:
            seed_input: Union[dict, list, str] = data["input"]
            seed_result: Union[dict, list, str] = data["result"]
            seed_data = SeedData(input_=seed_input, result=seed_result)
            seed_data_list.append(seed_data)

        return seed_data_list

    def get_projects(self) -> List[ProjectResponse]:
        """
        Get a list of all Okareo projects available to the user.

        Returns:
            List[ProjectResponse]: A list of ProjectResponse objects accessible to the user.

        Raises:
            TypeError: If the API response is an error.
            ValueError: If no response is received from the API.
        """
        response = get_all_projects_v0_projects_get.sync(
            client=self.client,
            api_key=self.api_key,
        )
        self.validate_response(response)
        assert isinstance(response, List)

        return response

    def create_project(
        self, name: str, tags: Union[Unset, List[str]] = UNSET
    ) -> ProjectResponse:
        """
        Create a new Okareo project.

        Args:
            name (str): The name of the new project.
            tags (Union[Unset, List[str]], optional): Optional list of tags to associate with the project.

        Returns:
            ProjectResponse: The created ProjectResponse object.

        Raises:
            TypeError: If the API response is an error.
            ValueError: If the name has leading or trailing whitespace, or if no
                response is received from the API.
        """
        self._validate_project_name(name)
        response = create_project_v0_projects_post.sync(
            client=self.client,
            api_key=self.api_key,
            body=ProjectSchema(name=name, tags=tags),
        )
        self.validate_response(response)
        assert isinstance(response, ProjectResponse)

        return response

    def get_project(self, project_id: Union[str, UUID]) -> ProjectResponse:
        """
        Get a single project by id.

        Args:
            project_id (Union[str, UUID]): The ID of the project to fetch.

        Returns:
            ProjectResponse: The requested project.

        Raises:
            TypeError: If the API response is an error.
            ValueError: If no response is received from the API.
        """
        response = get_project_v0_projects_project_id_get.sync(
            project_id=UUID(str(project_id)),
            client=self.client,
            api_key=self.api_key,
        )
        self.validate_response(response)
        assert isinstance(response, ProjectResponse)

        return response

    def update_project(
        self,
        project_id: Union[str, UUID],
        name: Union[Unset, str] = UNSET,
        tags: Union[Unset, List[str]] = UNSET,
    ) -> ProjectResponse:
        """
        Update a project's name and/or tags. Only the fields you pass are changed.

        Args:
            project_id (Union[str, UUID]): The ID of the project to update.
            name (Union[Unset, str], optional): New name for the project.
            tags (Union[Unset, List[str]], optional): Replacement tag list.

        Returns:
            ProjectResponse: The updated project.

        Raises:
            ValueError: If the name has leading or trailing whitespace.
        """
        if not isinstance(name, Unset):
            self._validate_project_name(name)
        response = patch_project_v0_projects_project_id_patch.sync(
            project_id=UUID(str(project_id)),
            client=self.client,
            api_key=self.api_key,
            body=ProjectPatchSchema(name=name, tags=tags),
        )
        self.validate_response(response)
        assert isinstance(response, ProjectResponse)
        return response

    def archive_project(self, project_id: Union[str, UUID]) -> ProjectResponse:
        """
        Archive a project. Archiving is reversible and restricts nothing — an
        archived project stays fully usable; it is only hidden from the project
        picker. The default ("Global") project cannot be archived.

        Note: until the generated client is regenerated, the returned
        ProjectResponse carries the archive state in
        ``additional_properties["is_archived"]``.
        """
        response = patch_project_v0_projects_project_id_patch.sync(
            project_id=UUID(str(project_id)),
            client=self.client,
            api_key=self.api_key,
            body=ProjectPatchSchema(is_archived=True),
        )
        self.validate_response(response)
        assert isinstance(response, ProjectResponse)
        return response

    def unarchive_project(self, project_id: Union[str, UUID]) -> ProjectResponse:
        """
        Unarchive a project, restoring it to the project picker.

        Note: until the generated client is regenerated, the returned
        ProjectResponse carries the archive state in
        ``additional_properties["is_archived"]``.
        """
        response = patch_project_v0_projects_project_id_patch.sync(
            project_id=UUID(str(project_id)),
            client=self.client,
            api_key=self.api_key,
            body=ProjectPatchSchema(is_archived=False),
        )
        self.validate_response(response)
        assert isinstance(response, ProjectResponse)
        return response

    def _get_custom_model_invoker(
        self, data: Dict[str, Any]
    ) -> tuple[dict[str, Any], Any, Any, Any]:
        for custom_model_str in CUSTOM_MODEL_STRS:
            if custom_model_str in data["models"].keys():
                model_invoker = data["models"][custom_model_str]["model_invoker"]
                del data["models"][custom_model_str]["model_invoker"]
                return data, model_invoker, None, None
        for model_key in ["custom_target", "custom_target_async"]:
            if model_key in data["models"].keys():
                model_invoker = data["models"][model_key]["model_invoker"]
                session_starter = data["models"][model_key]["session_starter"]
                session_ender = data["models"][model_key]["session_ender"]
                del data["models"][model_key]["model_invoker"]
                data["models"][model_key]["session_starter"] = True
                data["models"][model_key]["session_ender"] = True
                return data, model_invoker, session_starter, session_ender
        return data, None, None, None

    def _set_custom_model_invoker(
        self,
        data: Dict[str, Any],
        model_invoker: Any,
        session_starter: Any,
        session_ender: Any,
    ) -> Any:
        for custom_model_str in CUSTOM_MODEL_STRS:
            if custom_model_str in data.keys():
                data[custom_model_str]["model_invoker"] = model_invoker
        for model_key in ["custom_target", "custom_target_async"]:
            if model_key in data.keys():
                data[model_key]["model_invoker"] = model_invoker
                data[model_key]["session_starter"] = session_starter
                data[model_key]["session_ender"] = session_ender
        return data

    def register_model(
        self,
        name: str,
        tags: Union[List[str], None] = None,
        project_id: Union[str, UUID, None] = None,
        model: Union[None, BaseModel, List[BaseModel]] = None,
        update: bool = False,
        sensitive_fields: Union[List[str], None] = None,
    ) -> ModelUnderTest:
        """
        Register a new Model Under Test (MUT) to use in an Okareo evaluation.

        Args:
            name (str): The name of the model. Model names must be unique within a project. Using the same name will return or update the existing model.
            tags (Union[List[str], None], optional): Optional list of tags to associate with the model.
            project_id (Union[str, None], optional): The project ID to associate the model with.
            model (Union[None, BaseModel, List[BaseModel]], optional): The model or list of models to register.
            update (bool, optional): Whether to update an existing model with the same name. Defaults to False.
            sensitive_fields (List[str], optional): A list of sensitive fields to mask in the model parameters. Defaults to None.

        Returns:
            ModelUnderTest: The registered ModelUnderTest object.

        Raises:
            TypeError: If the API response is an error.
            ValueError: If no response is received from the API.
        """
        project_id = self._resolved_project_id(project_id)
        if tags is None:
            tags = []
        data: Dict[str, Any] = {
            "name": name,
            "tags": tags,
            "update": update,
            "sensitive_fields": sensitive_fields,
        }
        # will rename name to model in the future api-breaking release
        model_invoker = None
        session_starter = None
        session_ender = None
        if isinstance(model, BaseModel) or (
            isinstance(model, list) and all(isinstance(x, BaseModel) for x in model)
        ):
            models = model if isinstance(model, list) else [model]
            data["models"] = {}
            for model in models:
                if model.type == "driver":
                    params = model.params()
                    data["models"][params["type"]] = params
                else:
                    data["models"][model.type] = model.params()
            (
                data,
                model_invoker,
                session_starter,
                session_ender,
            ) = self._get_custom_model_invoker(data)
        if project_id is not None:
            data["project_id"] = project_id
        request_body = ModelUnderTestSchema.from_dict(data)
        response = register_model_v0_register_model_post.sync(
            client=self.client, api_key=self.api_key, body=request_body
        )

        self.validate_response(response)
        assert isinstance(response, ModelUnderTestResponse)
        model_data = data.get("models")
        if model_invoker and isinstance(model_data, dict):
            model_data = self._set_custom_model_invoker(
                model_data, model_invoker, session_starter, session_ender
            )
        if response.warning:
            print(response.warning)
        return ModelUnderTest(
            client=self.client,
            api_key=self.api_key,
            mut=response,
            models=model_data,
        )

    def get_model(self, name: str, version: str | int = "latest") -> ModelUnderTest:
        """Fetch a model under test based on the name and version.

        Args:
            name (str): The name of the model to fetch.
            version (str | int, optional): The version of the model to fetch. Defaults to "latest".
        """
        response = get_model_under_test_by_name_and_version_v0_models_under_test_name_version_get.sync(
            client=self.client, api_key=self.api_key, name=name, version=version
        )

        self.validate_response(response)
        assert isinstance(response, ModelUnderTestResponse)

        if isinstance(response.models, ModelUnderTestResponseModelsType0):
            model_data = response.models.to_dict()
        else:
            model_data = {}

        if response.warning:
            print(response.warning)

        return ModelUnderTest(
            client=self.client,
            api_key=self.api_key,
            mut=response,
            models=model_data,
        )

    def create_scenario_set(
        self, create_request: ScenarioSetCreate
    ) -> ScenarioSetResponse:
        """
        Create a new scenario set to use in an Okareo evaluation or as a seed for synthetic data generation.

        Args:
            create_request (ScenarioSetCreate): The request object containing scenario set details and seed data. The ScenarioSetCreate object should include:

        Returns:
            ScenarioSetResponse: The created ScenarioSetResponse object.

        Raises:
            ValueError: If the seed data is empty or if no response is received from the API.
            TypeError: If the API response is an error.

        Example:
        ```python
        seed_data = okareo_client.seed_data_from_list([
            {"input": {"animal": "fish", "color": "red"}, "result": "red"},
            {"input": {"animal": "dog", "color": "blue"}, "result": "blue"},
            {"input": {"animal": "cat", "color": "green"}, "result": "green"}
        ])
        create_request = ScenarioSetCreate(name="My Scenario Set", seed_data=seed_data)
        okareo_client.create_scenario_set(create_request)
        ```
        """
        if create_request.seed_data == [] or create_request.seed_data is None:
            raise ValueError("Non-empty seed data is required to create a scenario set")

        create_request = self._with_client_project(create_request, as_uuid=True)
        response = create_scenario_set_v0_scenario_sets_post.sync(
            client=self.client, api_key=self.api_key, body=create_request
        )

        self.validate_response(response)
        assert isinstance(response, ScenarioSetResponse)
        if response.warning:
            print(response.warning)
        return response

    def upload_scenario_set(
        self,
        scenario_name: str,
        file_path: str,
        project_id: Union[Unset, str, UUID] = UNSET,
    ) -> ScenarioSetResponse:
        """
        Upload a file as a scenario set to use in an Okareo evaluation or as a seed for synthetic data generation.

        Args:
            scenario_name (str): The name to assign to the uploaded scenario set.
            file_path (str): The path to the file to upload.
            project_id (Union[Unset, str], optional): The project ID to associate with the scenario set.

        Returns:
            ScenarioSetResponse: The created ScenarioSetResponse object.

        Raises:
            UnexpectedStatus: If the API returns an unexpected status.
            TypeError: If the API response is an error.
            ValueError: If no response is received from the API.

        Example:
        ```python
        project_id = "your_project_id"  # Optional, can be None
        okareo_client.upload_scenario_set(
            scenario_name="My Uploaded Scenario Set",
            file_path="/path/to/scenario_set_file.json",
            project_id=project_id or None,
        )
        ```
        """
        project_id = self._resolved_project_id(project_id)
        try:
            file_name = os.path.basename(file_path)

            with open(file_path, "rb") as binary_io:
                multipart_body = BodyScenarioSetsUploadV0ScenarioSetsUploadPost(
                    name=scenario_name,
                    project_id=(
                        UUID(project_id)
                        if isinstance(project_id, str)
                        and not isinstance(project_id, Unset)
                        else project_id
                    ),
                    file=File(file_name=file_name, payload=binary_io),
                )
                response = scenario_sets_upload_v0_scenario_sets_upload_post.sync(
                    client=self.client,
                    api_key=self.api_key,
                    body=multipart_body,
                )

            self.validate_response(response)
            assert isinstance(response, ScenarioSetResponse)
            if response.warning:
                print(response.warning)
            return response
        except UnexpectedStatus as e:
            print(e.content)
            raise

    def download_scenario_set(
        self,
        scenario: Union[ScenarioSetResponse, str],
        file_path: str = "",
    ) -> Any:
        """
        Download a scenario set from Okareo to the client's local filesystem.

        Args:
            scenario_set (ScenarioSetResponse): The scenario set to download.
            file_path (str, optional): The path where the file will be saved. If not provided, uses scenario set name.

        Returns:
            File: The downloaded file object.

        Example:
        ```python
        response_file = okareo_client.download_scenario_set(create_scenario_set)
        with open(response_file.name) as scenario_file:
            for line in scenario_file:
                print(line)
        ```
        """
        try:
            scenario_id = (
                scenario if isinstance(scenario, str) else scenario.scenario_id
            )
            response = self.client.get_httpx_client().request(
                method="get",
                url=f"/v0/scenario_sets_download/{scenario_id}",
                headers={
                    "accept": "application/json",
                    "api-key": self.api_key,
                },
            )
            filename = response.headers["content-disposition"].split('"')[1]
            if file_path != "":
                filename = file_path
            binary_file = open(filename, "wb")
            binary_file.write(response.content)
            binary_file.close()
            return binary_file
        except Exception as e:
            print(e)
            raise

    def generate_scenarios(
        self,
        source_scenario: Union[str, UUID, ScenarioSetResponse],
        name: str,
        number_examples: int,
        project_id: Union[Unset, str, UUID] = UNSET,
        generation_type: Union[Unset, ScenarioType] = ScenarioType.REPHRASE_INVARIANT,
    ) -> ScenarioSetResponse:
        """
        Generate a synthetic scenario set based on an existing seed scenario.

        Args:
            source_scenario (Union[str, ScenarioSetResponse]): The source scenario set or its ID to generate from.
            name (str): The name for the new generated scenario set.
            number_examples (int): The number of synthetic examples to generate per seed scenario row.
            project_id (Union[Unset, str], optional): The project ID to associate with the generated scenario set.
            generation_type (Union[Unset, ScenarioType], optional): The type of scenario generation to use.

        Returns:
            ScenarioSetResponse: The generated synthetic scenario set.

        Raises:
            TypeError: If the API response is an error.
            ValueError: If no response is received from the API.

        Example:
        ```python
        source_scenario = "source_scenario_id"  # or ScenarioSetResponse object
        generated_set = okareo_client.generate_scenarios(
            source_scenario=source_scenario,
            name="Generated Scenario Set",
            number_examples=100,
            project_id="your_project_id",
            generation_type=ScenarioType.REPHRASE_INVARIANT
        )
        print(generated_set.app_link) # Prints the link to the generated scenario set
        ```
        """
        project_id = self._resolved_project_id(project_id)
        scenario_id = (
            source_scenario.scenario_id
            if isinstance(source_scenario, ScenarioSetResponse)
            else source_scenario
        )
        return self.generate_scenario_set(
            ScenarioSetGenerate(
                source_scenario_id=(
                    UUID(scenario_id) if isinstance(scenario_id, str) else scenario_id
                ),
                name=name,
                number_examples=number_examples,
                project_id=(
                    UUID(project_id) if isinstance(project_id, str) else project_id
                ),
                generation_type=generation_type,
            )
        )

    def generate_scenario_set(
        self, create_request: ScenarioSetGenerate
    ) -> ScenarioSetResponse:
        """
        Generate a synthetic scenario set based on an existing seed scenario and a ScenarioSetGenerate object. Offers more controls than the comparable `generate_scenarios` method.

        Args:
            create_request (ScenarioSetGenerate): The request object specifying scenario generation parameters.

        Returns:
            ScenarioSetResponse: The generated synthetic scenario set.

        Example:
        ```python
        generate_request = ScenarioSetGenerate(
            source_scenario_id="seed_scenario_id",
            name="My Synthetic Scenario Set",
            number_examples=50,
            project_id="your_project_id",
            generation_type=ScenarioType.REPHRASE_INVARIANT,
        )
        generated_set = okareo_client.generate_scenario_set(generate_request)
        print(generated_set.app_link)  # Prints the link to the generated scenario set
        ```
        """
        # Convert BaseGenerationSchema class to the generated model type
        if (
            hasattr(create_request, "generation_schema")
            and isinstance(create_request.generation_schema, type)
            and hasattr(create_request.generation_schema, "to_dict")
        ):
            create_request.generation_schema = (
                ScenarioSetGenerateGenerationSchemaType0.from_dict(
                    create_request.generation_schema.to_dict()
                )
            )

        create_request = self._with_client_project(create_request, as_uuid=True)
        response = generate_scenario_set_v0_scenario_sets_generate_post.sync(
            client=self.client, api_key=self.api_key, body=create_request
        )

        if self.validate_generate_scenario_response(response):
            self.validate_response(response)
            assert isinstance(response, ScenarioSetResponse)
        else:
            # return empty response
            return ScenarioSetResponse(
                project_id=(
                    create_request.project_id
                    if create_request.project_id
                    else UUID(int=0)
                ),
                scenario_id=UNSET,
                time_created=datetime.datetime.now(),
                type_=(
                    create_request.generation_type.value
                    if create_request.generation_type
                    else ""
                ),
            )

        return response

    def get_scenario_data_points(
        self, scenario_id: Union[str, UUID]
    ) -> List[ScenarioDataPoinResponse]:
        """
        Fetch the scenario data points associated with a scenario set with scenario_id.

        Args:
            scenario_id (str): The ID of the scenario set to fetch data points for.

        Returns:
            List[ScenarioDataPoinResponse]: A list of scenario data point responses associated with the scenario set.

        Example:
        ```python
        okareo_client = Okareo(api_key="your_api_key")
        scenario_id = "your_scenario_id"
        data_points = okareo_client.get_scenario_data_points(scenario_id)
        for dp in data_points:
            print(dp.input_, dp.result)
        ```
        """
        response = (
            get_scenario_set_data_points_v0_scenario_data_points_scenario_id_get.sync(
                client=self.client,
                api_key=self.api_key,
                scenario_id=(
                    UUID(scenario_id) if isinstance(scenario_id, str) else scenario_id
                ),
            )
        )

        self.validate_response(response)
        assert isinstance(response, List)

        return response

    def find_test_data_points(
        self, test_data_point_payload: FindTestDataPointPayload
    ) -> List[Union[TestDataPointItem, FullDataPointItem]]:
        """
        Fetch the test run data points associated as specified in the payload.

        Args:
            test_data_point_payload (FindTestDataPointPayload): The payload specifying the test data point search criteria.

        Returns:
            List[Union[TestDataPointItem, FullDataPointItem]]:
                A list of test or full data point items.

        Raises:
            TypeError: If the API response is an error.

        Example:
        ```python
        from okareo_api_client.models.find_test_data_point_payload import (
            FindTestDataPointPayload,
        )

        test_run_id = "your_test_run_id"  # Replace with your actual test run ID
        payload = FindTestDataPointPayload(
            test_run_id=test_run_id,
        )
        data_points = okareo_client.find_test_data_points(payload)
        for dp in data_points:
            print(dp)
        ```
        """
        data = find_test_data_points_v0_find_test_data_points_post.sync(
            client=self.client, api_key=self.api_key, body=test_data_point_payload
        )
        if not data:
            return []
        self.validate_response(data)
        assert isinstance(data, list)
        # TODO: Narrow this method return type to List[FullDataPointItem]
        # and update downstream annotations/tests that still expect TestDataPointItem.
        return cast(List[Union[TestDataPointItem, FullDataPointItem]], data)

    def validate_response(self, response: Any) -> None:
        if isinstance(response, ErrorResponse):
            error_message = f"error: {response.detail}"
            print(error_message)
            raise TypeError(error_message)
        if response is None:
            print("Received no response (None) from the API")
            raise ValueError("No response received")

    def validate_generate_scenario_response(self, response: Any) -> bool:
        if (
            isinstance(response, ErrorResponse)
            and _EMPTY_GENERATION_MESSAGE in response.detail[0]
        ):
            # TODO: parse 422 status code rather than string matching
            # Generated scenario is empty. Raise warning rather than error.
            warning_message = f"warning: {response.detail}"
            print(warning_message)
            warnings.warn(
                warning_message,
                category=UserWarning,
                stacklevel=2,
            )
            return False
        return True

    def find_datapoints(
        self, datapoint_search: DatapointSearch
    ) -> List[DatapointListItem]:
        """
        Fetch the datapoints specified by a Datapoint Search.

        Args:
            datapoint_search (DatapointSearch): The search criteria for fetching datapoints.

        Returns:
            List[DatapointListItem]: A list of datapoint items matching the search.

        Raises:
            TypeError: If the API response is an error.

        Example:
        ```python
        from okareo_api_client.models.datapoint_search import DatapointSearch

        ### Search based on a test run ID
        test_run__id = "your_test_run_id"  # Replace with your actual test run ID
        search = DatapointSearch(
            test_run_id=test_run__id,
        )
        datapoints = okareo_client.find_datapoints(search)
        for dp in datapoints:
            print(dp)

        ### Search based on a context token from a logger
        logger_config = {
            "api_key": "<API_KEY>",
            "tags": ["logger-test"],
            "context_token": random_string(10),
        }
        # Use the logger config to log completions from CrewAI or Autogen
        ...

        # Search for the logged datapoints by the context token
        search = DatapointSearch(
            context_token=context_token,
        )
        datapoints = okareo_client.find_datapoints(search)
        for dp in datapoints:
            print(dp)
        ```
        """
        datapoint_search = self._with_client_project(datapoint_search)
        data = get_datapoints_v0_find_datapoints_post.sync(
            client=self.client,
            api_key=self.api_key,
            body=datapoint_search,
        )
        if not data:
            return []
        self.validate_response(data)
        assert isinstance(data, list)
        return data

    def find_datapoints_filter(
        self, datapoint_search: DatapointFilterSearchPayload
    ) -> List[DatapointListItem]:
        """
        Fetch the datapoints specified by a Datapoint Search.

        Args:
            datapoint_search (DatapointFilterSearchPayload): The search criteria for fetching datapoints.

        Returns:
            List[DatapointListItem]: A list of datapoint items matching the search.

        Raises:
            TypeError: If the API response is an error.

        Example:
        ```python
        from okareo_api_client.models.datapoint_filter_search_payload import DatapointFilterSearchPayload

        ### Search based on a test run ID
        test_run__id = "your_test_run_id"  # Replace with your actual test run ID
        search = DatapointFilterSearchPayload(
            test_run_id=test_run__id,
        )
        datapoints = okareo_client.find_datapoints(search)
        for dp in datapoints:
            print(dp)

        ### Find datapoints based on filters on datapoints fields
        from okareo_api_client.models.datapoint_filter_search_payload import DatapointFilterSearchPayload
        from okareo_api_client.models.filter_condition import FilterCondition
        from okareo_api_client.models.comparison_operator import ComparisonOperator

        search = DatapointFilterSearchPayload(
            filters=[FilterCondition(
                field=DatapointField.TEST_RUN_ID,
                operator=ComparisonOperator.EQUAL,
                value="France"
            )]
        )
        datapoints = okareo_client.find_datapoints_filter(search)
        for dp in datapoints:
            print(dp)
        ```
        """
        datapoint_search = self._with_client_project(datapoint_search, as_uuid=True)
        data = get_datapoints_filter_v0_find_datapoints_filter_post.sync(
            client=self.client,
            api_key=self.api_key,
            body=datapoint_search,
        )
        if not data:
            return []
        self.validate_response(data)
        assert isinstance(data, list)
        return data

    def delete_datapoint(self, datapoint_id: Union[str, UUID]) -> None:
        """
        Delete one datapoint and what is stored with it: its check results,
        metadata, trace, notes and any recorded voice audio.

        A datapoint that belongs to a test run is refused; those are removed by
        deleting the test run.

        Args:
            datapoint_id (Union[str, UUID]): The id of the datapoint to delete.

        Raises:
            ValueError: Okareo refused the delete, with its reason: the datapoint
                belongs to a test run (409) or does not exist (404).

        Example:
        ```python
        okareo_client.delete_datapoint("your_datapoint_id")
        ```
        """
        response = self._call_raising_refusals(
            "delete_datapoint",
            lambda: delete_datapoint_v0_datapoints_datapoint_id_delete.sync_detailed(
                client=self.client,
                api_key=self.api_key,
                datapoint_id=UUID(str(datapoint_id)),
            ),
        )
        if response.status_code != HTTPStatus.NO_CONTENT:
            error = cast(ErrorResponse, response.parsed)
            raise ValueError(
                f"delete_datapoint failed: {int(response.status_code)} {error.detail}"
            )

    def generate_evaluator(
        self, create_evaluator: EvaluatorSpecRequest
    ) -> EvaluatorGenerateResponse:
        check_deprecation_warning()
        return self.generate_check(create_evaluator)

    def generate_check(
        self, create_check: EvaluatorSpecRequest
    ) -> EvaluatorGenerateResponse:
        """
        Generate the contents of a Check based on an EvaluatorSpecRequest. Can be used to generate a behavioral (model-based) or a deterministic (code-based) check. Check names must be unique within a project.

        Args:
            create_check (EvaluatorSpecRequest): The specification for the check to generate.

        Returns:
            EvaluatorGenerateResponse: The generated check response.

        Example:
        ```python
        from okareo_api_client.models.evaluator_spec_request import EvaluatorSpecRequest
        from okareo.okareo import OkareoClient, BaseCheck

        # Generate a behavioral model-based check
        spec = EvaluatorSpecRequest(
            description="Checks if the output contains toxic language.",
            requires_scenario_input=False,
            requires_scenario_result=False,
            output_data_type="bool", # bool, int, float
        )
        okareo_client = Okareo(api_key="your_api_key")
        generated_check = okareo_client.generate_check(spec)

        # Inspect the generated check to ensure it meets your requirements
        print(generated_check)

        # Upload the generated check to Okareo to use in evaluations
        toxicity_check = okareo.create_or_update_check(
            name="toxicity_check",
            description=generated_check.description,
            check=ModelBasedCheck(  # type: ignore
                prompt_template=check.generated_prompt,
                check_type=CheckOutputType.PASS_FAIL,
            ),
        )
        # Inspect the uploaded check
        print(toxicity_check)
        ```
        """
        response = check_generate_v0_check_generate_post.sync(
            client=self.client, api_key=self.api_key, body=create_check
        )
        self.validate_response(response)
        assert isinstance(response, EvaluatorGenerateResponse)

        return response

    def get_all_evaluators(self) -> List[EvaluatorBriefResponse]:
        check_deprecation_warning()
        return self.get_all_checks()

    def get_all_checks(
        self, all_versions: bool = False
    ) -> List[EvaluatorBriefResponse]:
        """
        Fetch all available checks.

        Args:
            all_versions: If True, return all versions of every check (full
                version history).  Defaults to False (latest version only).

        Returns:
            List[EvaluatorBriefResponse]: A list of EvaluatorBriefResponse objects representing all available checks.

        Example:
        ```python
        checks = okareo_client.get_all_checks()
        for check in checks:
            print(check.name, check.id)

        # Include full version history
        all_checks = okareo_client.get_all_checks(all_versions=True)
        ```
        """
        if all_versions:
            resp = self.client.get_httpx_client().request(
                method="get",
                url="/v0/checks",
                params={"all-versions": "true"},
                headers={"api-key": self.api_key},
            )
            if resp.status_code not in (200, 201):
                raise ValueError(
                    f"Failed to fetch checks: {resp.status_code} {resp.text}"
                )
            return [EvaluatorBriefResponse.from_dict(item) for item in resp.json()]

        response = get_all_checks_v0_checks_get.sync(
            client=self.client,
            api_key=self.api_key,
        )
        self.validate_response(response)
        assert isinstance(response, List)

        return response

    def get_evaluator(self, evaluator_id: str) -> EvaluatorDetailedResponse:
        check_deprecation_warning()
        return self.get_check(evaluator_id)

    def get_check(
        self,
        check_id: Union[str, UUID],
        version: Union[str, int, None] = None,
    ) -> EvaluatorDetailedResponse:
        """
        Fetch details for a specific check by UUID or by name.

        Args:
            check_id: A check UUID (str or UUID object) **or** a check name
                (str).  When a name is given the method resolves it to a UUID
                via the list endpoint.
            version: Optional version number or the string ``"latest"``.
                Only used when *check_id* is a name.  ``None`` and
                ``"latest"`` both resolve to the most recent version.

        Returns:
            EvaluatorDetailedResponse: The detailed response for the specified check.

        Raises:
            ValueError: If no check matches the given name/version.

        Example:
        ```python
        # By UUID (existing behaviour)
        check = okareo_client.get_check("your_check_uuid")

        # By name (latest version)
        check = okareo_client.get_check("my_check")
        check = okareo_client.get_check("my_check", version="latest")

        # By name + pinned version
        check = okareo_client.get_check("my_check", version=1)
        ```
        """
        if isinstance(version, str) and version == "latest":
            version = None

        # If an explicit version is requested, treat check_id as a name.
        if isinstance(version, int):
            return self._get_check_by_name(str(check_id), version)

        # Try to interpret as UUID first.
        uuid_val: Optional[UUID] = None
        if isinstance(check_id, UUID):
            uuid_val = check_id
        else:
            try:
                uuid_val = UUID(check_id)
            except ValueError:
                pass

        if uuid_val is not None:
            response = get_check_v0_check_check_id_get.sync(
                client=self.client,
                api_key=self.api_key,
                check_id=uuid_val,
            )
            self.validate_response(response)
            assert isinstance(response, EvaluatorDetailedResponse)
            return response

        # It's a name — resolve to the latest version.
        return self._get_check_by_name(str(check_id))

    def _get_check_by_name(
        self, name: str, version: Optional[int] = None
    ) -> EvaluatorDetailedResponse:
        """Resolve a check name (+ optional version) to a detailed response."""

        all_checks = self.get_all_checks(all_versions=True)
        matches = [c for c in all_checks if c.name == name]
        if not matches:
            raise ValueError(f"No check found with name '{name}'")
        brief = self._select_check_by_version(
            name=name, matches=matches, version=version
        )
        return self.get_check(self._check_brief_id(brief, name))

    def _read_check_version(self, row: EvaluatorBriefResponse) -> Optional[int]:
        if isinstance(row.version, int):
            return row.version
        legacy = row.additional_properties.get("version")
        if isinstance(legacy, int):
            return legacy
        return None

    def _select_check_by_version(
        self,
        name: str,
        matches: List[EvaluatorBriefResponse],
        version: Optional[int],
    ) -> EvaluatorBriefResponse:
        if version is None:
            return max(
                matches,
                key=lambda row: self._read_check_version(row) or 0,
            )

        exact = [c for c in matches if self._read_check_version(c) == version]
        if exact:
            return exact[0]

        available_versions = sorted(
            value
            for value in (self._read_check_version(c) for c in matches)
            if value is not None
        )
        raise ValueError(
            f"No check found with name '{name}' and version {version}. "
            f"Available versions: {available_versions}"
        )

    def _check_brief_id(
        self, brief: EvaluatorBriefResponse, name: str
    ) -> Union[str, UUID]:
        if isinstance(brief.id, (UUID, str)):
            return brief.id
        raise ValueError(f"Check '{name}' has no id")

    def delete_evaluator(self, evaluator_id: str, evaluator_name: str) -> str:
        check_deprecation_warning()
        return self.delete_check(evaluator_id, evaluator_name)

    def delete_check(self, check_id: Union[str, UUID], check_name: str) -> str:
        """
        Deletes a check identified by its ID and name.

        Args:
            check_id (str): The unique identifier of the check to delete.
            check_name (str): The name of the check to delete.

        Returns:
            str: A message indicating the result of the deletion.

        Example:
        ```python
        result = okareo_client.delete_check(check_id="abc123", check_name="MyCheck")
        print(result)  # Output: Check deletion was successful
        ```
        """
        check_delete_v0_check_check_id_delete.sync(
            client=self.client,
            api_key=self.api_key,
            check_id=UUID(check_id) if isinstance(check_id, str) else check_id,
            body=BodyCheckDeleteV0CheckCheckIdDelete.from_dict({"name": check_name}),
        )
        return "Check deletion was successful"

    def create_or_update_check(
        self,
        name: str,
        description: str,
        check: BaseCheck,
        tags: Optional[List[str]] = None,
    ) -> EvaluatorDetailedResponse:
        """
        Create or update an existing check. If the check with 'name' already exists, then this method will update the existing check. Otherwise, this method will create a new check.

        Args:
            name (str): The unique name of the check to create or update.
            description (str): A human-readable description of the check.
            check (BaseCheck): An instance of BaseCheck containing the check configuration.
            tags: Optional list of string tags to associate with the check.

        A model-based check's `prompt_template` may only use the current template
        variables (see `ModelBasedCheck`). Okareo rejects any other placeholder on save,
        including the legacy aliases: replace `{generation}` with `{message_history}`,
        `{input}` with `{scenario_input}`, and `{result}` with `{scenario_result}`.
        To judge a conversation, use `{message_history}`.
        `{audio_messages}` and `{audio_output}` have no replacement — remove them, since
        audio is injected as multimodal content rather than through a placeholder.

        A saved check may come back with a `warning`: advice about a known problem in
        its prompt. It is printed, and it is on the returned response. It does not mean
        the save failed.

        Returns:
            EvaluatorDetailedResponse: The detailed response from the evaluator after creating or updating the check.

        Raises:
            AssertionError: If the response is not an instance of EvaluatorDetailedResponse.
            ValueError: If the response validation fails.

        Example:
        ```python
        from okareo.checks import CheckOutputType, ModelBasedCheck

        my_check = ModelBasedCheck(
            prompt_template='''Is the agent's last reply 15 words or fewer?
        Return true if it is and false if it is not.

        <Examples>

        # Message History:
        [{'role': 'user', 'content': 'What are your hours?'}, {'role': 'assistant', 'content': 'We are open 9 am to 5 pm.'}]

        Result: true
        Explanation: The last reply has 8 words.

        # Message History:
        [{'role': 'user', 'content': 'What are your hours?'}, {'role': 'assistant', 'content': 'Thanks for asking! Our hours change by season, so let me explain how each season works before I give you the times.'}]

        Result: false
        Explanation: The last reply has 22 words.

        </Examples>

        # Message History:
        {message_history}''',
            check_type=CheckOutputType.PASS_FAIL,
        )

        response = okareo_client.create_or_update_check(
            name="my_word_count_check",
            description="Custom check that the agent's last reply is 15 words or fewer.",
            check=my_check,
            tags=["prod", "v1"],
        )

        print(response)
        ```
        """
        check_config = CheckCreateUpdateSchemaCheckConfigType0.from_dict(
            check.check_config()
        )
        body = CheckCreateUpdateSchema(
            name=name, description=description, check_config=check_config
        )
        # Provenance: Checks are shared org-wide, but the column records where the
        # Check was authored — fill it from the client-level Project when set.
        body = self._with_client_project(body, as_uuid=True)
        if tags is not None:
            body["tags"] = tags
        response = check_create_or_update_v0_check_create_or_update_post.sync(
            client=self.client,
            api_key=self.api_key,
            body=body,
        )
        self.validate_response(response)
        assert isinstance(response, EvaluatorDetailedResponse)
        if response.warning:
            print(response.warning)

        return response

    def create_group(
        self,
        name: str,
        tags: Union[List[str], None] = None,
        source: Union[dict, None] = None,
    ) -> Any:
        request_body = CreateGroupV0GroupsPostBodyType0()
        if source:
            request_body.additional_properties.update(source)
        response = create_group_v0_groups_post.sync_detailed(
            client=self.client,
            body=request_body,
            name=name,
            tags=tags if tags is not None else UNSET,
            api_key=self.api_key,
        )
        self.validate_response(response)

        return json.loads(response.content)

    def add_model_to_group(self, group: Any, model: Any) -> Any:
        response = add_model_to_group_v0_groups_group_id_models_post.sync_detailed(
            client=self.client,
            group_id=group.get("id", ""),
            model_id=model.mut_id,
            api_key=self.api_key,
        )
        self.validate_response(response)
        return response.parsed.additional_properties  # type: ignore

    def create_trace_eval(self, group: Any, context_token: str) -> Any:
        """
        Create a trace evaluation for a group.

        Args:
            group_id (str): The ID of the group.
            context_token (str): The context token for the trace.

        Returns:
            The created trace evaluation details.

        Raises:
            OkareoAPIException: If the API request fails.
        """
        response = create_trace_eval_v0_groups_group_id_trace_eval_post.sync_detailed(
            client=self.client,
            group_id=group.get("id", ""),
            context_token=context_token,
            api_key=self.api_key,
        )
        self.validate_response(response)
        return response.parsed

    def evaluate(
        self,
        name: str,
        test_run_type: TestRunType,
        scenario_id: Union[Unset, str] = UNSET,
        datapoint_ids: Union[Unset, list[str]] = UNSET,
        filter_group_id: Union[Unset, str] = UNSET,
        tags: Union[Unset, list[str]] = UNSET,
        metrics_kwargs: Union[Dict[str, Any], Unset] = UNSET,
        checks: Union[Unset, list[str]] = UNSET,
    ) -> TestRunItem:
        """
        Evaluate datapoints using the specified parameters.

        Args:
            scenario_id: ID of the scenario set
            metrics_kwargs: Dictionary of metrics to be measured
            name: Name of the test run
            test_run_type: Type of test run
            tags: Tags for filtering test runs
            checks: List of checks to include
            datapoint_ids: List of datapoint IDs to filter by
            filter_group_id: ID of the datapoint filter group to apply

        Returns:
            TestRunItem: The evaluation results as a TestRunItem object.

        Example:
        ```python
        checks = ["model_refusal"]  # one or more checks to apply in the evaluation
        test_run = okareo.evaluate(
            name="My Test Run",
            test_run_type=TestRunType.NL_GENERATION,
            checks=checks,
            datapoint_ids=["datapoint_id_1", "datapoint_id_2"],
        )
        print(test_run.app_link)  # View link to eval results in Okareo app
        ```
        """
        return ModelUnderTest._evaluate_internal(
            client=self.client,
            api_key=self.api_key,
            name=name,
            test_run_type=test_run_type,
            scenario_id=scenario_id,
            datapoint_ids=datapoint_ids,
            filter_group_id=filter_group_id,
            tags=tags,
            metrics_kwargs=metrics_kwargs,
            checks=checks,
        )

    def create_or_update_driver(self, driver: Driver) -> Driver:
        """Create or update a simulation driver by name.

        Args:
            driver: Driver definition to register. If a driver with the same
                name already exists, it is updated.

        Returns:
            Driver: The created or updated driver.
        """
        request_body = DriverModelSchema.from_dict(
            {
                **driver.to_dict(),
                "temperature": _DRIVER_TEMPERATURE_OLDER_SERVERS_REQUIRE,
            }
        )
        # Provenance: Drivers are shared org-wide; the column records authorship.
        # Fill the wire schema, not the Driver — Driver.to_dict() drops project_id.
        request_body = self._with_client_project(request_body, as_uuid=True)
        response = register_driver_model_v0_driver_post.sync(
            client=self.client,
            body=request_body,
            api_key=self.api_key,
        )
        self.validate_response(response)
        if not response:
            print("Empty response from API")
        assert (
            response is not None
            and not isinstance(response, HTTPValidationError)
            and not isinstance(response, ErrorResponse)
            and any(
                isinstance(response, r)
                for r in [DriverModelResponse, VoiceDriverModelResponse]
            )
        )
        assert response.name

        # Explicitly construct driver response to avoid backwards compatibility issues
        return Driver.from_response(response)

    def get_driver_by_name(self, driver_name: str) -> Driver:
        """Retrieve a simulation driver by name.

        Args:
            driver_name: The name of the driver to retrieve.

        Returns:
            Driver: The driver with the specified name.
        """
        response = get_driver_v0_driver_identifier_get.sync(
            client=self.client,
            api_key=self.api_key,
            identifier=driver_name,
        )
        self.validate_response(response)
        if not response:
            print("Empty response from API")
        assert (
            response is not None
            and not isinstance(response, HTTPValidationError)
            and not isinstance(response, ErrorResponse)
            and any(
                isinstance(response, r)
                for r in [DriverModelResponse, VoiceDriverModelResponse]
            )
            and response.name
        )

        # Explicitly construct driver response to avoid backwards compatibility issues
        return Driver.from_response(response)

    def create_or_update_target(
        self,
        target: Target,
        tags: Optional[List[str]] = None,
        project_id: Optional[str] = None,
        sensitive_fields: Union[List[str], None] = None,
    ) -> Target:
        """Create or update a simulation target by name.

        Args:
            target: Target definition to register. If a target with the same
                name already exists, it is updated.

        Returns:
            Target: The created or updated target.
        """
        model_invoker = None
        session_starter = None
        session_ender = None

        data: dict[str, Any] = {
            "models": {},
            "name": target.name,
            "tags": tags or [],
            "update": True,
            "sensitive_fields": sensitive_fields,
        }
        model = (
            target.target if isinstance(target.target, dict) else target.target.params()
        )
        data["models"][model["type"]] = model
        (
            data,
            model_invoker,
            session_starter,
            session_ender,
        ) = self._get_custom_model_invoker(data)
        project_id = self._resolved_project_id(project_id)
        if project_id is not None:
            data["project_id"] = project_id
        request_body = ModelUnderTestSchema.from_dict(data)
        response = register_model_v0_register_model_post.sync(
            client=self.client, api_key=self.api_key, body=request_body
        )

        self.validate_response(response)
        assert isinstance(response, ModelUnderTestResponse) and response.name
        if response.warning:
            print(response.warning)

        model_data = data.get("models")
        if model_invoker and isinstance(model_data, dict):
            model_data = self._set_custom_model_invoker(
                model_data, model_invoker, session_starter, session_ender
            )

        # Explicitly construct target response to avoid backwards compatibility issues
        assert isinstance(model_data, dict)
        target_data = model_data[model["type"]]
        assert isinstance(target_data, dict)

        return Target.from_response(response, target_data)

    def get_target_by_name(self, target_name: str) -> Target:
        """Retrieve a simulation target by name.

        Args:
            target_name: The name of the target to retrieve.

        Returns:
            Target: The target with the specified name.
        """
        response = get_target_model_by_name_v0_target_target_model_name_get.sync(
            client=self.client,
            api_key=self.api_key,
            target_model_name=target_name,
        )
        self.validate_response(response)
        if not response:
            print("Empty response from API")
        assert response is not None and isinstance(response, TargetModelResponse)

        # Explicitly construct target response to avoid backwards compatibility issues
        return Target.from_response(response)

    def run_simulation(
        self,
        name: str,
        scenario: Union[ScenarioSetResponse, str],
        target: str | Target,
        driver: Optional[str | Driver] = None,
        checks: Optional[list[str]] = None,
        stop_check: Union[StopConfig, dict, None] = None,
        repeats: Optional[int] = 1,
        max_turns: Optional[int] = 5,
        first_turn: Optional[str] = "target",
        checks_at_every_turn: Optional[bool] = False,
        concurrent_ask_probability: Optional[float] = 0.0,
        turn_transition_time: Optional[int] = 1000,
        augmentation: Optional[Union[Augmentation, dict[str, Any]]] = None,
        silence_timeout_ms: Optional[int] = None,
        hold_timeout_ms: Optional[int] = None,
        api_key: Optional[str] = None,
        api_keys: Optional[dict] = None,
        metrics_kwargs: Optional[dict] = None,
        calculate_metrics: bool = True,
        project_id: Optional[str] = None,
        tags: Optional[list[str]] = None,
        sensitive_fields: Union[List[str], None] = None,
        submit: Optional[bool] = False,
    ) -> TestRunItem:
        """Run a multiturn simulation against a target.

        This method resolves or creates the referenced driver and target,
        builds Simulation parameters (including optional augmentation), and
        executes either ModelUnderTest.run_test (blocking) or
        ModelUnderTest.submit_test (async server-side) using
        TestRunType.MULTI_TURN.

        Parameter summary:
        - ``name``: Name of the resulting test run.
        - ``scenario``: Scenario set object or scenario set ID.
        - ``target`` / ``driver``: Registered names or object definitions.
        - ``checks``: Optional checks to execute.
        - ``stop_check``, ``repeats``, ``max_turns``, ``first_turn``:
          Turn-flow controls.
        - ``checks_at_every_turn``, ``concurrent_ask_probability``,
          ``turn_transition_time``: Runtime simulation controls.
        - ``augmentation``: Optional augmentation settings.
        - ``silence_timeout_ms``: Voice only. How long the caller waits for the
          agent to start replying (500-30000 ms); omitted = the Target's own
          setting if it has one, else the platform default (10 s).
        - ``hold_timeout_ms``: Voice only. Hang up once the agent has produced no
          recognizable speech -- hold music, ringing, dead air -- for this long
          (10000-600000 ms). The clock starts once the caller's line has
          finished and restarts whenever the agent says something recognizable;
          omitted = the Target's own setting if it has one, else off.
        - ``api_key`` / ``api_keys``: Provider credentials for target calls.
        - ``metrics_kwargs`` / ``calculate_metrics``: Metrics configuration.
        - ``project_id`` / ``sensitive_fields``: Registration controls.
        - ``tags``: Tags applied to the **test run** this call creates — always,
          regardless of how ``target`` is supplied. They are persisted on the run
          and can be filtered on with ``Okareo.find_test_runs(tags=[...])``.
          Additionally, when ``target`` is a ``Target`` **object** (which this call
          registers or updates), the same tags are applied to that Target. When
          ``target`` is a **string name**, the existing Target is looked up and its
          tags are left untouched — only the test run is tagged.
        - ``submit``: If True, submit asynchronously via
          ModelUnderTest.submit_test.

        Returns a TestRunItem representing the created simulation test run.
        """
        simulation_params = Simulation(
            stop_check=stop_check,
            repeats=repeats,
            max_turns=max_turns,
            first_turn=first_turn,
            checks_at_every_turn=checks_at_every_turn,
            concurrent_ask_probability=concurrent_ask_probability,
            turn_transition_time=turn_transition_time,
            augmentation=augmentation,
            silence_timeout_ms=silence_timeout_ms,
            hold_timeout_ms=hold_timeout_ms,
        )
        return self._submit_multiturn(
            name=name,
            scenario=scenario,
            target=target,
            driver=driver,
            checks=checks,
            simulation_params=simulation_params,
            submit=submit,
            api_key=api_key,
            api_keys=api_keys,
            metrics_kwargs=metrics_kwargs,
            calculate_metrics=calculate_metrics,
            project_id=project_id,
            tags=tags,
            sensitive_fields=sensitive_fields,
        )

    def _resolve_driver_and_target(
        self,
        *,
        driver: Optional[str | Driver],
        target: str | Target,
        project_id: Optional[str],
        tags: Optional[list[str]] = None,
        sensitive_fields: Union[List[str], None] = None,
    ) -> tuple[Driver, Target]:
        """Resolve (creating or updating where an object was passed) the Driver
        and Target a simulation names. Shared by every way of starting one."""
        # create or update driver if needed
        if isinstance(driver, Driver):
            driver_model = self.create_or_update_driver(driver)
        elif not driver:
            driver_model = self.create_or_update_driver(Driver(name="default_driver"))
        else:
            driver_model = self.get_driver_by_name(driver)

        # create or update target if needed
        if isinstance(target, Target):
            if isinstance(target.target, dict):
                if (
                    target.target["type"] == "custom_target"
                    and "model_invoker" not in target.target
                ):
                    raise TypeError(
                        "Cannot retrieve Target by name for CustomMultiturnTarget"
                    )

            target_model = self.create_or_update_target(
                target, tags or [], project_id, sensitive_fields
            )
        else:
            target_model = self.get_target_by_name(target)
            assert isinstance(target_model.target, dict)
            if target_model.target["type"] == "custom_target":
                raise TypeError(
                    "Cannot retrieve Target by name for CustomMultiturnTarget"
                )
        return driver_model, target_model

    def _submit_multiturn(
        self,
        *,
        name: str,
        scenario: Union[ScenarioSetResponse, str],
        target: str | Target,
        driver: Optional[str | Driver],
        checks: Optional[list[str]],
        simulation_params: Any,
        submit: Optional[bool],
        api_key: Optional[str] = None,
        api_keys: Optional[dict] = None,
        metrics_kwargs: Optional[dict] = None,
        calculate_metrics: bool = True,
        project_id: Optional[str] = None,
        tags: Optional[list[str]] = None,
        sensitive_fields: Union[List[str], None] = None,
    ) -> TestRunItem:
        """Shared MULTI_TURN submit path: resolve the driver + target, build the MUT, and
        run/submit the test with the given (already-built) ``simulation_params``.

        Used by both ``run_simulation`` (conventional turn/repeats) and ``run_load_test``
        (concurrency/duration); they differ only in the ``simulation_params`` they construct,
        so neither public surface leaks the other's concern.
        """
        project_id = self._resolved_project_id(project_id)
        driver_model, target_model = self._resolve_driver_and_target(
            driver=driver,
            target=target,
            project_id=project_id,
            tags=tags,
            sensitive_fields=sensitive_fields,
        )

        # create MUT object
        dummy_response = ModelUnderTestResponse(
            id=(
                UUID(target_model.id)
                if isinstance(target_model.id, str)
                else (target_model.id if target_model.id else UUID(int=0))
            ),
            project_id=(
                UUID(project_id)
                if isinstance(project_id, str)
                else (project_id if project_id else UUID(int=0))
            ),
            name=target_model.name,
            tags=tags or [],
            time_created=datetime.datetime.now().isoformat(),
            version=1,
        )

        assert isinstance(target_model.target, dict)
        mut = ModelUnderTest(
            client=self.client,
            api_key=self.api_key,
            mut=dummy_response,
            models={target_model.target["type"]: target_model.target},
        )

        # run_test
        fn = mut.submit_test if submit else mut.run_test
        return fn(
            scenario=scenario,
            name=name,
            api_key=api_key if api_key else self.api_key,
            api_keys=api_keys,
            metrics_kwargs=metrics_kwargs,
            test_run_type=TestRunType.MULTI_TURN,
            calculate_metrics=calculate_metrics,
            checks=checks,
            simulation_params=simulation_params,
            driver_id=str(driver_model.id) if driver_model.id else None,
            tags=tags,
        )

    def run_load_test(
        self,
        name: str,
        scenario: Union[ScenarioSetResponse, str],
        target: Union[str, Target],
        load_concurrent: int,
        load_duration_s: float,
        driver: Optional[Union[str, Driver]] = None,
        checks: Optional[List[str]] = None,
        per_call_max_duration_s: Optional[float] = None,
        first_turn: Optional[str] = "target",
        max_turns: Optional[int] = 5,
        max_total_calls: Optional[int] = None,
        api_key: Optional[str] = None,
        api_keys: Optional[dict] = None,
        project_id: Optional[str] = None,
        calculate_metrics: bool = True,
    ) -> TestRunItem:
        """Run a closed-loop VOICE LOAD TEST: hold ``load_concurrent`` conversations for
        ``load_duration_s`` seconds against an existing scenario set.

        The load knobs are ``load_concurrent`` (# calls to hold), ``load_duration_s``
        (plateau seconds) and, optionally, ``max_total_calls`` (a conversation budget).
        Everything that paces the ramp and protects the system from a runaway — the
        provider call-creation rate, the ramp deadline, the plateau-detection fraction, and
        the stop backstops — is an INTERNAL SAFETY mechanism derived server-side; it is
        deliberately not exposed here so a caller can't mistune it.

        Distinct from ``run_simulation`` (which evaluates a scenario set once): here you
        specify LOAD, and the server cycles the scenario's rows for as long as the plateau
        runs. A run produces roughly ``load_concurrent × load_duration_s / mean
        conversation length`` conversations, or exactly ``max_total_calls`` if that is
        reached first. ``checks`` score every call's datapoint (quality-under-load).
        Internally this sets the target's ``max_parallel_requests`` to ``load_concurrent``
        and submits a MULTI_TURN run whose server-side manager holds the plateau and ends
        it gracefully (measured from the ACTUAL plateau, and aborting a doomed ramp). Pair
        with a never-end driver prompt.

        ``scenario``: the scenario set to draw callers from, exactly as ``run_simulation``
        takes it. The server cycles its rows for the whole hold (wrapping from the last
        row back to the first); each row's ``result`` is the expected outcome the checks
        judge against, so outcome checks such as ``result_completed`` work the same as in
        a simulation. No scenario set is created by this call.

        **Contract change from 0.0.157**: ``seed_data`` is removed (this method no longer
        creates a scenario set from inline rows) and ``scenario`` is now the required
        second positional argument, mirroring ``run_simulation``. Build the scenario set
        first with ``create_scenario_set`` (or ``seed_data_from_list``) and pass it here.

        **Conversation budget** (``max_total_calls``): the number of conversations to
        START. Once that many have been dialed no replacement is dialed; in-flight calls
        finish naturally (not cut) and the run ends when they drain. Budget and hold race:
        whichever is reached first ends the run. Must be ``>= load_concurrent`` (a budget
        below the concurrency could never reach the plateau) and ``>= 1``.

        **Per-call bounds** (``max_turns`` and ``per_call_max_duration_s``): each call is
        bounded by a turn cap AND a wall-clock cap, whichever comes first. ``max_turns``
        (default 5, the same as ``run_simulation``) ends a call at that many exchanges
        ("Reached the turn limit"); size it to your agent's flow, exactly as you would for
        a simulation. ``per_call_max_duration_s`` ends a call that has run that many
        seconds since call setup ("per-call max duration reached"); ``None`` (the
        default) means the server defaults it to the run's own length, hold + estimated
        ramp + drain margin, so a call that never ends on its own cannot outlive the
        run. Either way the call is graceful-ended and its slot immediately backfilled,
        so the plateau guarantee is unchanged. Both are truncation only — they size
        nothing.

        **Who speaks first** (``first_turn``): shapes each held call, not the load.
        ``"target"`` (the default, matching ``run_simulation``) has the simulated caller
        listen for the agent's opening turn before speaking, which is what most voice
        agents expect. Pass ``first_turn="driver"`` for a target that waits for the caller
        to speak first; otherwise the call would sit in silence until the turn timeout.
        This does not change the load contract above.

        **Server requirement**: row cycling is done by the server and requires an
        okareo server release that cycles scenario rows for load tests. Against an
        older server that does not cycle, the scenario is exhausted after one pass and
        the run's concurrency decays from there; supply enough rows to cover the hold in
        that case.

        Returns a ``TestRunItem`` for the load-test run.
        """
        if load_concurrent < 1 or load_duration_s <= 0:
            raise ValueError(
                "load_concurrent >= 1 and load_duration_s > 0 are required"
            )
        if first_turn not in ("driver", "target"):
            raise ValueError(
                f'first_turn must be "driver" or "target", got {first_turn!r}'
            )
        # The user specifies only load; every SAFETY cap (ramp deadline, plateau fraction,
        # hard per-call kill, dial rate, concurrency) is enforced SERVER-SIDE.
        # The flat loadtest_* knobs (validated; still before any network call).
        loadtest_cfg = self._load_test_cfg(
            load_concurrent=load_concurrent,
            load_duration_s=load_duration_s,
            per_call_max_duration_s=per_call_max_duration_s,
            max_total_calls=max_total_calls,
        )

        # Concurrency governor: the executor holds `load_concurrent` calls in flight and
        # dials a replacement on completion.
        if isinstance(target, Target) and hasattr(
            target.target, "max_parallel_requests"
        ):
            target.target.max_parallel_requests = load_concurrent  # type: ignore[union-attr]

        # Build the MULTI_TURN simulation_params directly — repeats + first_turn plus the
        # flat loadtest_* knobs — and submit via the shared path. run_simulation's own
        # surface stays purely conventional and never sees the load-test knobs. The
        # scenario is forwarded verbatim: the server cycles its rows for the whole hold, and
        # `repeats` is NOT used (the server expands it row-major, A,A,..,B,B.., which would
        # run the plateau all-A then all-B, whereas cycling walks the rows evenly).
        # `max_turns` is a real per-call bound here, alongside per_call_max_duration_s:
        # the server ends a call on whichever of the two comes first.
        simulation_params = Simulation(
            repeats=1,  # the server cycles rows; never use repeats (row-major)
            max_turns=max_turns,
            # "target" (default, as in run_simulation): wait for the agent's greeting.
            # "driver": the caller opens the call.
            first_turn=first_turn,
        ).to_dict()
        simulation_params.update(loadtest_cfg)
        return self._submit_multiturn(
            name=name,
            scenario=scenario,
            target=target,
            driver=driver,
            checks=checks,
            simulation_params=simulation_params,
            submit=True,
            api_key=api_key,
            api_keys=api_keys,
            calculate_metrics=calculate_metrics,
            project_id=project_id,
        )

    @staticmethod
    def _load_test_cfg(
        *,
        load_concurrent: int,
        load_duration_s: float,
        per_call_max_duration_s: Optional[float],
        max_total_calls: Optional[int],
    ) -> Dict[str, Any]:
        """Build and validate the flat ``loadtest_*`` knobs ``run_load_test`` ships.

        Ships ONLY the user-specified load values. The server manager derives the ramp
        deadline, plateau fraction, and backstops internally (from the provider it actually
        dials with) — see distributed_executor._loadtest_ramp_decision.
        """
        cfg: Dict[str, Any] = {
            "loadtest_load_duration_s": float(load_duration_s),
            "loadtest_target_concurrent": int(load_concurrent),
        }
        # Per-call truncation (optional): forward the flat cap. The runner graceful-ends
        # each call at the cap and the manager backfills the slot; shape/pacing caps (floor,
        # hard kill, dial rate) are enforced server-side, so the SDK only forwards the knob
        # (guarding a non-positive value).
        if per_call_max_duration_s is not None:
            cap_s = float(per_call_max_duration_s)
            if cap_s <= 0:
                raise ValueError("per_call_max_duration_s must be > 0 when provided")
            cfg["loadtest_per_call_max_duration_s"] = cap_s
        # Conversation budget (optional): "N conversations or T seconds, whichever first".
        # Validated here so a bad budget never reaches the server: below 1 is meaningless,
        # and below load_concurrent could never reach the plateau (the server enforces the
        # same bound with a 400).
        if max_total_calls is not None:
            budget = int(max_total_calls)
            if budget < 1:
                raise ValueError(
                    f"max_total_calls must be >= 1 when provided, got {max_total_calls!r}"
                )
            if budget < load_concurrent:
                raise ValueError(
                    f"max_total_calls ({budget}) must be >= load_concurrent "
                    f"({load_concurrent}); a budget below the concurrency can never "
                    "reach the plateau"
                )
            cfg["loadtest_max_total_calls"] = budget
        return cfg

    # --- Outbound simulations: the agent under test calls Okareo -------------

    def start_outbound_simulation(
        self,
        name: str,
        scenario: Union[ScenarioSetResponse, str],
        target: str | Target,
        driver: Optional[str | Driver] = None,
        checks: Optional[list[str]] = None,
        max_turns: Optional[int] = None,
        first_turn: Optional[str] = None,
        max_duration_s: Optional[int] = None,
        idle_timeout_s: Optional[int] = None,
        expected_caller_ids: Optional[list[str]] = None,
        api_keys: Optional[dict] = None,
        project_id: Optional[str] = None,
        tags: Optional[list[str]] = None,
    ) -> OutboundLineItem:
        """Turn on a simulation that the agent under test calls.

        Use this for an agent that *places* calls (collections, reminders,
        sales). Okareo cannot dial such an agent, so the direction is reversed:
        this assigns an Okareo phone number, the agent calls it, and the Driver
        answers as the person being called. Each call is one conversation and
        takes the next Scenario row, starting over after the last.

        Nothing is dialed by this call. It returns as soon as the number is
        assigned; the calls happen whenever the agent places them. The
        simulation stays on, holding the number, until `stop_outbound_simulation`
        is called or one of its limits is reached. Turn it off as soon as the
        calls are made: Okareo numbers are limited, and an organization may
        only have a few simulations on at once.

        Parameter summary:
        - ``name``: Name of the resulting test run.
        - ``scenario``: Scenario set object or scenario set ID.
        - ``target``: A registered name, or a ``Target`` wrapping a
          ``ReceivingPhoneTarget``. A target Okareo dials is refused.
        - ``driver``: The person who answers. A registered name or a ``Driver``;
          omitted = the default driver.
        - ``checks``: Checks to score each call with.
        - ``max_turns``: Turn cap for the answering side of each call.
        - ``first_turn``: ``"driver"`` (default) = the person answering speaks
          first, as someone picking up a phone does; ``"target"`` = the calling
          agent speaks first.
        - ``max_duration_s``: Turn off automatically after this long (60-28800;
          omitted = 2 hours).
        - ``idle_timeout_s``: Turn off after this long with no calls (at least
          60; omitted = 30 minutes).
        - ``expected_caller_ids``: Numbers the agent calls from. When set here
          or on the target, a call from any other number is not answered.
        - ``api_keys``: Provider credentials, as for ``run_simulation``.

        Returns:
            The outbound simulation's state: ``test_run_id`` (use it to check,
            stop and read results), ``status`` (``"on"``), ``number`` (the
            number for the agent to call) and ``max_until`` (when it turns
            itself off, as a Unix timestamp).

        Raises:
            ValueError: A limit is out of range, the target is one Okareo
                dials, or Okareo refused the request. The message carries the
                reason: the organization is on a trial plan, too many are
                already on, or no number is free.
        """
        if max_duration_s is not None and not 60 <= max_duration_s <= 28800:
            raise ValueError(
                "max_duration_s must be between 60 and 28800 seconds (8 hours)."
            )
        if idle_timeout_s is not None and idle_timeout_s < 60:
            raise ValueError("idle_timeout_s must be at least 60 seconds.")

        project_id = self._resolved_project_id(project_id)
        driver_model, target_model = self._resolve_driver_and_target(
            driver=driver, target=target, project_id=project_id, tags=tags
        )
        target_params = target_model.target
        if (
            not isinstance(target_params, dict)
            or target_params.get("call_direction") != RECEIVING_CALL_DIRECTION
        ):
            raise ValueError(
                f"Target '{target_model.name}' is dialed by Okareo, so it cannot "
                "receive calls. Use a Target wrapping ReceivingPhoneTarget for "
                "start_outbound_simulation, or run_simulation for this Target."
            )

        body = self._outbound_request_body(
            name=name,
            scenario=scenario,
            target_id=target_model.id,
            driver_id=driver_model.id,
            checks=checks,
            max_turns=max_turns,
            first_turn=first_turn,
            max_duration_s=max_duration_s,
            idle_timeout_s=idle_timeout_s,
            expected_caller_ids=expected_caller_ids,
            api_keys=api_keys,
        )

        return self._outbound_item(
            "start_outbound_simulation",
            lambda: turn_line_on_v0_outbound_lines_post.sync(
                client=self.client,
                api_key=self.api_key,
                body=OutboundLineRequest.from_dict(body),
            ),
        )

    def stop_outbound_simulation(
        self, test_run_id: Union[str, UUID]
    ) -> OutboundLineItem:
        """Turn an outbound simulation off and give its number back.

        No new calls are answered. Calls already in progress finish, so it is
        safe to call this while one is still connected; the returned ``status``
        is ``"draining"`` until they end, then ``"off"``. The run is scored
        once it is off: wait with ``wait_for_test_run(test_run_id)`` and read
        it like any other run. A simulation that received no calls ends as a
        failed run that says so.

        Calling this on one that is already off returns its state unchanged.

        Args:
            test_run_id: The id ``start_outbound_simulation`` returned.

        Raises:
            ValueError: Okareo refused the request, e.g. no outbound
                simulation has this id.
        """
        return self._outbound_item(
            "stop_outbound_simulation",
            lambda: turn_line_off_v0_outbound_lines_test_run_id_off_post.sync(
                client=self.client,
                api_key=self.api_key,
                test_run_id=UUID(str(test_run_id)),
            ),
        )

    def get_outbound_simulation(
        self, test_run_id: Union[str, UUID]
    ) -> OutboundLineItem:
        """Check an outbound simulation: whether it is on, and how many calls
        it has answered.

        Args:
            test_run_id: The id ``start_outbound_simulation`` returned.

        Returns:
            Its state. ``status`` is ``"on"``, ``"draining"`` or ``"off"``;
            ``calls_received`` counts the calls answered so far; once it is
            off, ``close_reason`` says why (turned off, a limit reached, or
            the run ended).

        Raises:
            ValueError: Okareo refused the request, e.g. no outbound
                simulation has this id.
        """
        return self._outbound_item(
            "get_outbound_simulation",
            lambda: get_line_v0_outbound_lines_test_run_id_get.sync(
                client=self.client,
                api_key=self.api_key,
                test_run_id=UUID(str(test_run_id)),
            ),
        )

    def find_outbound_simulations(self) -> List[OutboundLineItem]:
        """List the outbound simulations that are on right now.

        Covers the whole organization, whichever project each belongs to, since
        the limit on how many may be on at once is the organization's. Ones
        that have been turned off are not listed; find those with
        ``find_test_runs``.
        """
        result = self._call_raising_refusals(
            "find_outbound_simulations",
            lambda: list_lines_v0_outbound_lines_get.sync(
                client=self.client, api_key=self.api_key
            ),
        )
        return list(result) if isinstance(result, list) else []

    @staticmethod
    def _outbound_request_body(
        *,
        name: str,
        scenario: Union[ScenarioSetResponse, str],
        target_id: Any,
        driver_id: Any,
        checks: Optional[list[str]],
        max_turns: Optional[int],
        first_turn: Optional[str],
        max_duration_s: Optional[int],
        idle_timeout_s: Optional[int],
        expected_caller_ids: Optional[list[str]],
        api_keys: Optional[dict],
    ) -> Dict[str, Any]:
        """The start request body. Only what was given is sent, so Okareo's
        defaults apply to the rest."""
        scenario_id = (
            scenario.scenario_id
            if isinstance(scenario, ScenarioSetResponse)
            else scenario
        )
        simulation_params = {
            key: value
            for key, value in (("max_turns", max_turns), ("first_turn", first_turn))
            if value is not None
        }
        optional: Dict[str, Any] = {
            "checks": list(checks) if checks else None,
            "api_keys": api_keys or None,
            "simulation_params": simulation_params or None,
            "armed_max_duration_s": max_duration_s,
            "idle_timeout_s": idle_timeout_s,
            "expected_caller_ids": (
                list(expected_caller_ids) if expected_caller_ids else None
            ),
        }
        body: Dict[str, Any] = {
            "mut_id": str(target_id),
            "scenario_id": str(scenario_id),
            "driver_id": str(driver_id),
            "name": name,
        }
        body.update(
            {key: value for key, value in optional.items() if value is not None}
        )
        return body

    def _outbound_item(self, method: str, call: Callable[[], Any]) -> OutboundLineItem:
        result = self._call_raising_refusals(method, call)
        if result is None:
            raise ValueError(f"{method} failed: no result was returned.")
        return cast(OutboundLineItem, result)

    @staticmethod
    def _call_raising_refusals(method: str, call: Callable[[], Any]) -> Any:
        """Run one request and turn a refusal into a ValueError that carries
        Okareo's reason for it."""
        try:
            result = call()
        except UnexpectedStatus as e:
            detail = e.content.decode("utf-8", errors="replace")
            try:
                parsed = json.loads(detail)
                if isinstance(parsed, dict) and parsed.get("detail"):
                    detail = str(parsed["detail"])
            except ValueError:
                pass
            raise ValueError(f"{method} failed: {e.status_code} {detail}") from e
        refused = result.to_dict() if isinstance(result, HTTPValidationError) else None
        if refused is not None:
            raise ValueError(f"{method} failed: 422 {refused}")
        return result

    def generate_driver_prompt(
        self,
        user_input: str,
        prior_prompt: Optional[str] = None,
        language: Optional[str] = None,
        **driver_kwargs: Any,
    ) -> Driver:
        """Generate a structured driver prompt from a one-sentence description.

        Args:
            user_input: Natural language description of the caller persona.
            prior_prompt: Optional existing prompt to refine.
            language: BCP-47 language code (e.g. "en", "es", "fr-CA").
            **driver_kwargs: Extra fields forwarded to the returned Driver
                (e.g. voice, voice_tone). `model_id` and `temperature` are
                deprecated: a value passed for either is ignored, with a
                DeprecationWarning.

        Returns:
            A Driver with the AI-generated name and prompt_template.
        """
        _warn_ignored_driver_settings(
            "generate_driver_prompt",
            {
                "model_id": driver_kwargs.pop("model_id", None),
                "temperature": driver_kwargs.pop("temperature", None),
            },
            stacklevel=2,
        )
        payload: Dict[str, Any] = {"user_input": user_input}
        if prior_prompt is not None:
            payload["prior_prompt"] = prior_prompt
        if language is not None:
            payload["language"] = language
        request_body = DriverPromptRequest.from_dict(payload)
        response = generate_driver_prompt_v0_generate_driver_prompt_post.sync(
            client=self.client,
            body=request_body,
            api_key=self.api_key,
        )
        self.validate_response(response)
        assert isinstance(response, DriverPromptResponse)
        return Driver(
            name=response.suggested_name,
            prompt_template=response.driver_prompt,
            **driver_kwargs,
        )

    def wait_for_test_run(
        self,
        test_run_id: Union[str, UUID],
        poll_interval: float = 10.0,
        timeout: Optional[float] = None,
    ) -> TestRunItem:
        """Block until a submitted Run is FINISHED, polling with short requests.

        The companion to ``run_simulation(..., submit=True)`` and ``submit_test``:
        the submit call returns the accepted Run at once, this waits for it. Each
        poll is one GET with its own timeout; a failed poll is logged and retried.

        Args:
            test_run_id: The id of the submitted Run.
            poll_interval: Seconds between polls. Defaults to 10.
            timeout: Give up after this many seconds. None (default) waits as long
                as the Run runs.

        Raises:
            TestRunError: the Run ended FAILED (with the server's failure message),
                or ``timeout`` passed without a terminal status. On a timeout the
                Run may still be going, so its listener is left running; call
                again to keep waiting.
        """
        item = wait_for_test_run(
            lambda: fetch_test_run(self.client, self.api_key, test_run_id),
            test_run_id,
            poll_interval,
            timeout,
            listener_state=lambda: describe_listener_for_run(test_run_id),
        )
        # A custom multi-turn Target's listener in this process has nothing left
        # to answer; stop it now so it logs its summary and the thread ends.
        stop_listener_for_run(test_run_id)
        if str(item.status or "").upper() == "FAILED":
            raise TestRunError(item.failure_message or "Test run failed.")
        return item

    def find_test_runs(
        self,
        name: Optional[str] = None,
        tags: Optional[list] = None,
        project_id: Optional[str] = None,
        return_model_metrics: bool = False,
    ) -> list:
        """Find existing test runs for simulation/evaluation workflows.

        Args:
            name: Filter results to runs with this exact name (client-side).
            tags: Filter results to runs with these tags (server-side).
            project_id: Scope to a specific project.
            return_model_metrics: Include model_metrics in the response.

        Returns:
            List of test run dicts from the server.
        """
        project_id = self._resolved_project_id(project_id)
        body: Dict[str, Any] = {"return_model_metrics": return_model_metrics}
        if tags:
            body["tags"] = tags
        if project_id:
            body["project_id"] = project_id

        resp = self.client.get_httpx_client().request(
            method="post",
            url="/v0/find_test_runs",
            json=body,
            headers={"api-key": self.api_key, "Content-Type": "application/json"},
        )
        if resp.status_code not in (200, 201):
            raise ValueError(f"find_test_runs failed: {resp.status_code} {resp.text}")
        response = resp.json()
        assert isinstance(response, list)
        if name:
            response = [r for r in response if r.get("name") == name]
        return response

    def re_evaluate(
        self,
        test_run_id: str,
        checks: list,
        name: Optional[str] = None,
        tags: Optional[list] = None,
    ) -> TestRunItem:
        """Re-evaluate an existing test run with different checks.

        No new simulation or phone call is made. The existing conversation
        data is re-scored with the specified checks.

        Args:
            test_run_id: ID of the source test run to re-evaluate.
            checks: List of check names or IDs to apply.
            name: Optional name for the new re-evaluated run.
            tags: Optional tags for the new run.

        Returns:
            The newly created TestRunItem with re-evaluated results.
        """
        payload = ReEvaluatePayload(
            check_ids=checks,
            name=name if name else UNSET,
            tags=tags if tags else UNSET,
        )
        response = re_evaluate_v0_test_runs_test_run_id_re_evaluate_post.sync(
            client=self.client,
            test_run_id=UUID(test_run_id),
            body=payload,
            api_key=self.api_key,
        )
        self.validate_response(response)
        assert isinstance(response, TestRunItem)
        return response

    def calibrate_check(
        self,
        test_run_id: str,
        check: Union[BaseCheck, Dict[str, Any]],
        name: str = "draft_check",
        inspect_only: bool = False,
        timeout: float = CALIBRATE_TIME_OUT,
    ) -> Dict[str, Any]:
        """Try out a draft check against a finished test run without saving anything.

        Nothing is persisted — no check, no test run, no datapoints, no scores. Each
        returned row carries the check's verdict for that row plus the arguments that
        went into it, so you can see whether a variable was even populated before
        trusting the verdict.

        The draft is validated first, under the same rules a check must satisfy to be
        saved. A prompt using an unrecognized or legacy placeholder is refused with a
        message naming it, and no judge call is made.

        Args:
            test_run_id: ID of a completed test run whose rows to calibrate against.
            check: A `ModelBasedCheck` / `CodeBasedCheck` instance, or a raw
                `check_config` dict. The config is sent verbatim and echoed back
                verbatim, so a saved response says which draft produced which verdicts.
            name: Name for the draft. Never saved; it only labels the result column.
            inspect_only: Return the arguments for every row and skip execution
                entirely — no judge calls, no cost.
            timeout: HTTP timeout in seconds. Defaults to `CALIBRATE_TIME_OUT`, which
                sits just above the server's own wall clock. This value replaces the
                client's timeout for this one request.

        Returns:
            The parsed calibration response: the echoed `check_config`, which argument
            surface was used (`check_flow`), row counts with a `truncated` flag when the
            server's row cap was applied, and one entry per test datapoint.

        Raises:
            ValueError: On any non-2xx response, carrying the status code and the
                response body — a 422's `detail` names the placeholder to fix, and a
                504 means the calibration exceeded the server's wall clock.
        """
        check_config = check.check_config() if isinstance(check, BaseCheck) else check
        body: Dict[str, Any] = {
            "name": name,
            "check_config": check_config,
            "inspect_only": inspect_only,
        }
        if isinstance(check, BaseCheck):
            # Derived from the instance, never guessed: the server rejects a declared
            # type that disagrees with the config's keys, so a raw dict sends none.
            body["check_type"] = (
                "code" if isinstance(check, CodeBasedCheck) else "model"
            )

        response = self.client.get_httpx_client().request(
            method="post",
            url=f"/v0/test_runs/{test_run_id}/calibrate_check",
            json=body,
            headers={"api-key": self.api_key, "Content-Type": "application/json"},
            timeout=timeout,
        )
        if response.status_code not in (200, 201):
            raise ValueError(
                f"calibrate_check failed: {response.status_code} {response.text}"
            )
        result = response.json()
        assert isinstance(result, dict)
        return result

    def download_call_recording(self, call_sid: str) -> bytes:
        """Download a voice call recording by its Twilio CallSid.

        Args:
            call_sid: The Twilio CallSid from datapoint metadata
                (e.g. dp.model_metadata.additional_properties["call_sid"]).

        Returns:
            Raw WAV audio bytes.
        """
        response = self.client.get_httpx_client().request(
            method="get",
            url=f"/v0/voice/call_sid/{call_sid}",
            headers={"api-key": self.api_key},
            follow_redirects=True,
            timeout=120,
        )
        response.raise_for_status()
        return response.content

    def upload_voice(
        self,
        file_path: Optional[str] = None,
        file_bytes: Optional[bytes] = None,
        project_id: Optional[str] = None,
    ) -> VoiceUploadResponse:
        """Upload a voice file for use in voice scenarios/simulations.

        Provide either a local `file_path` or in-memory `file_bytes`.

        Args:
            file_path: Path to a local audio file.
            file_bytes: Raw audio bytes.
            project_id: Optional project ID to associate with the uploaded file.

        Returns:
            VoiceUploadResponse: Metadata including a downloadable `file_url`.

        Raises:
            ValueError: If neither `file_path` nor `file_bytes` is provided.
        """
        audio_data = None
        if file_bytes:
            audio_data = file_bytes
        elif file_path:
            with open(file_path, "rb") as audio_file:
                audio_data = audio_file.read()
        else:
            raise ValueError("Either file_path or file_bytes must be provided.")
        audio_b64 = base64.b64encode(audio_data).decode("utf-8")

        project_id = self._resolved_project_id(project_id)
        payload = {"audio": audio_b64}
        if project_id:
            payload["project_id"] = project_id
        request_body = VoiceUploadRequest.from_dict(payload)
        response = upload_voice_file_v0_voice_upload_post.sync(
            client=self.client, api_key=self.api_key, body=request_body
        )

        self.validate_response(response)
        assert isinstance(response, VoiceUploadResponse)

        return response

    def download_voice(
        self,
        file_url: str,
    ) -> bytes:
        """Download a voice file from Okareo.

        Files are always stored as MP3 on the server.

        Args:
            file_url: The file URL returned by upload_voice()
                      (e.g. https://api.okareo.com/v0/voice/file/{project_id}/{file_id}).

        Returns:
            Raw MP3 audio bytes.
        """
        parts = file_url.rstrip("/").split("/")
        file_id = parts[-1]
        project_id = parts[-2]

        response = self.client.get_httpx_client().request(
            method="get",
            url=f"/v0/voice/file/{project_id}/{file_id}",
            headers={"api-key": self.api_key},
            timeout=120,
        )
        response.raise_for_status()

        return response.content

    def create_scenario_set_with_audio_files(
        self,
        name: str,
        data_list: List[Dict[str, str]],
        project_id: Optional[Union[str, UUID]] = None,
    ) -> ScenarioSetResponse:
        """Upload local audio files and create a scenario set in one call.

        Each item's 'input' field should be a local file path to a WAV or MP3
        file. The file is uploaded to Okareo (coerced to MP3), and 'input' is
        replaced with the returned file URL before creating the scenario.

        Args:
            name: Scenario set name.
            data_list: List of dicts with 'input' (local file path) and
                       'result' (expected transcript string).
            project_id: Optional project to associate files and scenario with.

        Returns:
            ScenarioSetResponse from the created scenario set.
        """

        uploaded_data: List[SeedDataRow] = []
        project_id = self._resolved_project_id(project_id)
        pid = str(project_id) if project_id else None
        for item in tqdm(data_list, desc="Uploading audio files"):
            upload_response = self.upload_voice(
                file_path=item["input"],
                project_id=pid,
            )
            uploaded_data.append(
                {
                    "input": upload_response.file_url,
                    "result": item["result"],
                }
            )

        seed_data = self.seed_data_from_list(uploaded_data)
        create_request = ScenarioSetCreate(
            name=name,
            seed_data=seed_data,
            project_id=UUID(str(project_id)) if project_id else UNSET,
        )
        return self.create_scenario_set(create_request)

    def ingest_conversations(
        self,
        project_id: Union[str, UUID, None] = None,
        conversations: Optional[List[Dict[str, Any]]] = None,
        mut_id: Union[str, UUID, None] = None,
    ) -> Dict[str, Any]:
        """Ingest voice conversations for monitoring.

        Accepts one or more conversations from voice platforms (Retell, Twilio, VAPI, etc.)
        and enqueues them for async processing. Each conversation's turns will become
        Datapoint rows, and configured monitors will automatically match and run checks.

        This is the monitoring path, not the simulation path. No ScenarioSets are created.
        The mut_id is optional - when omitted, datapoints are created without MUT association
        and rely entirely on monitor/filter group matching.

        Args:
            project_id: Okareo project ID.
            conversations: List of conversation dictionaries, each containing:
                - source_platform (str): Platform source ('retell', 'twilio', 'vapi', 'elevenlabs', or 'custom')
                - call_id (str): Platform-specific call identifier
                - context_token (str, optional): Context token for correlation (defaults to call_id)
                - audio (dict, optional): Preferred audio shape with one of:
                    - {"type": "url", "url": "https://..."}
                    - {"type": "voice_file_id", "voice_file_id": "uuid"}
                    - {"type": "inline_b64", "inline_b64": "..."}
                - recording_url (str, optional): Legacy compatibility alias for audio URL
                - recording_bytes_b64 (str, optional): Legacy compatibility alias for inline base64 audio
                - transcript (list, optional): Pre-parsed transcript as list of turns with 'role' and 'content'
                - diarization (bool, optional): When transcript is absent, controls whether Okareo runs diarization + ASR. Defaults to True.
                - metadata (dict, optional): Platform-specific metadata
                - tags (list, optional): Tags for monitor matching
                - first_turn (str, optional): For audio-only diarization ('user' or 'assistant' spoke first, defaults to 'assistant')
            mut_id: Optional model under test ID. If not provided, datapoints are created without MUT association (monitoring path).

        Returns:
            Dict with 'status' and list of conversation identifiers.

        Raises:
            httpx.HTTPStatusError: If the API returns an error status.

        Example (monitoring-only, no MUT):
        ```python
        okareo.ingest_conversations(
            project_id="your-project-id",
            conversations=[
                {
                    "source_platform": "retell",
                    "call_id": "call-123",
                    "audio": {
                        "type": "url",
                        "url": "https://retell.ai/recordings/call-123.mp3",
                    },
                    "tags": ["support", "billing"],
                    "metadata": {"customer_id": "cust-456"}
                }
            ]
        )
        ```

        Example (with MUT association):
        ```python
        okareo.ingest_conversations(
            project_id="your-project-id",
            mut_id="your-mut-id",
            conversations=[
                {
                    "source_platform": "custom",
                    "call_id": "call-456",
                    "transcript": [
                        {"role": "user", "content": "Hello", "timestamp_ms": 0},
                        {"role": "assistant", "content": "Hi, how can I help?", "timestamp_ms": 1000}
                    ],
                }
            ]
        )
        ```
        """
        project_id = self._resolved_project_id(project_id)
        if project_id is None:
            raise ValueError(
                "ingest_conversations requires a project_id — pass one per call or "
                "set a client-level Project (Okareo(..., project=...) or set_project)."
            )
        if conversations is None:
            raise ValueError("ingest_conversations requires conversations.")
        payload = {
            "project_id": str(project_id),
            "conversations": conversations,
        }

        # Only include mut_id if provided
        if mut_id is not None:
            payload["mut_id"] = str(mut_id)

        response = self.client.get_httpx_client().request(
            method="post",
            url="/v0/conversations/ingest",
            headers={"api-key": self.api_key, "Content-Type": "application/json"},
            json=payload,
            timeout=120,
        )
        response.raise_for_status()

        json_response = response.json()
        if not isinstance(json_response, dict):
            raise TypeError("Expected JSON object response from conversations ingest")

        return cast(Dict[str, Any], json_response)
