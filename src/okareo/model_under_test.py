import asyncio
import inspect
import json
import logging
import os
import ssl
import threading
import time
import urllib
import warnings
from abc import abstractmethod
from base64 import b64encode, urlsafe_b64decode
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union
from uuid import UUID, uuid4

import aiohttp
import httpx
from attrs import define
from attrs import define as _attrs_define
from attrs import field
from nkeys import from_seed  # type: ignore
from tqdm import tqdm  # type: ignore

from okareo.context_token_path import one_context_token_path
from okareo.error import (
    ListenerBindError,
    MissingApiKeyError,
    MissingVectorDbError,
    TestRunError,
)
from okareo_api_client.api.default import (
    add_datapoint_v0_datapoints_post,
    evaluate_v0_evaluate_post,
    get_scenario_set_data_points_v0_scenario_data_points_scenario_id_get,
    get_test_run_v0_test_runs_test_run_id_get,
    internal_custom_model_listener_v0_internal_custom_model_listener_get,
    run_test_v0_test_run_post,
    submit_test_v0_test_run_submit_post,
)
from okareo_api_client.client import Client
from okareo_api_client.errors import UnexpectedStatus
from okareo_api_client.models import (
    DatapointResponse,
    DatapointSchema,
    ModelUnderTestResponse,
    ScenarioDataPoinResponse,
    TestRunItem,
    TestRunType,
)
from okareo_api_client.models.driver_model_response import DriverModelResponse
from okareo_api_client.models.error_response import ErrorResponse
from okareo_api_client.models.evaluation_payload import EvaluationPayload
from okareo_api_client.models.evaluation_payload_metrics_kwargs import (
    EvaluationPayloadMetricsKwargs,
)
from okareo_api_client.models.scenario_set_response import ScenarioSetResponse
from okareo_api_client.models.target_model_response import TargetModelResponse
from okareo_api_client.models.test_run_payload_v2 import TestRunPayloadV2
from okareo_api_client.models.test_run_payload_v2_api_keys_type_0 import (
    TestRunPayloadV2ApiKeysType0,
)
from okareo_api_client.models.test_run_payload_v2_metrics_kwargs import (
    TestRunPayloadV2MetricsKwargs,
)
from okareo_api_client.models.test_run_payload_v2_model_results_type_0 import (
    TestRunPayloadV2ModelResultsType0,
)
from okareo_api_client.models.test_run_payload_v2_simulation_params_type_0 import (
    TestRunPayloadV2SimulationParamsType0,
)
from okareo_api_client.models.voice_driver_model_response import (
    VoiceDriverModelResponse,
)
from okareo_api_client.types import UNSET, Unset

from .async_utils import AsyncProcessorMixin
from .augmentations import Augmentation
from .listener_binding import (  # LISTENER_BIND_HOOK: okareo-vision checks it here
    LISTENER_BIND_HOOK,
    LISTENER_BIND_TIMEOUT_SECONDS,
    LISTENER_RELEASE_TIMEOUT_SECONDS,
    ListenerBinding,
)

## BEGIN Monkey Patch for nats to use proxy env vars (via aiohttp)
#  Apply monkey patch at module level to allow aiohttp client session to pull proxy env vars
_original_client_session = aiohttp.ClientSession


# Create a wrapper class that inherits from the original ClientSession
class PatchedClientSession(_original_client_session):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        logging.debug("Applying proxy patch to aiohttp")
        logging.debug("Proxy env vars: %s", urllib.request.getproxies())
        kwargs["trust_env"] = True
        super().__init__(*args, **kwargs)


# Replace the original ClientSession with our patched version
aiohttp.ClientSession = PatchedClientSession  # type: ignore
# We import nats only after patching aiohttp to respect the proxy env vars
import nats  # type: ignore # noqa: E402

## END Monkey Patch for nats to use proxy env vars (via aiohttp)

TERMINAL_TEST_RUN_STATUSES = frozenset({"FINISHED", "FAILED"})
# A Run that is still going past this mark gets one explicit log line: it is the
# point past which a client holding one silent HTTP request has been seen cut.
LONG_RUN_MARK_SECONDS = 300.0
TEST_RUN_POLL_TIMEOUT_SECONDS = 30.0
NGS_URL = "wss://connect.ngs.global:443"

# How often the submit-path listener checks its Run's status on its own. Tests
# lower it; a module constant rather than an env knob so a typo cannot kill the
# watchdog silently.
LISTENER_STATUS_POLL_SECONDS = 30.0
# How long stopping a listener waits for its thread: the five seconds its close
# has always had. A listener whose Target defines bind_listener waits
# LISTENER_RELEASE_TIMEOUT_SECONDS more, for the release the bind may return
# (see okareo.listener_binding), which runs before the close. A plain-function
# release is not cut off, so it can outlast this; a wait that gives up says so.
LISTENER_STOP_JOIN_SECONDS = 5.0


def _run_inbox(user_jwt: str, invoke_id: Optional[str]) -> dict:
    """nats.connect's ``inbox_prefix`` for this run: the run's own reply inbox
    when its credentials allow it, otherwise NATS's default."""
    if not invoke_id:
        return {}
    prefix = f"_INBOX_{invoke_id}"
    try:
        payload = user_jwt.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(urlsafe_b64decode(payload))
        allowed = claims.get("nats", {}).get("sub", {}).get("allow") or []
    except Exception:
        allowed = []
    if f"{prefix}.>" in allowed:
        return {"inbox_prefix": prefix}
    return {}


@define
class _ListenerHandle:
    """One submitted Run's listener: what stopping it and describing it need.

    Kept per Run, not per ModelUnderTest: two submit_test calls on one model each
    start a listener, and stopping Run A must never stop Run B's thread.
    """

    stop_event: threading.Event
    thread: threading.Thread
    stats: dict
    # How long stop() waits for the thread; see LISTENER_STOP_JOIN_SECONDS.
    join_seconds: float

    def stop(self) -> None:
        self.stop_event.set()
        _join_listener(self.thread, self.join_seconds, self.stats)

    def describe(self) -> str:
        connected = self.thread.is_alive() and not self.stats.get("closed")
        return (
            f"connected: {'yes' if connected else 'no'} "
            f"(disconnects {self.stats.get('disconnects', 0)}, "
            f"reconnects {self.stats.get('reconnects', 0)})"
        )


# Run id -> that Run's listener. Filled on the submit path, so a caller holding
# only the Run id (Okareo.wait_for_test_run) can stop the listener cleanly once
# the Run is terminal and report its state on the way. The server does not send
# the listener a close on the queued text route (only the voice executor does),
# so this and the listener's own status poll are the two stops.
_LIVE_LISTENERS: dict[str, _ListenerHandle] = {}
_LIVE_LISTENERS_LOCK = threading.Lock()


def stop_listener_for_run(test_run_id: Union[str, UUID]) -> bool:
    """Stop the custom-model listener answering this Run, if this process has one."""
    with _LIVE_LISTENERS_LOCK:
        handle = _LIVE_LISTENERS.pop(str(test_run_id), None)
    if handle is None:
        return False
    handle.stop()
    return True


def describe_listener_for_run(test_run_id: Union[str, UUID]) -> Optional[str]:
    """This Run's listener state in a few words, or None if this process has none."""
    with _LIVE_LISTENERS_LOCK:
        handle = _LIVE_LISTENERS.get(str(test_run_id))
    return handle.describe() if handle is not None else None


def _listener_label(stats: dict) -> str:
    """`listener <invoke id>`, plus `, run <id>` once the Run exists, so a log with
    several Scenarios in it can be read without matching timestamps."""
    label = f"listener {stats.get('invoke_id', '')}"
    run_id = stats.get("test_run_id")
    return f"{label}, run {run_id}" if run_id else label


def _log(message: str) -> None:
    """One timestamped line to stdout, where the SDK already prints."""
    print(f"[okareo {datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)


def _report_listener_failure(stats: dict, error: Exception) -> None:
    """The listener's one line for the failure that stopped it: a Target's
    failed ``bind_listener`` in its own words, anything else as before."""
    if isinstance(error, ListenerBindError):
        _log(f"{_listener_label(stats)}: {error}; the Run is not started")
    else:
        print(f"An error occurred in the custom model invocation: {str(error)}")


def _report_listener_exit(stats: dict) -> None:
    """The listener's last line: what it answered and how its connection fared."""
    lifetime = time.monotonic() - stats.get("connected_at", time.monotonic())
    _log(
        f"{_listener_label(stats)}: exiting; turns answered "
        f"{stats.get('turns_answered', 0)}, turns failed "
        f"{stats.get('turns_failed', 0)}, disconnects "
        f"{stats.get('disconnects', 0)}, reconnects "
        f"{stats.get('reconnects', 0)}, connection lifetime {lifetime:.0f}s, "
        f"server close received "
        f"{'yes' if stats.get('server_close_received') else 'no'}"
    )


def _join_listener(thread: threading.Thread, seconds: float, stats: dict) -> None:
    """Wait at most ``seconds`` for a listener told to stop; one line if it is
    still running then, since on the submit path the thread is a daemon and
    whatever it had left (a turn, the Target's release, the close) dies with
    the process."""
    thread.join(timeout=seconds)
    if thread.is_alive():
        _log(
            f"{_listener_label(stats)}: still running {seconds:.0f}s after it was "
            "told to stop; no longer waiting for it. A turn in flight, the "
            "Target's release or the close has not finished"
        )


def fetch_test_run(
    client: Client,
    api_key: str,
    test_run_id: Union[str, UUID],
    timeout_seconds: float = TEST_RUN_POLL_TIMEOUT_SECONDS,
) -> TestRunItem:
    """GET one Run with its own request timeout, so a poll can never hang the caller.

    The generated client is built without a timeout (a long ``run_test`` needs
    none), so the timeout goes on this request alone. Not ``Client.with_timeout``:
    that mutates the already-built shared httpx client, which would give
    ``run_test``'s hour-long POST a 30 s read timeout.
    """
    kwargs = get_test_run_v0_test_runs_test_run_id_get._get_kwargs(
        test_run_id=UUID(str(test_run_id)), api_key=api_key
    )
    kwargs["timeout"] = httpx.Timeout(timeout_seconds)
    response = client.get_httpx_client().request(**kwargs)
    return _parse_test_run_response(client, response, test_run_id)


async def fetch_test_run_async(
    client: Client,
    api_key: str,
    test_run_id: Union[str, UUID],
    timeout_seconds: float = TEST_RUN_POLL_TIMEOUT_SECONDS,
) -> TestRunItem:
    """The listener's own copy of fetch_test_run, for use inside its event loop.

    A fresh AsyncClient per call: the generated client's async client binds to
    the first loop that uses it, and this runs on the listener's private loop.
    No thread pool either: at interpreter exit the default executor refuses new
    work, and a watchdog that depended on it could never see the Run end.
    """
    kwargs = get_test_run_v0_test_runs_test_run_id_get._get_kwargs(
        test_run_id=UUID(str(test_run_id)), api_key=api_key
    )
    base_url = client.get_httpx_client().base_url
    async with httpx.AsyncClient(
        base_url=base_url, timeout=httpx.Timeout(timeout_seconds)
    ) as http:
        response = await http.request(**kwargs)
    return _parse_test_run_response(client, response, test_run_id)


def _parse_test_run_response(
    client: Client, response: httpx.Response, test_run_id: Union[str, UUID]
) -> TestRunItem:
    parsed = get_test_run_v0_test_runs_test_run_id_get._build_response(
        client=client, response=response
    ).parsed
    if isinstance(parsed, ErrorResponse):
        raise TestRunError(f"error: {parsed}, {parsed.detail}")
    if not isinstance(parsed, TestRunItem):
        raise TestRunError(
            f"Unexpected response fetching test run {test_run_id}: "
            f"{response.status_code}"
        )
    return parsed


def wait_for_test_run(
    fetch: Callable[[], TestRunItem],
    test_run_id: Union[str, UUID],
    poll_interval: float = 10.0,
    timeout: Optional[float] = None,
    listener_state: Optional[Callable[[], Optional[str]]] = None,
) -> TestRunItem:
    """Poll a submitted Run with short requests until it is FINISHED or FAILED.

    Returns the terminal Run; the caller decides what FAILED means. A poll that
    fails is logged and retried, never fatal on its own. Raises TestRunError only
    when ``timeout`` seconds pass without a terminal status.
    """
    started = time.monotonic()
    last_status = "UNKNOWN"
    long_run_logged = False
    while True:
        poll_started = time.monotonic()
        item: Optional[TestRunItem] = None
        try:
            item = fetch()
        except Exception as e:
            _log(
                f"run {test_run_id}: poll failed ({type(e).__name__}: {e}); "
                f"retrying in {poll_interval:g}s"
            )
        elapsed = time.monotonic() - started
        if item is not None:
            last_status = str(item.status or "UNKNOWN").upper()
            _log(
                f"run {test_run_id}: {last_status} at +{elapsed:.0f}s "
                f"(poll took {time.monotonic() - poll_started:.1f}s)"
            )
            if last_status in TERMINAL_TEST_RUN_STATUSES:
                return item
        if not long_run_logged and elapsed >= LONG_RUN_MARK_SECONDS:
            long_run_logged = True
            described = listener_state() if listener_state else None
            state = f"; listener {described}" if described else ""
            _log(
                f"run {test_run_id}: past {LONG_RUN_MARK_SECONDS:.0f}s and still "
                f"running{state}"
            )
        if timeout is not None and elapsed >= timeout:
            raise TestRunError(
                f"run {test_run_id} did not finish within {timeout:g}s "
                f"(last status {last_status})"
            )
        time.sleep(poll_interval)


class BaseModel:
    type: str
    api_key: Optional[str]

    @abstractmethod
    def params(self) -> dict:
        pass

    def get_sensitive_fields(self) -> list[str]:
        return []


class ModelUnderTest(AsyncProcessorMixin):
    """A class for managing a Model Under Test (MUT) in Okareo.
    Returned by [okareo.register_model()](/docs/reference/python-sdk/okareo#register_model)
    """

    def __init__(
        self,
        client: Client,
        api_key: str,
        mut: ModelUnderTestResponse,
        models: Optional[Dict[str, Any]] = None,
    ):
        self.client = client
        self.api_key = api_key

        self.version = mut.version
        self.mut_id = mut.id
        self.project_id = mut.project_id
        self.name = mut.name
        self.tags = mut.tags
        self.models = models
        self.app_link = mut.app_link
        self.model_key: Optional[str] = None
        # The client-side listener for custom multi-turn Targets, set by
        # _run_test_internal. On the submit path it outlives that call.
        self.custom_model_thread: Any = None
        self.custom_model_thread_stop_event: Any = None
        self._custom_model_listener_stats: dict = {}
        self._custom_model_run_id_holder: dict = {}
        super().__init__(name="OkareoDatapointsProcessor")

    def get_client(self) -> Client:
        return self.client

    def get_api_key(self) -> str:
        return self.api_key

    def add_data_point(
        self,
        input_obj: Union[dict, str, None] = None,
        result_obj: Union[dict, str, None] = None,
        feedback: Union[float, None] = None,
        context_token: Union[str, None] = None,
        error_message: Union[str, None] = None,
        error_code: Union[str, None] = None,
        input_datetime: Union[str, Unset] = UNSET,
        result_datetime: Union[str, Unset] = UNSET,
        project_id: Union[str, None] = None,
        tags: Union[List[str], None] = None,
        test_run_id: Union[None, str] = None,
        group_id: Union[None, str] = None,
    ) -> Union[DatapointResponse, ErrorResponse]:
        body = {
            "tags": tags or [],
            "input": json.dumps(input_obj, default=str),
            "result": json.dumps(result_obj, default=str),
            "context_token": context_token,
            "feedback": feedback,
            "error_message": error_message,
            "error_code": error_code,
            "input_datetime": (
                datetime.now().isoformat()
                if input_datetime == UNSET and input_obj is not None
                else input_datetime
            ),
            "result_datetime": (
                datetime.now().isoformat()
                if result_datetime == UNSET and result_obj is not None
                else result_datetime
            ),
            "project_id": str(self.project_id),
            "mut_id": str(self.mut_id),
        }
        if test_run_id is not None:
            body["test_run_id"] = test_run_id
        if group_id is not None:
            body["group_id"] = group_id
        response = add_datapoint_v0_datapoints_post.sync(
            client=self.client,
            api_key=self.api_key,
            body=DatapointSchema.from_dict(body),
        )
        if not response:
            print("Empty response from API")
        assert response is not None

        return response

    def add_data_point_async(
        self,
        input_obj: Union[dict, str, None] = None,
        result_obj: Union[dict, str, None] = None,
        feedback: Union[float, None] = None,
        context_token: Union[str, None] = None,
        error_message: Union[str, None] = None,
        error_code: Union[str, None] = None,
        input_datetime: Union[str, Unset] = UNSET,
        result_datetime: Union[str, Unset] = UNSET,
        project_id: Union[str, None] = None,
        tags: Union[List[str], None] = None,
        test_run_id: Union[None, str] = None,
        group_id: Union[None, str] = None,
    ) -> bool:
        body = {
            "tags": tags or [],
            "input": json.dumps(input_obj, default=str),
            "result": json.dumps(result_obj, default=str),
            "context_token": context_token,
            "feedback": feedback,
            "error_message": error_message,
            "error_code": error_code,
            "input_datetime": (
                datetime.now().isoformat()
                if input_datetime == UNSET and input_obj is not None
                else input_datetime
            ),
            "result_datetime": (
                datetime.now().isoformat()
                if result_datetime == UNSET and result_obj is not None
                else result_datetime
            ),
            "project_id": str(self.project_id),
            "mut_id": str(self.mut_id),
        }
        if test_run_id is not None:
            body["test_run_id"] = test_run_id
        if group_id is not None:
            body["group_id"] = group_id

        return self.async_call(
            add_datapoint_v0_datapoints_post.sync, DatapointSchema.from_dict(body)
        )

    def _validate_run_test_params(
        self,
        api_key: Optional[str],
        api_keys: Optional[dict],
        test_run_type: TestRunType,
    ) -> dict:
        assert isinstance(self.models, dict)
        model_names = list(self.models.keys())
        run_api_keys = api_keys if api_keys else {model_names[0]: api_key}

        if (
            test_run_type == TestRunType.INFORMATION_RETRIEVAL
            and "custom" not in model_names
        ):
            raise MissingVectorDbError(
                "A retrieval run needs a CustomModel for the vector database."
            )

        if (
            "custom" not in model_names  # custom is a model without a key
            and test_run_type
            != TestRunType.MULTI_TURN  # driver can have 2 keys for driver and target
            and len(model_names) != len(run_api_keys)
        ):
            raise MissingApiKeyError("Number of models and API keys does not match")

        return run_api_keys

    def _has_custom_model(self) -> bool:
        assert isinstance(self.models, dict)
        if any(
            model in self.models.keys()
            for model in [
                "custom_target",
                "custom_target_async",
                "custom",
                "custom_batch",
            ]
        ):
            return True
        return False

    def _has_async_custom_model(self) -> bool:
        assert isinstance(self.models, dict)
        return "custom_target_async" in self.models.keys()

    def _has_custom_batch_model(self) -> bool:
        assert isinstance(self.models, dict)
        return "custom_batch" in list(self.models.keys())

    def _get_scenario_data_points(
        self, scenario_id: Union[str, UUID]
    ) -> List[ScenarioDataPoinResponse]:
        scenario_data_points = (
            get_scenario_set_data_points_v0_scenario_data_points_scenario_id_get.sync(
                client=self.client,
                api_key=self.api_key,
                scenario_id=(
                    UUID(scenario_id) if isinstance(scenario_id, str) else scenario_id
                ),
            )
        )
        scenario_data_points = (
            scenario_data_points if isinstance(scenario_data_points, List) else []
        )
        return scenario_data_points

    def _add_model_invocation_for_scenario(
        self,
        custom_model_return_value: Any,
        model_data: dict,
        scenario_data_point_id: Union[str, UUID],
        test_run_id: Optional[str] = None,
    ) -> None:
        scenario_data_point_id = str(scenario_data_point_id)
        if isinstance(custom_model_return_value, ModelInvocation):
            model_prediction = custom_model_return_value.model_prediction
            model_output_metadata = custom_model_return_value.model_output_metadata
            model_input = custom_model_return_value.model_input
            tool_calls = custom_model_return_value.tool_calls
            error = custom_model_return_value.error
            error_message = error.get("error_message") if error else None
        else:  # assume the preexisting behavior of returning a tuple
            model_prediction, model_output_metadata = custom_model_return_value
            model_input = None
            tool_calls = None
            error = None
            error_message = None

        model_data["model_data"][scenario_data_point_id] = {
            "actual": model_prediction,
            "model_response": model_output_metadata,
            "model_input": model_input,
            "tool_calls": tool_calls,
        }
        if error_message:
            model_data["model_data"][scenario_data_point_id]["error_message"] = {
                "message": error_message
            }
        if test_run_id is not None:
            # add a data point for the invocation
            try:
                # Type checking inputs/predictions.
                # Seems that `add_data_point` interface accepts only str/dict/None,
                # but model_input and model_prediction can also be list.
                assert (
                    isinstance(model_input, str)
                    or isinstance(model_input, dict)
                    or model_input is None
                ), f"Unexpected model_input type: {type(model_input)}"
                assert (
                    isinstance(model_prediction, str)
                    or isinstance(model_prediction, dict)
                    or model_prediction is None
                ), f"Unexpected model_prediction type: {type(model_prediction)}"
                datapoint_response = self.add_data_point(
                    input_obj=model_input,
                    result_obj=model_prediction,
                    project_id=str(self.project_id),
                    test_run_id=test_run_id,
                    error_message=error_message,
                )
                self.validate_response(datapoint_response)
                assert isinstance(datapoint_response, DatapointResponse)
            except Exception as e:
                # Log the error but continue processing other datapoints
                print(
                    f"Failed to add datapoint for scenario_data_point_id {scenario_data_point_id}: {str(e)}. Adding error data point."
                )
                datapoint_response = self.add_data_point(
                    input_obj=model_input,  # type: ignore
                    project_id=str(self.project_id),
                    test_run_id=test_run_id,
                    error_message=str(e),
                )

                self.validate_response(datapoint_response)
                assert isinstance(datapoint_response, DatapointResponse)

    def _get_test_run_payload(
        self,
        scenario_id: Any,
        name: str,
        api_key: Optional[str],
        api_keys: Optional[dict],
        run_api_keys: dict,
        metrics_kwargs: Optional[dict],
        test_run_type: TestRunType,
        calculate_metrics: bool,
        model_data: dict,
        checks: Optional[List[str]],
        simulation_params: Optional[Any],
        driver_id: Optional[str],
        nats_invoke_id: Optional[str],
        tags: Optional[List[str]] = None,
    ) -> TestRunPayloadV2:
        serialized_simulation_params: Any = UNSET
        if simulation_params:
            if hasattr(simulation_params, "to_dict"):
                serialized_simulation_params = simulation_params.to_dict()
            else:
                serialized_simulation_params = simulation_params

        return TestRunPayloadV2(
            mut_id=self.mut_id,
            api_keys=(
                TestRunPayloadV2ApiKeysType0.from_dict(run_api_keys)
                if api_keys or api_key
                else UNSET
            ),
            scenario_id=scenario_id,
            name=name,
            type_=test_run_type,
            calculate_metrics=calculate_metrics,
            metrics_kwargs=TestRunPayloadV2MetricsKwargs.from_dict(
                metrics_kwargs or {}
            ),
            model_results=(
                TestRunPayloadV2ModelResultsType0.from_dict(model_data)
                if self._has_custom_model()
                else UNSET
            ),
            checks=checks if checks else UNSET,
            simulation_params=(
                TestRunPayloadV2SimulationParamsType0.from_dict(
                    serialized_simulation_params
                )
                if serialized_simulation_params is not UNSET
                else UNSET
            ),
            driver_id=(
                UUID(driver_id)
                if isinstance(driver_id, str)
                else (driver_id if driver_id else UNSET)
            ),
            nats_invoke_id=nats_invoke_id if nats_invoke_id else UNSET,
            tags=tags if tags else UNSET,
        )

    async def connect_nats(
        self,
        user_jwt: str,
        seed: str,
        local_nats: str,
        invoke_id: Optional[str] = None,
    ) -> Any:
        nc = None
        if local_nats != "":
            nc = await nats.connect(
                # Use the hostname 'nats' which is the service name in docker-compose
                servers=[local_nats],
                connect_timeout=120,
                allow_reconnect=True,
                max_reconnect_attempts=10,
                reconnect_time_wait=10,
                **self._nats_connection_callbacks(),
            )
        else:
            nkey = from_seed(seed.encode())

            def user_jwt_cb() -> Any:
                return user_jwt.encode()

            def user_sign_cb(nonce: str) -> Any:
                sig = nkey.sign(nonce.encode())
                return b64encode(sig)

            ssl_ctx = ssl.create_default_context()
            ssl_ctx.check_hostname = True
            ssl_ctx.verify_mode = ssl.CERT_REQUIRED
            ngs_url = NGS_URL
            nc = await nats.connect(
                servers=[ngs_url],
                user_jwt_cb=user_jwt_cb,
                signature_cb=user_sign_cb,
                tls=ssl_ctx,
                connect_timeout=30,
                allow_reconnect=True,
                max_reconnect_attempts=5,
                reconnect_time_wait=1,
                **_run_inbox(user_jwt, invoke_id),
                **self._nats_connection_callbacks(),
            )
        return nc

    def _nats_connection_callbacks(self) -> dict:
        """nats-py's connection events, each logged once with the invoke id.

        Without these, a dropped WebSocket is invisible: nats-py reconnects (or
        gives up) in silence and the listener loop keeps spinning. ``stopping``
        is set by the listener right before its own close, so a normal shutdown
        is not reported as a lost connection.
        """
        stats = self._custom_model_listener_stats

        def label() -> str:
            return _listener_label(stats)

        async def disconnected_cb() -> None:
            if stats.get("stopping"):
                return
            stats["disconnects"] = stats.get("disconnects", 0) + 1
            stats["disconnected_at"] = time.monotonic()
            _log(f"{label()}: disconnected from NATS; reconnecting")

        async def reconnected_cb() -> None:
            stats["reconnects"] = stats.get("reconnects", 0) + 1
            gap = time.monotonic() - stats.get("disconnected_at", time.monotonic())
            _log(
                f"{label()}: reconnected to NATS after {gap:.1f}s; any turn the "
                "server sent in that gap failed on the server side"
            )

        async def closed_cb() -> None:
            stats["closed"] = True
            if stats.get("stopping"):
                return
            _log(
                f"{label()}: NATS connection closed for good (reconnect attempts "
                "exhausted); every remaining turn of this run will fail with no "
                "responders"
            )

        async def error_cb(e: Exception) -> None:
            _log(f"{label()}: NATS error: {type(e).__name__}: {e}")

        return {
            "disconnected_cb": disconnected_cb,
            "reconnected_cb": reconnected_cb,
            "closed_cb": closed_cb,
            "error_cb": error_cb,
        }

    async def call_custom_invoker_async(
        self,
        args: Any,
        message_history: Optional[list[dict[str, str]]] = None,
        scenario_input: Optional[Union[str, dict, list]] = None,
        session_id: Optional[str] = None,
        call_type: str = "invoke",
    ) -> Any:
        assert isinstance(self.models, dict)
        if not self.model_key:
            self.model_key = next(
                (
                    k
                    for k in [
                        "custom_target",
                        "custom_target_async",
                        "custom",
                        "custom_batch",
                    ]
                    if k in self.models.keys()
                ),
                None,
            )
        assert self.model_key is not None
        if call_type == "invoke":
            messages = message_history if message_history is not None else args
            invoker = self.models[self.model_key]["model_invoker"]
            sig = inspect.signature(invoker)
            num_positional = sum(
                1
                for param in sig.parameters.values()
                if param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD)
            )
            if num_positional > 1 and scenario_input is not None:
                # new impl; first pos arg is message_history, second is scenario_input
                return await invoker(messages, scenario_input, session_id)
            else:
                # legacy impl; first pos arg is message_history (named args)
                return await invoker(args)
        elif call_type == "start_session":
            if "session_starter" in self.models[self.model_key]:
                message_history if message_history is not None else args
                invoker = self.models[self.model_key]["session_starter"]
                result = await invoker(scenario_input)
                if not isinstance(result, tuple):
                    raise TypeError(
                        "session_starter must return a tuple (context_token, ModelInvocation)"
                    )
                return result
        elif call_type == "end_session":
            if (
                "session_ender" in self.models[self.model_key]
                and session_id is not None
            ):
                return await self.models[self.model_key]["session_ender"](session_id)
        return None

    def call_custom_invoker(
        self,
        args: Any,
        message_history: Optional[list[dict[str, str]]] = None,
        scenario_input: Optional[Union[str, dict, list]] = None,
        session_id: Optional[str] = None,
        call_type: str = "invoke",
    ) -> Any:
        assert isinstance(self.models, dict)
        if self.models.get("custom"):
            return self.models["custom"]["model_invoker"](args)
        elif self.models.get("custom_batch"):
            return self.models["custom_batch"]["model_invoker"](args)
        else:
            if call_type == "invoke":
                messages = message_history if message_history is not None else args
                invoker = self.models["custom_target"]["model_invoker"]
                sig = inspect.signature(invoker)
                num_positional = sum(
                    1
                    for param in sig.parameters.values()
                    if param.kind
                    in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD)
                )
                if num_positional > 1 and scenario_input is not None:
                    # new impl; first pos arg is message_history, second is scenario_input
                    return invoker(messages, scenario_input, session_id)
                else:
                    # legacy impl; first pos arg is message_history (named args)
                    return invoker(args)
            elif call_type == "start_session":
                if "session_starter" in self.models["custom_target"]:
                    message_history if message_history is not None else args
                    invoker = self.models["custom_target"]["session_starter"]
                    result = invoker(scenario_input)
                    if not isinstance(result, tuple):
                        raise TypeError(
                            "session_starter must return a tuple (context_token, ModelInvocation)"
                        )
                    return result
            elif call_type == "end_session":
                if (
                    "session_ender" in self.models["custom_target"]
                    and session_id is not None
                ):
                    return self.models["custom_target"]["session_ender"](session_id)
        return None

    def get_params_from_custom_result(self, result: Any) -> Any:
        if isinstance(result, tuple):
            if len(result) != 2:
                raise TypeError(
                    "start_session must return a tuple (context_token, ModelInvocation)"
                )
            if result[1] is not None and isinstance(result[1], ModelInvocation):
                invocation = result[1].params()
            else:
                invocation = {}
            if result[0] is not None and isinstance(result[0], str):
                # If session_id is provided, add it to the invocation
                invocation["session_id"] = result[0]
            else:
                invocation["session_id"] = None
            return invocation
        if isinstance(result, ModelInvocation):
            result = result.params()
        if (
            isinstance(result, list)
            and len(result) > 0
            and result[0].get("model_invocation")
        ):
            result = [r["model_invocation"].params() for r in result]
        return result

    async def process_single_message(
        self,
        msg: Any,
        nats_connection: Any,
        stop_event: Any,
        stats: Optional[dict] = None,
    ) -> None:
        stats = stats if stats is not None else {}
        try:
            data = json.loads(msg.data.decode())
            if data.get("close"):
                stats["server_close_received"] = True
                since_connect = time.monotonic() - stats.get(
                    "connected_at", time.monotonic()
                )
                _log(
                    f"{_listener_label(stats)}: server sent end-of-run close after "
                    f"{since_connect:.0f}s; stopping"
                )
                await nats_connection.publish(
                    msg.reply, json.dumps({"status": "disconnected"}).encode()
                )
                stop_event.set()
                return
            args = data.get("args", [])
            message_history = data.get("message_history", [])
            scenario_input = data.get("scenario_input", None)
            session_id = data.get("session_id", None)
            call_type = data.get("call_type", "invoke")

            if not self._has_async_custom_model():
                result = self.call_custom_invoker(
                    args, message_history, scenario_input, session_id, call_type
                )
            else:
                result = await self.call_custom_invoker_async(
                    args, message_history, scenario_input, session_id, call_type
                )

            json_encodable_result = self.get_params_from_custom_result(result)
            await nats_connection.publish(
                msg.reply, json.dumps(json_encodable_result).encode()
            )
            stats["turns_answered"] = stats.get("turns_answered", 0) + 1

        except Exception as e:
            stats["turns_failed"] = stats.get("turns_failed", 0) + 1
            error_msg = f"An error occurred in the custom model invocation. {type(e).__name__}: {str(e)}"
            print(error_msg)
            await nats_connection.publish(
                msg.reply, json.dumps({"error": error_msg}).encode()
            )

    async def _internal_run_custom_model_listener(
        self,
        stop_event: Any,
        nats_jwt: str,
        seed: str,
        local_nats: str,
        invoke_id: str,
        ready_event: Optional[threading.Event] = None,
        error_holder: Optional[dict] = None,
        run_id_holder: Optional[dict] = None,
        stats: Optional[dict] = None,
        binding: Optional[ListenerBinding] = None,
    ) -> None:
        """Answer the Run's turns on ``invoke.<invoke_id>`` until ``stop_event``.

        Runs on an event loop of its own, in a thread of its own
        (``_internal_run_custom_model_thread``), and the NATS connection belongs
        to that loop. ``binding`` is set for a Target with a ``bind_listener``
        method (see ``okareo.listener_binding``): the Target is handed the
        connection and the invoke id on that loop, once the subscription is
        flushed and before ``ready_event``, unless the listener was told to stop
        before then; the release it returns runs before the connection closes
        and before this Run's handle is dropped, on failure paths too.
        ``stats["stage"]`` says how far it got, for the readiness barrier's
        message.

        The ``finally`` is the teardown, in the order it must run. It stays in
        this function because each step reads what the setup above made (the
        connection, the turns, the watchdog), possibly half made on a failure.
        """
        nats_connection = None
        # Track active tasks for proper cleanup
        active_tasks: set[asyncio.Task] = set()
        # Per-call, like the other holders, so nothing here depends on state hung
        # on self: this coroutine is also driven directly by tests with a stand-in.
        stats = stats if stats is not None else {}
        stats["invoke_id"] = invoke_id
        stats["stage"] = "connecting"
        # Submit path only: stops the listener once the Run is terminal, in case
        # the server's end-of-run close never arrives.
        run_watchdog: Optional[asyncio.Task] = None

        try:
            # connect_nats is INSIDE the try on purpose. Previously it ran before
            # the try, so a connection/auth failure escaped to the thread runner
            # (which has no except), died silently on threading.excepthook, and the
            # main thread blocked until a server-side timeout. Capturing it here
            # lets the run fail with a clear, attributable error instead.
            nats_connection = await self.connect_nats(
                nats_jwt, seed, local_nats, invoke_id
            )
            stats["connected_at"] = time.monotonic()
            _log(
                f"{_listener_label(stats)}: connected to NATS "
                f"({local_nats or NGS_URL}); subscribing to invoke.{invoke_id}"
            )

            async def message_handler_custom_model(msg: Any) -> None:
                # Create task and track it
                task = asyncio.create_task(
                    self.process_single_message(
                        msg, nats_connection, stop_event, stats=stats
                    )
                )
                active_tasks.add(task)

                # Remove completed tasks from the set to prevent memory leaks
                def task_done_callback(completed_task: asyncio.Task) -> None:
                    active_tasks.discard(completed_task)

                task.add_done_callback(task_done_callback)

            # Create multiple subscribers for better concurrency
            await nats_connection.subscribe(
                f"invoke.{invoke_id}",
                cb=message_handler_custom_model,
            )
            # Force the SUB to reach the server before the run is allowed to start.
            # NATS sends SUB asynchronously, so without this flush the server can
            # publish invoke.{id} before the subscription is registered and see no
            # responder ("Unable to connect to custom model on client.").
            # If flush raises, it propagates to the except below and is captured
            # into error_holder, so a broken connection surfaces as a clear run
            # error rather than a false "ready" signal.
            await nats_connection.flush()
            # Told to stop already (the readiness wait gave up, so no Run will
            # start): the Target is not handed the connection.
            if binding is not None and not stop_event.is_set():
                # A Target that asks for the Run's connection (bind_listener) gets
                # it here. The binding holds the release from the moment the bind
                # returns, so a failure of the flush below still releases. A bind
                # failure is a ListenerBindError, captured below as a connect
                # failure is, so the Run never starts.
                stats["stage"] = "binding"
                await binding.bind(nats_connection, invoke_id)
                # What the Target subscribed reaches the server before the Run.
                await nats_connection.flush()
            stats["stage"] = "listening"
            if ready_event is not None:
                # Subscribed and flushed: safe for the caller to create the run.
                ready_event.set()
            if run_id_holder is not None:
                run_watchdog = asyncio.create_task(
                    self._stop_listener_when_run_ends(run_id_holder, stop_event, stats)
                )
            while not stop_event.is_set():
                await asyncio.sleep(0.1)

        except Exception as e:
            if error_holder is not None:
                error_holder["error"] = e
            _report_listener_failure(stats, e)
        finally:
            # Always release the waiter, even on connect/subscribe failure, so the
            # caller never blocks past the barrier timeout.
            if ready_event is not None:
                ready_event.set()
            # Wait for all active tasks to complete before closing
            if active_tasks:
                await asyncio.gather(*active_tasks, return_exceptions=True)
            if run_watchdog is not None:
                run_watchdog.cancel()
                await asyncio.gather(run_watchdog, return_exceptions=True)
            # The Target lets go of the connection while it is still open.
            if binding is not None:
                await binding.release()
            # Our own close is not a lost connection; see _nats_connection_callbacks.
            stats["stopping"] = True
            if nats_connection is not None:
                await nats_connection.close()
            # Dropped only now, so stop_listener_for_run, which finds the Run by
            # this handle, waits for the release and the close.
            if run_id_holder is not None and run_id_holder.get("test_run_id"):
                with _LIVE_LISTENERS_LOCK:
                    _LIVE_LISTENERS.pop(str(run_id_holder["test_run_id"]), None)
            _report_listener_exit(stats)

    async def _stop_listener_when_run_ends(
        self, run_id_holder: dict, stop_event: Any, stats: Optional[dict] = None
    ) -> None:
        """Submit path: end the listener once the Run is FINISHED or FAILED.

        On the queued text route the server never sends the listener a close (only
        the voice executor does), so the stops are wait_for_test_run and this check.
        The status GET is async on this loop with its own timeout, so a slow poll
        never blocks turn handling.
        """
        label = _listener_label(stats or {})
        while not stop_event.is_set():
            await asyncio.sleep(LISTENER_STATUS_POLL_SECONDS)
            test_run_id = run_id_holder.get("test_run_id")
            if not test_run_id:
                continue
            try:
                item = await asyncio.wait_for(
                    self._fetch_test_run_async(test_run_id),
                    timeout=TEST_RUN_POLL_TIMEOUT_SECONDS + 5,
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                _log(
                    f"{label}: run status check failed ({type(e).__name__}: {e}); "
                    "listener stays up until the next check or wait_for_test_run"
                )
                continue
            status = str(item.status or "").upper()
            if status in TERMINAL_TEST_RUN_STATUSES:
                _log(f"{label}: run {test_run_id} is {status}; stopping listener")
                stop_event.set()

    def _internal_run_custom_model_thread(self, coro: Any) -> Any:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def _internal_start_custom_model_thread(
        self,
        nats_jwt: str,
        seed: str,
        local_nats: str,
        invoke_id: str,
        run_id_holder: Optional[dict] = None,
        daemon: bool = False,
    ) -> tuple:
        custom_model_thread_stop_event = threading.Event()
        stats: dict = {
            "invoke_id": invoke_id,
            "disconnects": 0,
            "reconnects": 0,
            "turns_answered": 0,
            "turns_failed": 0,
        }
        # The connection callbacks and _describe_listener read this copy; the
        # listener itself is handed `stats` directly.
        self._custom_model_listener_stats = stats
        # None for a Target without bind_listener: the listener runs as before.
        binding = self._listener_binding(stats)
        # Only a Target with bind_listener can hold a release, which runs before
        # the close, so only its stop waits for the release's budget too.
        join_seconds = LISTENER_STOP_JOIN_SECONDS + (
            LISTENER_RELEASE_TIMEOUT_SECONDS if binding is not None else 0.0
        )
        # Per-call (never class-level) so parallel runs on separate MUT objects
        # cannot cross signals. The listener sets ready_event once it has
        # subscribed+flushed, and records any connect/subscribe error here.
        custom_model_ready_event = threading.Event()
        custom_model_error_holder: dict = {}
        custom_model_thread = threading.Thread(
            target=self._internal_run_custom_model_thread,
            args=(
                self._internal_run_custom_model_listener(
                    custom_model_thread_stop_event,
                    nats_jwt,
                    seed,
                    local_nats,
                    invoke_id,
                    custom_model_ready_event,
                    custom_model_error_holder,
                    run_id_holder,
                    stats,
                    binding,
                ),
            ),
            # Submit path: a daemon, so a process that already has its result can
            # exit. Once the main thread is gone the interpreter refuses new
            # executor work (which the status poll's DNS lookup needs), so a
            # non-daemon listener with no server close would hold the process
            # open for good. Keep the process alive (wait_for_test_run) until the
            # Run ends; an early exit fails the Run's remaining turns, exactly as
            # run_test's own teardown always has.
            daemon=daemon,
        )
        return (
            custom_model_thread,
            custom_model_thread_stop_event,
            custom_model_ready_event,
            custom_model_error_holder,
            join_seconds,
        )

    def _listener_binding(self, stats: dict) -> Optional[ListenerBinding]:
        """The binding for a custom multiturn Target whose class defines
        ``bind_listener``; None for any other Target.

        The SDK does not keep the Target object: registration keeps its
        ``params()``, whose ``model_invoker`` is the Target's bound ``invoke``,
        so the Target is the object that method is bound to. A Target given as
        a plain dict of functions has none, and is left alone.
        """
        models = self.models if isinstance(self.models, dict) else {}
        for key in ("custom_target_async", "custom_target"):
            entry = models.get(key)
            if isinstance(entry, dict):
                target = getattr(entry.get("model_invoker"), "__self__", None)
                return ListenerBinding.for_target(
                    target,
                    log=lambda message: _log(f"{_listener_label(stats)}: {message}"),
                )
        return None

    def _internal_cleanup_custom_model(
        self,
        custom_model_thread_stop_event: threading.Event,
        custom_model_thread: threading.Thread,
        join_seconds: float = LISTENER_STOP_JOIN_SECONDS,
    ) -> None:
        if custom_model_thread_stop_event:
            custom_model_thread_stop_event.set()  # Signal the thread to stop

        if custom_model_thread:
            # The listener's own wait, chosen when it started; one line if it
            # gives up (_join_listener).
            _join_listener(
                custom_model_thread, join_seconds, self._custom_model_listener_stats
            )

    def _run_test_internal(
        self,
        scenario: Union[ScenarioSetResponse, str, UUID],
        name: str,
        api_key: Optional[str] = None,
        api_keys: Optional[dict] = None,
        metrics_kwargs: Optional[dict] = None,
        test_run_type: TestRunType = TestRunType.MULTI_CLASS_CLASSIFICATION,
        calculate_metrics: bool = True,
        checks: Optional[List[str]] = None,
        run_test_method: Any = None,
        simulation_params: Optional[Any] = None,
        driver_id: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> TestRunItem:
        """Internal method to run a test. This method is used by both run_test and submit_test."""
        self.custom_model_thread = None
        self.custom_model_thread_stop_event = None
        self._custom_model_run_id_holder = {}
        listener_join_seconds = LISTENER_STOP_JOIN_SECONDS
        is_submit = run_test_method == submit_test_v0_test_run_submit_post.sync
        # On the submit path the server keeps sending turns for the whole Run, so
        # the listener has to outlive this call. Set only once the submit succeeded;
        # any failure before that still stops the listener in the finally below.
        keep_listener_running = False

        try:
            assert isinstance(self.models, dict)
            _raw_scenario_id = (
                scenario.scenario_id
                if isinstance(scenario, ScenarioSetResponse)
                else scenario
            )
            assert _raw_scenario_id is not None and not isinstance(
                _raw_scenario_id, Unset
            )
            scenario_id: Union[str, UUID] = _raw_scenario_id
            run_api_keys = self._validate_run_test_params(
                api_key, api_keys, test_run_type
            )

            model_data: dict = {"model_data": {}}
            nats_invoke_id = None
            submit_response: Optional[TestRunItem] = None
            if self._has_custom_model() and test_run_type == TestRunType.MULTI_TURN:
                # concat UUID to mut_id to make nats channel unique while maintaining like to mut
                # allows multiple clients with same target to run in parallel
                nats_invoke_id = f"{self.mut_id}_{str(uuid4())}"
                creds = internal_custom_model_listener_v0_internal_custom_model_listener_get.sync(
                    client=self.client,
                    api_key=self.api_key,
                    mut_id=str(self.mut_id),
                    nats_invoke_id=nats_invoke_id,
                )
                assert isinstance(creds, dict)
                nats_jwt = creds["jwt"]
                seed = creds["seed"]
                local_nats = creds["local_nats"]
                (
                    self.custom_model_thread,
                    self.custom_model_thread_stop_event,
                    custom_model_ready_event,
                    custom_model_error_holder,
                    listener_join_seconds,
                ) = self._internal_start_custom_model_thread(
                    nats_jwt,
                    seed,
                    local_nats,
                    nats_invoke_id,
                    run_id_holder=(
                        self._custom_model_run_id_holder if is_submit else None
                    ),
                    daemon=is_submit,
                )
                self.custom_model_thread.start()
                # Readiness barrier: do not create the run until the listener has
                # actually subscribed (and flushed) to invoke.{id}. Otherwise the
                # server can publish to an unsubscribed channel and the run fails
                # with "Unable to connect to custom model on client." The wait is
                # bounded so a failed/hung connect surfaces as a clear error
                # rather than a silent hang. It covers the NATS connect (30s on
                # NGS, see connect_nats), the subscribe and its flush, and, for a
                # Target with bind_listener, the bind (up to 30s as a coroutine,
                # unbounded as a plain function) and a second flush, so a slow
                # bind can use it up; the listener's stage says which one did.
                # Raising here is safe: self.custom_model_thread is already set,
                # so the finally at the end of this method stops and joins the
                # listener thread.
                ready_timeout = float(
                    os.environ.get("OKAREO_CUSTOM_MODEL_READY_TIMEOUT", "60")
                )
                if not custom_model_ready_event.wait(ready_timeout):
                    raise self._listener_not_ready_error(ready_timeout)
                listener_error = custom_model_error_holder.get("error")
                if isinstance(listener_error, ListenerBindError):
                    raise TestRunError(
                        "Custom model listener could not hand its NATS connection "
                        f"to the Target: {listener_error}"
                    ) from listener_error
                if listener_error is not None:
                    raise TestRunError(
                        "Custom model listener failed to connect to NATS: "
                        f"{type(listener_error).__name__}: {listener_error}"
                    )
            elif self._has_custom_model():
                if run_test_method == submit_test_v0_test_run_submit_post.sync:
                    # call the 'run_test_method' to fetch the test_run_id first
                    submit_response = self._call_run_test_method(
                        run_test_method,
                        scenario_id,
                        name,
                        api_key,
                        api_keys,
                        run_api_keys,
                        metrics_kwargs,
                        test_run_type,
                        calculate_metrics,
                        model_data,
                        checks,
                        simulation_params,
                        driver_id,
                        None,
                        tags,
                    )
                    assert isinstance(submit_response, TestRunItem)
                    test_run_id = submit_response.id
                    # run _custom_exec + _evaluate_internal in a background thread
                    # if/when we make this method fully async, then we should use asyncio.create_task
                    # since this is sync, we use use threading.Thread (which does not require an event loop)
                    thread = threading.Thread(
                        target=self._run_custom_exec_then_evaluate,
                        args=(
                            scenario_id,
                            model_data,
                            test_run_id,
                            name,
                            test_run_type,
                            metrics_kwargs or UNSET,
                            checks or UNSET,
                        ),
                        name=f"submit-testrun-custommodel-{test_run_id}",
                        daemon=False,  # Important: don't use daemon thread to ensure task runs in background
                    )
                    thread.start()
                    # return the submit response immediately, allowing the user to access the test run ID
                    self.validate_response(submit_response)
                    assert isinstance(submit_response, TestRunItem)
                    return submit_response
                else:
                    # run the custom exec synchronously
                    self._custom_exec(scenario_id, model_data, None)

            response: TestRunItem = self._call_run_test_method(
                run_test_method,
                scenario_id,
                name,
                api_key,
                api_keys,
                run_api_keys,
                metrics_kwargs,
                test_run_type,
                calculate_metrics,
                model_data,
                checks,
                simulation_params,
                driver_id,
                nats_invoke_id,
                tags,
            )

            if is_submit and self.custom_model_thread is not None:
                run_id = str(response.id)
                self._custom_model_run_id_holder["test_run_id"] = run_id
                self._custom_model_listener_stats["test_run_id"] = run_id
                with _LIVE_LISTENERS_LOCK:
                    _LIVE_LISTENERS[run_id] = _ListenerHandle(
                        self.custom_model_thread_stop_event,
                        self.custom_model_thread,
                        self._custom_model_listener_stats,
                        listener_join_seconds,
                    )
                keep_listener_running = True
                _log(
                    f"run {run_id}: submitted; listener {nats_invoke_id} stays up "
                    "until wait_for_test_run sees the run end, or its own status "
                    "check does"
                )
            return response
        except UnexpectedStatus as e:
            print(f"Unexpected status {e=}, {e.content=}")
            raise
        finally:
            if not keep_listener_running:
                self._internal_cleanup_custom_model(
                    self.custom_model_thread_stop_event,
                    self.custom_model_thread,
                    listener_join_seconds,
                )

    def _listener_not_ready_error(self, ready_timeout: float) -> TestRunError:
        """Why the listener was not ready within ``ready_timeout``: the
        Target's ``bind_listener`` when the listener was still binding, NATS
        otherwise."""
        if self._custom_model_listener_stats.get("stage") == "binding":
            return TestRunError(
                f"The Target's {LISTENER_BIND_HOOK} did not return within "
                f"{ready_timeout:.0f}s of the listener starting. Aborting before "
                "the run starts. A coroutine bind_listener is cut off after "
                f"{LISTENER_BIND_TIMEOUT_SECONDS:.0f}s; a plain function is not. "
                "Raise OKAREO_CUSTOM_MODEL_READY_TIMEOUT if the bind needs longer."
            )
        return TestRunError(
            "Custom model listener did not subscribe to NATS within "
            f"{ready_timeout:.0f}s. Aborting before the run starts to "
            "avoid a no-responder failure. Check connectivity to NATS "
            "(connect.ngs.global), or raise "
            "OKAREO_CUSTOM_MODEL_READY_TIMEOUT."
        )

    def _call_run_test_method(
        self,
        run_test_method: Any,
        scenario_id: Union[str, UUID],
        name: str,
        api_key: Optional[str],
        api_keys: Optional[dict],
        run_api_keys: dict,
        metrics_kwargs: Optional[dict],
        test_run_type: TestRunType,
        calculate_metrics: bool,
        model_data: dict,
        checks: Optional[List[str]],
        simulation_params: Optional[Any],
        driver_id: Optional[str],
        nats_invoke_id: Optional[str],
        tags: Optional[List[str]] = None,
    ) -> TestRunItem:
        response: TestRunItem = run_test_method(
            client=self.client,
            api_key=self.api_key,
            body=self._get_test_run_payload(
                scenario_id,
                name,
                api_key,
                api_keys,
                run_api_keys,
                metrics_kwargs,
                test_run_type,
                calculate_metrics,
                model_data,
                checks,
                simulation_params,
                driver_id,
                nats_invoke_id,
                tags,
            ),
        )
        if isinstance(response, ErrorResponse):
            error_message = f"error: {response}, {response.detail}"
            print(error_message)
            raise TestRunError(str(response.detail))
        if not response:
            print("Empty response from API")
        assert response is not None
        return response

    def _run_custom_exec_then_evaluate(
        self,
        scenario_id: str,
        model_data: dict,
        test_run_id: str,
        name: str,
        test_run_type: TestRunType,
        metrics_kwargs: Union[dict, Unset] = UNSET,
        checks: Union[List[str], Unset] = UNSET,
    ) -> TestRunItem:
        """Run custom exec, then evaluate once complete"""
        self._custom_exec(scenario_id, model_data, test_run_id)
        # pull datapoint IDs from test_run_id
        print(
            f"Submitting evaluation for test_run_id {test_run_id} after custom model invocations."
        )
        response = self._evaluate_internal(
            self.client,
            self.api_key,
            name=name,
            test_run_type=test_run_type,
            scenario_id=scenario_id,
            metrics_kwargs=metrics_kwargs,
            test_run_id=test_run_id,
            checks=checks,
        )
        self.validate_response(response)
        assert isinstance(response, TestRunItem)
        return response

    def submit_test(
        self,
        scenario: Union[ScenarioSetResponse, str, UUID],
        name: str,
        api_key: Optional[str] = None,
        api_keys: Optional[dict] = None,
        metrics_kwargs: Optional[dict] = None,
        test_run_type: TestRunType = TestRunType.MULTI_CLASS_CLASSIFICATION,
        calculate_metrics: bool = True,
        checks: Optional[List[str]] = None,
        simulation_params: Optional[Any] = None,
        driver_id: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> TestRunItem:
        """Asynchronous server-based version of test-run execution. For CustomModels, model
        invocations are handled client-side in a background thread then evaluated server-side asynchronously.
        For other models, model invocations and evaluation are both handled server-side asynchronously.

        For custom multi-turn Targets (CustomMultiturnTarget, CustomMultiturnTargetAsync) the
        client-side listener thread keeps answering the server's turns after this call returns.
        Call `wait_for_test_run` with the returned id to block until the Run is FINISHED or
        FAILED; it stops the listener cleanly. The listener is a daemon thread, so the process
        must stay alive for the whole Run: exiting early fails the Run's remaining turns.

        Arguments:
            scenario (Union[ScenarioSetResponse, str]): The scenario set or identifier to use for the test run.
            name (str): The name to assign to the test run.
            api_key (Optional[str]): Optional API key for authentication.
            api_keys (Optional[dict]): Optional dictionary of API keys for different services.
            metrics_kwargs (Optional[dict]): Optional dictionary of keyword arguments for metrics calculation.
            test_run_type (TestRunType): The type of test run to execute. Defaults to MULTI_CLASS_CLASSIFICATION.
            calculate_metrics (bool): Whether to calculate metrics after the test run. Defaults to True.
            checks (Optional[List[str]]): Optional list of checks to perform during the test run.
            tags (Optional[List[str]]): Optional tags to set on the created test run. These are
                persisted on the test run itself and can be used with `Okareo.find_test_runs(tags=...)`.

        Returns:
            TestRunItem: The resulting test run item for the submitted test run. The `id` field can be used to retrieve the test run.
        """
        endpoint = submit_test_v0_test_run_submit_post.sync
        return self._run_test_internal(
            scenario,
            name,
            api_key,
            api_keys,
            metrics_kwargs,
            test_run_type,
            calculate_metrics,
            checks,
            endpoint,
            simulation_params,
            driver_id,
            tags,
        )

    def run_test(
        self,
        scenario: Union[ScenarioSetResponse, str, UUID],
        name: str,
        api_key: Optional[str] = None,
        api_keys: Optional[dict] = None,
        metrics_kwargs: Optional[dict] = None,
        test_run_type: TestRunType = TestRunType.MULTI_CLASS_CLASSIFICATION,
        calculate_metrics: bool = True,
        checks: Optional[List[str]] = None,
        simulation_params: Optional[Any] = None,
        driver_id: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> TestRunItem:
        """Server-based version of test-run execution. For CustomModels, model
        invocations are handled client-side then evaluated server-side. For other models,
        model invocations and evaluations handled server-side.

        Arguments:
            scenario (Union[ScenarioSetResponse, str]): The scenario set or identifier to use for the test run.
            name (str): The name to assign to the test run.
            api_key (Optional[str]): Optional API key for authentication.
            api_keys (Optional[dict]): Optional dictionary of API keys for different services.
            metrics_kwargs (Optional[dict]): Optional dictionary of keyword arguments for metrics calculation.
            test_run_type (TestRunType): The type of test run to execute. Defaults to MULTI_CLASS_CLASSIFICATION.
            calculate_metrics (bool): Whether to calculate metrics after the test run. Defaults to True.
            checks (Optional[List[str]]): Optional list of checks to perform during the test run.
            tags (Optional[List[str]]): Optional tags to set on the created test run. These are
                persisted on the test run itself and can be used with `Okareo.find_test_runs(tags=...)`.

        Returns:
            TestRunItem: The resulting test run item for the completed test run.
        """
        try:
            return self._run_test_internal(
                scenario,
                name,
                api_key,
                api_keys,
                metrics_kwargs,
                test_run_type,
                calculate_metrics,
                checks,
                run_test_v0_test_run_post.sync,
                simulation_params,
                driver_id,
                tags,
            )
        except Exception as e:
            raise TestRunError(str(e)) from e

    def _fetch_test_run(
        self,
        test_run_id: Union[str, UUID],
        timeout_seconds: float = TEST_RUN_POLL_TIMEOUT_SECONDS,
    ) -> TestRunItem:
        return fetch_test_run(self.client, self.api_key, test_run_id, timeout_seconds)

    async def _fetch_test_run_async(
        self,
        test_run_id: Union[str, UUID],
        timeout_seconds: float = TEST_RUN_POLL_TIMEOUT_SECONDS,
    ) -> TestRunItem:
        return await fetch_test_run_async(
            self.client, self.api_key, test_run_id, timeout_seconds
        )

    def wait_for_test_run(
        self,
        test_run_id: Union[str, UUID],
        poll_interval: float = 10.0,
        timeout: Optional[float] = None,
    ) -> TestRunItem:
        """Block until a submitted Run is FINISHED, polling with short requests.

        Each poll is one GET with its own timeout; a failed poll is logged and
        retried. Logs every poll, and one line if the Run passes 300 seconds.

        Raises:
            TestRunError: the Run ended FAILED (with the server's failure message),
                or ``timeout`` seconds passed without a terminal status. On a
                timeout the Run may still be going, so its listener is left
                running; call again to keep waiting.
        """
        item = wait_for_test_run(
            lambda: self._fetch_test_run(test_run_id),
            test_run_id,
            poll_interval,
            timeout,
            listener_state=lambda: describe_listener_for_run(test_run_id),
        )
        # Terminal: this Run's listener has nothing left to answer.
        stop_listener_for_run(test_run_id)
        if str(item.status or "").upper() == "FAILED":
            raise TestRunError(item.failure_message or "Test run failed.")
        return item

    def get_test_run(self, test_run_id: Union[str, UUID]) -> TestRunItem:
        """Retrieve a test run by its ID.

        Arguments:
            test_run_id (str): The ID of the test run to retrieve.

        Returns:
            TestRunItem: The test run item corresponding to the provided ID.
        """
        try:
            response = get_test_run_v0_test_runs_test_run_id_get.sync(
                client=self.client,
                api_key=self.api_key,
                test_run_id=(
                    UUID(test_run_id) if isinstance(test_run_id, str) else test_run_id
                ),
            )
            self.validate_response(response)
            assert isinstance(response, TestRunItem)

            return response
        except UnexpectedStatus as e:
            print(e.content)
            raise

    @classmethod
    def validate_response(cls, response: Any) -> None:
        if isinstance(response, ErrorResponse):
            error_message = f"error: {response}, {response.detail}"
            print(error_message)
            raise TypeError(error_message)
        if response is None:
            print("Received no response (None) from the API")
            raise ValueError("No response received")

    def _extract_input_from_scenario_data_point(
        self, scenario_data_point: ScenarioDataPoinResponse
    ) -> Any:
        """helper method to handle different scenario data point formats"""
        scenario_input = scenario_data_point.input_
        return scenario_input

    def _custom_exec(
        self, scenario_id: Any, model_data: Any, test_run_id: Optional[str] = None
    ) -> Any:
        assert isinstance(self.models, dict)

        assert scenario_id
        scenario_data_points = self._get_scenario_data_points(scenario_id)
        datapoint_len = len(scenario_data_points)

        if not self._has_custom_batch_model():
            custom_model_invoker = self.models["custom"]["model_invoker"]
            for scenario_data_point in tqdm(
                scenario_data_points, desc="Invoking CustomModel", unit="datapoint"
            ):
                scenario_input = self._extract_input_from_scenario_data_point(
                    scenario_data_point
                )

                try:
                    custom_model_return_value = custom_model_invoker(scenario_input)
                except Exception as e:
                    # Log the error but continue processing other datapoints
                    print(
                        f"An error occurred while invoking the custom model for scenario_data_point ID {scenario_data_point.id}: {str(e)}"
                    )
                    # Create a ModelInvocation with error details
                    custom_model_return_value = ModelInvocation(
                        model_prediction=None,
                        model_input=scenario_input,
                        tool_calls=None,
                        error={"error_message": str(e)},
                    )
                self._add_model_invocation_for_scenario(
                    custom_model_return_value,
                    model_data,
                    scenario_data_point.id,
                    test_run_id,
                )
        else:
            # batch inputs to the custom model
            custom_model_invoker = self.models["custom_batch"]["model_invoker"]
            batch_size = self.models["custom_batch"]["batch_size"]
            for index in tqdm(
                range(0, datapoint_len, batch_size),
                desc="Invoking CustomModel",
                unit="batch",
            ):
                end_index = min(index + batch_size, datapoint_len)
                scenario_data_points_batch = scenario_data_points[index:end_index]
                scenario_inputs = [
                    {
                        "id": str(sdp.id),
                        "input_value": self._extract_input_from_scenario_data_point(
                            sdp
                        ),
                    }
                    for sdp in scenario_data_points_batch
                ]
                custom_model_return_batch = custom_model_invoker(scenario_inputs)

                for return_dict in custom_model_return_batch:
                    self._add_model_invocation_for_scenario(
                        return_dict["model_invocation"],
                        model_data,
                        return_dict["id"],
                        test_run_id,
                    )

    @classmethod
    def _evaluate_internal(
        cls,
        client: Client,
        api_key: str,
        name: str,
        test_run_type: TestRunType,
        scenario_id: Union[Unset, str, UUID] = UNSET,
        datapoint_ids: Union[Unset, list[str], list[UUID]] = UNSET,
        filter_group_id: Union[Unset, str, UUID] = UNSET,
        tags: Union[Unset, list[str]] = UNSET,
        metrics_kwargs: Union[Dict[str, Any], Unset] = UNSET,
        checks: Union[Unset, list[str]] = UNSET,
        test_run_id: Union[Unset, str, UUID] = UNSET,
    ) -> TestRunItem:
        """Run an 'online' evaluation on already uploaded datapoints.
        Also used to handle 'submit_test' for CustomModel (requires a `test_run_id`$).
        """
        _scenario_id: Union[Unset, UUID, None] = (
            UNSET
            if isinstance(scenario_id, Unset)
            else UUID(scenario_id) if isinstance(scenario_id, str) else scenario_id
        )
        _datapoint_ids: Union[Unset, list[UUID], None] = (
            UNSET
            if isinstance(datapoint_ids, Unset)
            else [UUID(d) if isinstance(d, str) else d for d in datapoint_ids]
        )
        _filter_group_id: Union[Unset, UUID, None] = (
            UNSET
            if isinstance(filter_group_id, Unset)
            else (
                UUID(filter_group_id)
                if isinstance(filter_group_id, str)
                else filter_group_id
            )
        )
        _test_run_id: Union[Unset, UUID, None] = (
            UNSET
            if isinstance(test_run_id, Unset)
            else UUID(test_run_id) if isinstance(test_run_id, str) else test_run_id
        )
        payload = EvaluationPayload(
            metrics_kwargs=EvaluationPayloadMetricsKwargs.from_dict(
                metrics_kwargs or {}
            ),
            name=name,
            type_=test_run_type,
            tags=tags,
            checks=checks,
            scenario_id=_scenario_id,
            datapoint_ids=_datapoint_ids,
            filter_group_id=_filter_group_id,
            test_run_id=_test_run_id,
        )

        response = evaluate_v0_evaluate_post.sync(
            client=client,
            body=payload,
            api_key=api_key,
        )
        cls.validate_response(response)
        assert response is not None and not isinstance(response, ErrorResponse)
        return response


@_attrs_define
class ModelInvocation:
    """
    Model invocation response object returned from a CustomModel.invoke method
    or as an element of a list returned from a CustomBatchModel.invoke_batch method.

    Arguments:
        model_prediction: Prediction from the model to be used when running the evaluation,
            e.g. predicted class from classification model or generated text completion from
            a generative model. This would typically be parsed out of the overall model_output_metadata.
        model_input: All the input sent to the model.
        model_output_metadata: Full model response, including any metadata returned with model's output.
        tool_calls: List of tool calls made during the model invocation, if any.
    """

    model_prediction: Union[dict, list, str, None] = None
    model_input: Union[dict, list, str, None] = None
    model_output_metadata: Union[dict, list, str, None] = None
    tool_calls: Optional[List] = None
    error: Optional[dict] = None

    def params(self) -> dict:
        return {
            "actual": self.model_prediction,
            "model_input": self.model_input,
            "model_result": self.model_output_metadata,
            "tool_calls": self.tool_calls,
            "error": self.error,
        }


@define
class OpenAIModel(BaseModel):
    """
    An OpenAI model definition with prompt template and relevant parameters for an Okareo evaluation.

    Arguments:
        model_id: Model ID to request from OpenAI completion.
            For list of available models, see https://platform.openai.com/docs/models
        temperature: Parameter for controlling the randomness of the model's output.
        system_prompt_template: `System` role prompt template to pass to the model. Uses mustache syntax for variable substitution, e.g. `{scenario_input}`.
        user_prompt_template: `User` role prompt template to pass to the model. Uses mustache syntax for variable substitution, e.g. `{scenario_input}`
        dialog_template: Dialog template in OpenAI message format to pass to the model. Uses mustache syntax for variable substitution.
        tools: List of tools to pass to the model.
    """

    type = "openai"
    model_id: str = field(default="gpt-4o-mini")
    temperature: float = field(default=0)
    system_prompt_template: Optional[str] = None
    user_prompt_template: Optional[str] = None
    dialog_template: Optional[str] = None
    tools: Optional[List] = None

    def params(self) -> dict:
        return {
            "model_id": self.model_id,
            "temperature": self.temperature,
            "system_prompt_template": self.system_prompt_template,
            "user_prompt_template": self.user_prompt_template,
            "dialog_template": self.dialog_template,
            "type": self.type,
            "tools": self.tools,
        }


@define
class GenerationModel(BaseModel):
    """An LLM definition with prompt template and relevant parameters for an Okareo evaluation.

    Arguments:
        model_id: Model ID to request for LLM completion.
        temperature: Parameter for controlling the randomness of the model's output.
        system_prompt_template: `System` role prompt template to pass to the model. Uses mustache syntax for variable substitution, e.g. `{scenario_input}`.
        user_prompt_template: `User` role prompt template to pass to the model. Uses mustache syntax for variable substitution, e.g. `{scenario_input}`
        dialog_template: Dialog template in OpenAI message format to pass to the model. Uses mustache syntax for variable substitution.
        tools: List of tools to pass to the model.
    """

    type = "generation"
    model_id: str = field(default="gpt-4o-mini")
    temperature: float = field(default=0)
    system_prompt_template: Optional[str] = None
    user_prompt_template: Optional[str] = None
    dialog_template: Optional[str] = None
    tools: Optional[List] = None

    def params(self) -> dict:
        return {
            "model_id": self.model_id,
            "temperature": self.temperature,
            "system_prompt_template": self.system_prompt_template,
            "user_prompt_template": self.user_prompt_template,
            "dialog_template": self.dialog_template,
            "type": self.type,
            "tools": self.tools,
        }


@_attrs_define
class CohereModel(BaseModel):
    """
    A Cohere model definition with prompt template and relevant parameters for an Okareo evaluation.

    Arguments:
        model_id: Model ID to request for the Cohere completion.
            For a full list of available models, see https://docs.cohere.com/v2/docs/models
        model_type: Type of application for the Cohere model. Currently, we support 'classify' and 'embed'.
        input_type: Input type for the Cohere embedding model.
            For more details, see https://docs.cohere.com/v2/docs/embeddings#the-input_type-parameter
    """

    type = "cohere"
    model_id: str
    model_type: str
    input_type: Optional[str] = None

    def params(self) -> dict:
        return {
            "model_id": self.model_id,
            "model_type": self.model_type,
            "input_type": self.input_type,
        }


@_attrs_define
class CustomModel(BaseModel):
    """A custom model definition for an Okareo evaluation.
    Requires a valid `invoke` definition that operates on a single input.

    Arguments:
        name: A name for the custom model.
    """

    type = "custom"
    name: str

    @abstractmethod
    def invoke(
        self, input_value: Union[dict, list, str]
    ) -> Union[ModelInvocation, Any]:
        """Method for taking a single scenario input and returning a single model output

        Arguments:
            input_value: Union[dict, list, str] - input to the model.

        Returns:
            Union[ModelInvocation, Any] - model output.
            If the model returns a ModelInvocation, it should contain the model's prediction, input, and metadata.
            If the model returns a tuple, the first element should be the model's prediction and the second element should be the metadata.
        """

    def params(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "model_invoker": self.invoke,
        }


@_attrs_define
class CustomMultiturnTarget(BaseModel):
    """A custom model definition for an Okareo multiturn evaluation.
    Requires a valid `invoke` definition that operates on a single turn of a converstation.

    May define the optional `bind_listener` described on `CustomMultiturnTargetAsync`;
    it may be a plain function here too, and then it is not cut off at 30 s.
    """

    type = "custom_target"
    name: str

    def start_session(
        self, scenario_input: str | None = None
    ) -> tuple[str | None, ModelInvocation | None]:
        """Method for starting a multiturn conversation with a custom model

        Returns:
            - str | None: context token - your app's own id for the conversation it started,
              often called a session ID or conversation ID. Okareo hands it back to `invoke`
              and `end_session`.
            - ModelInvocation | None: model output - the model's response to the session start, if any.
        """
        return None, None

    def end_session(self, session_id: str) -> None:
        """Method for ending a multiturn conversation with a custom model

        Arguments:
            session_id: str - the context token: your app's own id for the conversation to end,
                often called a session ID or conversation ID. It is the one `start_session` returned.
        """

    @abstractmethod
    def invoke(
        self,
        messages: List[dict[str, str]],
        scenario_input: Optional[Union[dict, list, str]] = None,
        session_id: Optional[str] = None,
    ) -> Union[ModelInvocation, Any]:
        """Method for continuing a multiturn conversation with a custom model

        Arguments:
            messages: list - list of messages in the conversation
            scenario_input: Optional[dict | list | str] - scenario input for the conversation
            session_id: Optional[str] - the context token: your app's own id for the conversation,
                often called a session ID or conversation ID. It is the one `start_session` returned,
                if any.

        Returns:
            Union[ModelInvocation, Any] - model output.
            If the model returns a ModelInvocation, it should contain the model's prediction, input, and metadata.
            If the model returns a tuple, the first element should be the model's prediction and the second element should be the metadata.
        """

    def params(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "model_invoker": self.invoke,
            "session_starter": self.start_session,
            "session_ender": self.end_session,
        }


@_attrs_define
class CustomMultiturnTargetAsync(BaseModel):
    """A custom model definition for an Okareo multiturn evaluation that uses asynchronous methods.
    Requires a valid `invoke` definition that operates on a single turn of a converstation.

    Optional: a Target that needs the Run's own NATS connection defines
    `bind_listener(nc, invoke_id)` on its class (the `BindsListener` Protocol in
    `okareo.listener_binding`). A Target without it is answered exactly as before.

    - When: once per Run, after the SDK's listener has subscribed to
      `invoke.<invoke_id>` and before the Run is created. Whatever it subscribes
      on `nc` is flushed to the server before the Run starts.
    - Arguments: `nc`, the listener's nats-py connection (the Run's NATS user,
      allowed only the subjects Okareo grants it), and `invoke_id`, the Run's id
      on NATS.
    - Returns: None when it bound nothing, or a release (a function or a
      coroutine function, no arguments) that lets go of everything it started
      on `nc`. The release runs when the listener stops, on failure paths too,
      before the connection closes; a release that raises, ends cancelled or
      runs past its time is logged, not raised.
    - Failure: if it raises, ends cancelled, or returns something that is not a
      release, the Run is not started and the error says so, caused by the
      Target's own exception. It must leave nothing running when it fails.
    - Time: a coroutine `bind_listener` that takes more than 30 s is cancelled
      and the Run is not started; a coroutine release past 30 s is cancelled and
      logged. The limits apply to coroutines only: a plain function runs on the
      listener's event loop and blocks it, with no limit, until it returns.
    - Event loop: it runs on the listener's event loop, in the listener's own
      thread, as `start_session`, `invoke` and `end_session` do. `nc` belongs to
      that loop: subscribe, publish and start tasks for it there, never from
      another thread or loop. A second Run of the same Target gets its own call,
      loop and connection, so keep per-Run state in the release, not on the Target.
    """

    type = "custom_target_async"
    name: str

    async def start_session(
        self, scenario_input: str | None = None
    ) -> tuple[str | None, ModelInvocation | None]:
        """Method for starting a multiturn conversation with a custom model

        Returns:
            - str | None: context token - your app's own id for the conversation it started,
              often called a session ID or conversation ID. Okareo hands it back to `invoke`
              and `end_session`.
            - ModelInvocation | None: model output - the model's response to the session start, if any.
        """
        return None, None

    async def end_session(self, session_id: str) -> None:
        """Method for ending a multiturn conversation with a custom model

        Arguments:
            session_id: str - the context token: your app's own id for the conversation to end,
                often called a session ID or conversation ID. It is the one `start_session` returned.
        """

    @abstractmethod
    async def invoke(
        self,
        messages: List[dict[str, str]],
        scenario_input: Optional[Union[dict, list, str]] = None,
        session_id: Optional[str] = None,
    ) -> Awaitable[Union[ModelInvocation, Any]]:
        """Method for continuing a multiturn conversation with a custom model

        Arguments:
            messages: list - list of messages in the conversation
            scenario_input: Optional[dict | list | str] - scenario input for the conversation
            session_id: Optional[str] - the context token: your app's own id for the conversation,
                often called a session ID or conversation ID. It is the one `start_session` returned,
                if any.

        Returns:
            Union[ModelInvocation, Any] - model output.
            If the model returns a ModelInvocation, it should contain the model's prediction, input, and metadata.
            If the model returns a tuple, the first element should be the model's prediction and the second element should be the metadata.
        """

    def params(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "model_invoker": self.invoke,
            "session_starter": self.start_session,
            "session_ender": self.end_session,
        }


class VoiceTarget(BaseModel):
    """
    Base class for realtime voice targets in Okareo multiturn simulation.

    Voice targets are used as `Target.target` when calling
    `Okareo.run_simulation(...)`. They execute server-side and follow the same
    API key pattern as other targets (pass keys via `api_keys`).

    Subclasses define provider-specific fields and implement `params()`.
    """

    type = "voice"
    edge_type: str

    @abstractmethod
    def params(self) -> dict:
        pass

    def get_sensitive_fields(self) -> list[str]:
        return []


@_attrs_define
class OpenAIVoiceTarget(VoiceTarget):
    """
    OpenAI Realtime API voice target for Okareo multiturn evaluation.

    Arguments:
        model: Model ID for OpenAI Realtime. Default: "gpt-realtime".
        instructions: System instructions for the voice agent. Default: "Be brief and helpful."
        output_voice: Voice ID for TTS output. Options: "alloy", "echo", "fable", "onyx", "nova", "shimmer".
    """

    edge_type = "openai"
    model: str = field(default="gpt-realtime")
    instructions: str = field(default="Be brief and helpful.")
    output_voice: str = field(default="alloy")

    def params(self) -> dict:
        return {
            "type": self.type,
            "edge_type": self.edge_type,
            "model": self.model,
            "instructions": self.instructions,
            "output_voice": self.output_voice,
        }


@_attrs_define
class DeepgramVoiceTarget(VoiceTarget):
    """
    Deepgram voice target for Okareo multiturn evaluation.

    Arguments:
        model: Model ID for Deepgram. Default: "aura-2".
        instructions: System instructions for the voice agent. Default: "Be brief and helpful."
        output_voice: Voice ID for TTS output. Example: "aura-2-thalia-en".
    """

    edge_type = "deepgram"
    model: str = field(default="aura-2")
    instructions: str = field(default="Be brief and helpful.")
    output_voice: str = field(default="aura-2-thalia-en")

    def params(self) -> dict:
        return {
            "type": self.type,
            "edge_type": self.edge_type,
            "model": self.model,
            "instructions": self.instructions,
            "output_voice": self.output_voice,
        }


@_attrs_define
class TwilioVoiceTarget(VoiceTarget):
    """
    Twilio-backed voice target for Okareo multiturn simulation.

    Arguments:
        account_sid: Twilio Account SID.
        auth_token: Twilio auth token (treated as sensitive).
        from_phone_number: Outbound Twilio phone number.
        to_phone_number: Destination number to dial.
        max_parallel_requests: Optional cap on concurrent calls.
    """

    edge_type = "twilio"
    account_sid: str = field(default="")
    auth_token: str = field(default="")
    from_phone_number: Optional[str] = None
    to_phone_number: Optional[str] = None
    max_parallel_requests: Optional[int] = None

    def params(self) -> dict:
        return {
            "type": self.type,
            "edge_type": self.edge_type,
            "account_sid": self.account_sid,
            "auth_token": self.auth_token,
            "from_phone_number": self.from_phone_number,
            "to_phone_number": self.to_phone_number,
            "max_parallel_requests": self.max_parallel_requests,
        }

    def get_sensitive_fields(self) -> list[str]:
        return ["auth_token"] if self.auth_token else []


@_attrs_define
class PhoneTarget(VoiceTarget):
    """Phone-number-only voice target for multiturn simulation.

    Use this when Okareo should manage telephony details. You provide only the
    destination phone number.

    Arguments:
        phone_number: Destination phone number (E.164 format, e.g. "+15551234567").
        max_parallel_requests: Cap on concurrent calls hitting the target.
    """

    edge_type = "twilio"
    phone_number: str = field()
    max_parallel_requests: Optional[int] = None

    def params(self) -> dict:
        return {
            "type": self.type,
            "edge_type": self.edge_type,
            "account_sid": "",
            "auth_token": "",
            "from_phone_number": None,
            "to_phone_number": self.phone_number,
            "max_parallel_requests": self.max_parallel_requests,
        }


@_attrs_define
class SipTarget(VoiceTarget):
    """Voice target reached over SIP.

    Okareo places a call to ``sip_uri`` and runs a full-duplex voice simulation
    against the agent that answers. Use this to test any voice agent reachable at
    a SIP URI — for example an agent fronted by Daily, Vapi, LiveKit, or a SIP
    trunk.

    Arguments:
        sip_uri: Destination SIP URI, e.g. "sip:agent@your-domain.example.com".
        sip_username: Optional SIP authentication username for the target.
        sip_password: Optional SIP authentication password for the target.
        max_parallel_requests: Cap on concurrent calls hitting the target.
        sip_mode: How the call is placed. Default (unset) routes through
            Okareo's telephony provider. "direct" makes Okareo the SIP client:
            it sends the INVITE and carries the audio itself — no telephony
            provider in the path. Requires a target reachable at a plain
            ``sip:`` URI over UDP with symmetric RTP (modern platforms such as
            LiveKit, Vapi, Daily, and Telnyx qualify).
        sip_from_user: Direct mode only — user part of the From/caller
            identity. Default "okareo".
        sip_codec: Direct mode only — offered codec: "pcmu" (default),
            "pcma", or "opus".
        sip_headers: Direct mode only — extra headers for the INVITE, e.g.
            ``{"X-Customer-Id": "abc"}``.
        stun_server: Direct mode only — STUN server used for NAT discovery,
            as ``"stun:host:port"``. Defaults server-side; not normally set.
        rtp_timeout_s: Direct mode only — seconds without inbound audio
            before the call is failed as one-way media. Defaults server-side.

    Note:
        The direct-mode keys are emitted only when set, so existing targets
        serialize exactly as before. Server-side this maps onto
        ``sip_mode="direct"`` handling in the voice target factory — a
        cross-repo contract: renaming keys here requires a matching server
        change.
    """

    edge_type = "sip"
    sip_uri: str = field()
    sip_username: Optional[str] = None
    sip_password: Optional[str] = None
    max_parallel_requests: Optional[int] = None
    sip_mode: Optional[str] = None
    sip_from_user: Optional[str] = None
    sip_codec: Optional[str] = None
    sip_headers: Optional[dict] = None
    stun_server: Optional[str] = None
    rtp_timeout_s: Optional[float] = None

    def params(self) -> dict:
        base: dict = {
            "type": self.type,
            "edge_type": self.edge_type,
            "sip_uri": self.sip_uri,
            "sip_username": self.sip_username,
            "sip_password": self.sip_password,
            "max_parallel_requests": self.max_parallel_requests,
        }
        # Emitted only when set: the server falls back to its own defaults for
        # absent keys (a present-but-None stun_server would disable STUN).
        optional = {
            "sip_mode": self.sip_mode,
            "sip_from_user": self.sip_from_user,
            "sip_codec": self.sip_codec,
            "sip_headers": self.sip_headers,
            "stun_server": self.stun_server,
            "rtp_timeout_s": self.rtp_timeout_s,
        }
        base.update({k: v for k, v in optional.items() if v is not None})
        return base

    def get_sensitive_fields(self) -> list[str]:
        return ["sip_password"] if self.sip_password else []


@_attrs_define
class VonagePhoneTarget(VoiceTarget):
    """Vonage-backed voice target for Okareo multiturn simulation.

    Sibling of `PhoneTarget` (Twilio) for Okareo's Vonage voice edge
    (``edge_type="vonage"``). Unlike `PhoneTarget`, Vonage credentials are
    caller-supplied (Vonage has no Okareo-managed-telephony mode yet), so this
    target also threads through `application_id`/`private_key` similar to how
    `TwilioVoiceTarget` threads through `account_sid`/`auth_token`. Vonage
    delivers mid-call DTMF out-of-band via RFC 4733 with no media-stream
    teardown.

    Security note — create a **dedicated Vonage Application** for Okareo and
    pass only that application's private key. A Vonage keypair is scoped to a
    single Application (not your whole account), is generated locally so Vonage
    never sees it, and is revocable independently: regenerate the application's
    keypair or delete the application to cut access without touching the rest of
    your account.

    Server contract — ``params()`` emits exactly these keys, consumed by the
    server's Vonage edge factory. **This is a cross-repo contract** —
    changing these keys requires a matching change server-side:
        ``type``, ``edge_type``, ``to_phone_number``, ``from_phone_number``,
        ``application_id``, ``private_key``, ``max_parallel_requests``.

    Recording (on), DTMF delivery (both out-of-band rfc4733 + in-band), and the
    16 kHz media sample rate are fixed server-side defaults — not configurable
    from this target.

    Arguments:
        phone_number: Destination phone number (E.164, e.g. "+15551234567").
            Emitted as ``to_phone_number`` in ``params()``, mirroring
            `PhoneTarget`. Alias for `to_phone_number` — provide either.
        to_phone_number: Same as `phone_number`; takes precedence if both are set.
        from_phone_number: Outbound Vonage phone number.
        application_id: Vonage application ID used to mint the call JWT.
        private_key: Vonage application private key, PEM contents (treated as
            sensitive). Read it from your key file, e.g.
            ``private_key=Path("private.key").read_text()``.
        max_parallel_requests: Cap on concurrent calls hitting the target.
    """

    edge_type = "vonage"
    phone_number: Optional[str] = None
    to_phone_number: Optional[str] = None
    from_phone_number: Optional[str] = None
    application_id: Optional[str] = None
    private_key: Optional[str] = None
    max_parallel_requests: Optional[int] = None

    def __attrs_post_init__(self) -> None:
        if self.to_phone_number is None and self.phone_number is not None:
            self.to_phone_number = self.phone_number
        # Fail fast at construction, like the siblings (PhoneTarget.phone_number,
        # SipTarget.sip_uri). Without a destination the server never validates
        # to_number either, so None would surface late as an opaque Vonage
        # provider error at dial time. Template strings are non-None -> still OK.
        if self.to_phone_number is None:
            raise ValueError(
                "VonagePhoneTarget requires a destination: set phone_number or "
                "to_phone_number (an E.164 number like '+15551234567' or a "
                "template string such as '{scenario_input.phone}')."
            )

    def params(self) -> dict:
        return {
            "type": self.type,
            "edge_type": self.edge_type,
            "to_phone_number": self.to_phone_number,
            "from_phone_number": self.from_phone_number,
            "application_id": self.application_id,
            "private_key": self.private_key,
            "max_parallel_requests": self.max_parallel_requests,
        }

    def get_sensitive_fields(self) -> list[str]:
        sensitive = []
        if self.private_key:
            sensitive.append("private_key")
        return sensitive


@_attrs_define
class TelnyxPhoneTarget(VoiceTarget):
    """Telnyx-backed voice target for Okareo multiturn simulation.

    Sibling of `VonagePhoneTarget` for Okareo's Telnyx voice edge
    (``edge_type="telnyx"``). Like Vonage, Telnyx credentials are caller-supplied
    (no Okareo-managed-telephony mode), but Telnyx authenticates with a single
    static Bearer API key rather than a JWT keypair, plus a ``connection_id``
    (the Call Control Application the outbound call is placed from). Telnyx
    delivers mid-call DTMF out-of-band via RFC 2833 with no media-stream
    teardown.

    Security note — create a **dedicated Telnyx API key** for Okareo (Telnyx
    supports multiple keys per account) so it can be rotated or revoked
    independently without touching the rest of your account.

    Server contract — ``params()`` emits exactly these keys, consumed by the
    server's Telnyx edge factory. **This is a cross-repo contract** — changing
    these keys requires a matching change server-side:
        ``type``, ``edge_type``, ``to_phone_number``, ``from_phone_number``,
        ``telnyx_api_key``, ``connection_id``, ``max_parallel_requests``.

    Recording (on, dual-channel), DTMF delivery (both out-of-band rfc2833 +
    in-band), and the 8 kHz PCMU media format are fixed server-side defaults —
    not configurable from this target.

    Arguments:
        phone_number: Destination phone number (E.164, e.g. "+15551234567").
            Emitted as ``to_phone_number`` in ``params()``, mirroring
            `VonagePhoneTarget`. Alias for `to_phone_number` — provide either.
        to_phone_number: Same as `phone_number`; takes precedence if both are set.
        from_phone_number: Outbound Telnyx phone number.
        telnyx_api_key: Telnyx API v2 key (Bearer; treated as sensitive). Named
            ``telnyx_api_key`` (not ``api_key``) because the server reserves the
            ``api_key`` param for the voice/TTS model key.
        connection_id: Telnyx Call Control Application id the call is placed from.
        max_parallel_requests: Cap on concurrent calls hitting the target.
    """

    edge_type = "telnyx"
    phone_number: Optional[str] = None
    to_phone_number: Optional[str] = None
    from_phone_number: Optional[str] = None
    telnyx_api_key: Optional[str] = None
    connection_id: Optional[str] = None
    max_parallel_requests: Optional[int] = None

    def __attrs_post_init__(self) -> None:
        if self.to_phone_number is None and self.phone_number is not None:
            self.to_phone_number = self.phone_number
        # Fail fast at construction, like the siblings (VonagePhoneTarget,
        # PhoneTarget.phone_number, SipTarget.sip_uri). Without a destination the
        # server never validates to_number either, so None would surface late as
        # an opaque Telnyx provider error at dial time. Template strings are
        # non-None -> still OK.
        if self.to_phone_number is None:
            raise ValueError(
                "TelnyxPhoneTarget requires a destination: set phone_number or "
                "to_phone_number (an E.164 number like '+15551234567' or a "
                "template string such as '{scenario_input.phone}')."
            )

    def params(self) -> dict:
        return {
            "type": self.type,
            "edge_type": self.edge_type,
            "to_phone_number": self.to_phone_number,
            "from_phone_number": self.from_phone_number,
            "telnyx_api_key": self.telnyx_api_key,
            "connection_id": self.connection_id,
            "max_parallel_requests": self.max_parallel_requests,
        }

    def get_sensitive_fields(self) -> list[str]:
        sensitive = []
        if self.telnyx_api_key:
            sensitive.append("telnyx_api_key")
        return sensitive


# Marks a voice target that the agent under test calls, rather than one Okareo
# dials.
RECEIVING_CALL_DIRECTION = "agent_calls_okareo"


@_attrs_define
class ReceivingPhoneTarget(VoiceTarget):
    """Voice target for an agent that *places* calls: the agent calls Okareo.

    Every other voice target tells Okareo how to reach the agent. This one has
    nothing to dial. Pass it to `Okareo.start_outbound_simulation(...)`, which
    assigns an Okareo phone number for the agent to call while the simulation
    is on; a Driver answers each call. `Okareo.run_simulation(...)` cannot run
    it, since there is no call for Okareo to place.

    It needs no phone number and no carrier credentials: Okareo supplies the
    number and the carrier.

    Arguments:
        expected_caller_ids: Phone numbers (E.164) the agent will call *from*.
            When set, a call from any other number is not answered. Leave it
            unset only for a number you are comfortable anyone could reach
            while the simulation is on.
        max_parallel_requests: How many calls may be answered at once on the
            assigned number. Defaults to 1; further calls are refused, not
            queued.
    """

    # A receiving target has nothing to dial, so it sends no edge.
    edge_type = ""
    call_direction = RECEIVING_CALL_DIRECTION
    expected_caller_ids: Optional[List[str]] = None
    max_parallel_requests: Optional[int] = None

    def params(self) -> dict:
        out: dict = {
            "type": self.type,
            "call_direction": self.call_direction,
        }
        if self.expected_caller_ids:
            out["expected_caller_ids"] = list(self.expected_caller_ids)
        if self.max_parallel_requests is not None:
            out["max_parallel_requests"] = self.max_parallel_requests
        return out


@define
class StopConfig:
    """
    Configuration for stopping a multiturn conversation based on a specific check.

    Arguments:
        check_name: Name of the check to use for stopping the conversation.
        stop_on: The check condition to stop the conversation.
            Defaults to `True` (i.e., conversation stops when check evaluates to `True`).
    """

    check_name: str
    stop_on: bool = field(default=True)

    def params(self) -> dict:
        return {"check_name": self.check_name, "stop_on": self.stop_on}


class StreamingStopCondition:
    """A condition that terminates the stream when matched.

    Stop conditions use OR semantics — any single match ends the stream.

    Arguments:
        value: The value to match. Supports:
            - ``"true"`` / ``"false"`` (case-insensitive) for JSON booleans
            - ``"*"`` for presence check (any non-None value)
            - Any other string for exact string comparison
        path: Optional ``response.``-prefixed dot-bracket path into each
            parsed JSON chunk. E.g., ``response.is_finished``.
            When omitted, ``value`` is matched as a raw string against the
            SSE ``data:`` payload before JSON parsing (e.g., ``"[DONE]"``).
    """

    def __init__(self, value: str, path: Optional[str] = None) -> None:
        self.value = value
        self.path = path

    def to_dict(self) -> dict:
        d: dict = {"value": self.value}
        if self.path is not None:
            d["path"] = self.path
        return d


class StreamingSelectCondition:
    """A condition that filters which chunks have their content extracted.

    Select conditions use AND semantics — all conditions must match for a
    chunk's content to be extracted.

    Arguments:
        path: Required ``response.``-prefixed dot-bracket path into each
            parsed JSON chunk. E.g., ``response.role``.
        value: The value to match at that path. Same matching rules as
            :class:`StreamingStopCondition`: ``"true"``/``"false"`` for booleans,
            ``"*"`` for presence, anything else for exact string comparison.
    """

    def __init__(self, path: str, value: str) -> None:
        self.path = path
        self.value = value

    def to_dict(self) -> dict:
        return {"path": self.path, "value": self.value}


class StreamingConfig:
    """Configuration for streaming responses from a custom API endpoint.

    When attached to TurnConfig or SessionConfig, the server can consume SSE
    or NDJSON streams and reassemble the final response text.

    The text extraction path is configured on the parent TurnConfig or
    SessionConfig via `response_message_path`. For streaming responses, set it
    to your chunk shape (for example:
    `response.choices[0].delta.content`).

    Arguments:
        stop: List of StreamingStopCondition rules. The stream ends when any
            stop rule matches (OR semantics). A stop rule without a `path`
            matches as a raw string against each SSE `data:` payload, such as
            `[DONE]`.
        select: List of StreamingSelectCondition rules. All select rules must
            match before chunk content is extracted (AND semantics). If empty,
            content is extracted from every chunk.
    """

    def __init__(
        self,
        stop: Optional[list] = None,
        select: Optional[list] = None,
    ) -> None:
        self.stop = stop
        self.select = select

    def to_dict(self) -> dict:
        d: dict = {}
        if self.stop:
            d["stop"] = [c.to_dict() for c in self.stop]
        if self.select:
            d["select"] = [c.to_dict() for c in self.select]
        return d


class SessionConfig:
    """Configuration for a custom API endpoint that starts a session.

    Arguments:
        url: URL of the endpoint to start the session.
        method: HTTP method to use for the request. Defaults to `POST`.
        headers: Headers to include in the request. Defaults to an empty JSON object.
        body: Body to include in the request. Defaults to an empty JSON object.
        status_code: Expected HTTP status code of the response.
        response_context_token_path: Path to extract the context token from the response:
            your API's own id for the conversation, often called a session ID or conversation ID.
            E.g., `response.id` will use the `id` field of the response JSON object as the context token.
        response_session_id_path: The older name of `response_context_token_path`; still accepted.
    """

    def __init__(
        self,
        url: str,
        method: str = "POST",
        headers: Optional[Union[str, dict]] = None,
        body: Union[str, dict] = "{}",
        status_code: Optional[int] = None,
        response_session_id_path: str = "",
        response_message_path: str = "",
        streaming: Optional[StreamingConfig] = None,
        response_context_token_path: str = "",
    ) -> None:
        self.url = url
        self.method = method
        self.headers = headers or json.dumps({})
        self.body = body
        self.status_code = status_code
        self.response_context_token_path = one_context_token_path(
            response_context_token_path, response_session_id_path
        )
        self.response_message_path = response_message_path
        self.streaming = streaming

    @property
    def response_session_id_path(self) -> str:
        """The older name of `response_context_token_path`."""
        return self.response_context_token_path

    @response_session_id_path.setter
    def response_session_id_path(self, path: str) -> None:
        self.response_context_token_path = path

    def to_dict(self) -> dict:
        d = {
            "url": self.url,
            "method": self.method,
            "headers": self.headers,
            "body": self.body,
            "status_code": self.status_code,
            "response_session_id_path": self.response_context_token_path,
            "response_message_path": self.response_message_path,
        }
        if self.streaming is not None:
            d["streaming"] = self.streaming.to_dict()
        return d


class TurnConfig:
    """Config for a custom API endpoint that continues a session by one turn.

    Arguments:
        url: URL of the endpoint to call for each next turn.
        method: HTTP method to use. Defaults to POST.
        headers: Headers to include in the request. Supports mustache
            substitution using latest_message, message_history, and session_id
            variables. Defaults to an empty JSON object.
        body: Request body. Supports mustache substitution for
            latest_message, message_history, and session_id variables.
            Defaults to an empty JSON object.
        status_code: Expected HTTP status code of the response.
        response_message_path: Path to extract the model message from the
            response JSON (for example,
            response.completion.message.content).
        response_context_token_path: Path to extract the context token from
            the response JSON (for example, response.result.contextId) so the
            same conversation can continue across turns. The context token is
            your API's own id for the conversation, often called a session ID
            or conversation ID.
        response_session_id_path: The older name of
            `response_context_token_path`; still accepted.
        response_tool_calls_path: Path to extract tool calls from the
            response.
    """

    def __init__(
        self,
        url: str,
        method: str = "POST",
        headers: Optional[Union[str, dict]] = None,
        body: Union[str, dict] = "{}",
        status_code: Optional[int] = None,
        response_message_path: str = "",
        response_session_id_path: str = "",
        response_tool_calls_path: str = "",
        streaming: Optional[StreamingConfig] = None,
        response_context_token_path: str = "",
    ) -> None:
        self.url = url
        self.method = method
        self.headers = headers or json.dumps({})
        self.body = body
        self.status_code = status_code
        self.response_message_path = response_message_path
        self.response_context_token_path = one_context_token_path(
            response_context_token_path, response_session_id_path
        )
        self.response_tool_calls_path = (
            response_tool_calls_path  # TODO: populate this once we support on BE
        )
        self.streaming = streaming

    @property
    def response_session_id_path(self) -> str:
        """The older name of `response_context_token_path`."""
        return self.response_context_token_path

    @response_session_id_path.setter
    def response_session_id_path(self, path: str) -> None:
        self.response_context_token_path = path

    def to_dict(self) -> dict:
        d = {
            "url": self.url,
            "method": self.method,
            "headers": self.headers,
            "body": self.body,
            "status_code": self.status_code,
            "response_message_path": self.response_message_path,
            "response_session_id_path": self.response_context_token_path,
            "response_tool_calls_path": self.response_tool_calls_path,
        }
        if self.streaming is not None:
            d["streaming"] = self.streaming.to_dict()
        return d


class EndSessionConfig:
    """Configuration for a custom API endpoint that ends a session.

    Arguments:
        url: URL of the endpoint to start the session.
        method: HTTP method to use for the request. Defaults to `POST`.
        headers: Headers to include in the request. Defaults to an empty JSON object.
        body: Body to include in the request. Defaults to an empty JSON object.
        status_code: Expected HTTP status code of the response.
        response_context_token_path: Path to extract the context token from the response:
            your API's own id for the conversation, often called a session ID or conversation ID.
        response_session_id_path: The older name of `response_context_token_path`; still accepted.
    """

    def __init__(
        self,
        url: str,
        method: str = "POST",
        headers: Optional[Union[str, dict]] = None,
        body: Union[str, dict] = "{}",
        status_code: Optional[int] = None,
        response_session_id_path: str = "",
        response_context_token_path: str = "",
    ) -> None:
        self.url = url
        self.method = method
        self.headers = headers or json.dumps({})
        self.body = body
        self.status_code = status_code
        self.response_context_token_path = one_context_token_path(
            response_context_token_path, response_session_id_path
        )

    @property
    def response_session_id_path(self) -> str:
        """The older name of `response_context_token_path`."""
        return self.response_context_token_path

    @response_session_id_path.setter
    def response_session_id_path(self, path: str) -> None:
        self.response_context_token_path = path

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "method": self.method,
            "headers": self.headers,
            "body": self.body,
            "status_code": self.status_code,
        }


class AuthConfig:
    """Configuration for a custom API endpoint that authenticates a session.

    Arguments:
        url: URL of the endpoint to authenticate.
        method: HTTP method to use for the request. Defaults to `POST`.
        headers: Headers to include in the request. Defaults to an empty JSON object.
        body: Body to include in the request. Defaults to an empty JSON object.
        status_code: Expected HTTP status code of the response.
        response_access_token_path: Path to extract the access token from the response.
    """

    def __init__(
        self,
        url: str,
        method: str = "POST",
        headers: Optional[Union[str, dict]] = None,
        body: Union[str, dict] = "{}",
        status_code: Optional[int] = None,
        response_access_token_path: str = "",
    ) -> None:
        self.url = url
        self.method = method
        self.headers = headers or json.dumps({})
        self.body = body
        self.status_code = status_code
        self.response_access_token_path = response_access_token_path

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "method": self.method,
            "headers": self.headers,
            "body": self.body,
            "status_code": self.status_code,
            "response_access_token_path": self.response_access_token_path,
        }


class CustomEndpointTarget(BaseModel):
    """
    A trio of custom API endpoints for starting a session and continuing a conversation to use in
    Okareo multiturn evaluation.

    Arguments:
        start_session: A valid SessionConfig for starting a session.
        next_turn: A valid TurnConfig for requesting and parsing the next turn of a conversation.
        end_session: A valid EndSessionConfig for ending a session.
        auth: A valid AuthConfig for authenticating a session.
        max_parallel_requests: Maximum number of parallel requests to allow when running the evaluation.
    """

    type = "custom_endpoint"

    def __init__(
        self,
        start_session: Optional[SessionConfig],
        next_turn: TurnConfig,
        end_session: Optional[EndSessionConfig] = None,
        auth: Optional[AuthConfig] = None,
        max_parallel_requests: Optional[int] = None,
    ) -> None:
        self.start_session = start_session
        self.next_turn = next_turn
        self.end_session = end_session
        self.auth = auth
        self.max_parallel_requests = max_parallel_requests

    def params(self) -> dict:
        result = {
            "type": self.type,
            "start_session_params": (
                self.start_session.to_dict() if self.start_session is not None else None
            ),
            "next_message_params": self.next_turn.to_dict(),
            "end_session_params": (
                self.end_session.to_dict() if self.end_session is not None else None
            ),
            "max_parallel_requests": self.max_parallel_requests,
        }
        if self.auth is not None:
            result["auth_params"] = self.auth.to_dict()
        return result


# Okareo picks the model and the temperature of every Driver. Servers released before
# that require a Driver temperature on a new Driver and on a Target saved with a
# MultiTurnDriver; this is the value they used by default. Later servers ignore it.
_DRIVER_TEMPERATURE_OLDER_SERVERS_REQUIRE = 0.8


def _warn_ignored_driver_settings(
    owner: str, passed: Dict[str, Any], stacklevel: int
) -> None:
    """One DeprecationWarning that names the Driver model or temperature arguments a
    caller passed. ``stacklevel`` counts from the function that calls this one."""
    names = [name for name, value in passed.items() if value is not None]
    if not names:
        return
    verb = "is" if len(names) == 1 else "are"
    warnings.warn(
        f"{owner}: {' and '.join(names)} {verb} deprecated and ignored. "
        "Okareo picks the Driver's model and temperature.",
        DeprecationWarning,
        stacklevel=stacklevel + 1,
    )


@_attrs_define
class Driver:
    """Driver configuration used to simulate the caller side of a conversation.

    Registered via `Okareo.create_or_update_driver(...)` and used by
    `Okareo.run_simulation(...)`. Okareo picks the model the Driver runs on and
    its temperature. `model_id` and `temperature` are deprecated: a value passed
    for either is ignored, with a DeprecationWarning.
    """

    name: str
    prompt_template: str = "{scenario_input}"
    model_id: Optional[str] = field(default=None, repr=False, eq=False)
    temperature: Optional[float] = field(default=None, repr=False, eq=False)
    id: Optional[Union[str, UUID]] = None
    time_created: Optional[str] = datetime.now().isoformat()
    project_id: Optional[Union[str, UUID]] = None
    voice: Optional[str] = None
    # The emotion the driver's voice performs: a tone preset such as "angry" or "calm"
    # (GET /v0/driver_profiles lists them), or a "{scenario_input.<column>}" reference.
    voice_tone: Optional[str] = None
    # Speech rate, 0.6 to 1.5 times the voice's own pace. None keeps the voice's default.
    voice_speed: Optional[float] = None
    # Loudness, 0.5 to 2.0 times the voice's own level. None keeps the voice's default.
    voice_volume: Optional[float] = None
    # Alias of voice_tone, accepted for older code.
    voice_profile: Optional[str] = None
    # Driver steps: an ordered list of steps ({"message": ...}, {"dtmf": ...}, {"silence": true},
    # {"end_conversation": ...}, {"prompt": true}) or one "{scenario_input.<column>}" reference
    # resolved per scenario row. The list ends with end_conversation or with a Prompt step
    # ({"prompt": true}), once and last, after at least one other step. Ending in
    # end_conversation, prompt_template is not used and no Driver LLM runs. Ending in a Prompt
    # step, the steps before it play word for word, then prompt_template runs the rest of the
    # conversation; a list from a scenario row may not carry a Prompt step.
    steps: Optional[Union[List[dict], str]] = None

    def __attrs_post_init__(self) -> None:
        _warn_ignored_driver_settings(
            "Driver",
            {"model_id": self.model_id, "temperature": self.temperature},
            stacklevel=3,
        )
        self.model_id = None
        self.temperature = None

    def to_dict(self) -> dict:
        d: dict = {
            "name": self.name,
            "prompt_template": self.prompt_template,
            "time_created": self.time_created,
            "voice": self.voice,
            "voice_tone": self.voice_tone,
            "voice_speed": self.voice_speed,
            "voice_volume": self.voice_volume,
            "voice_profile": self.voice_profile,
        }
        if self.id is not None:
            d["id"] = str(self.id)
        if self.steps is not None:
            d["steps"] = self.steps
        return d

    def _get_driver_fields(
        self, response: Union[DriverModelResponse, VoiceDriverModelResponse]
    ) -> None:
        self.id = response.id
        if response.prompt_template:
            self.prompt_template = response.prompt_template
        if response.time_created:
            self.time_created = response.time_created
        if response.project_id:
            self.project_id = response.project_id
        steps = response.steps
        if isinstance(steps, list):
            # The generated client wraps each step row; hand back plain dicts.
            self.steps = [row.to_dict() for row in steps]
        elif isinstance(steps, str):
            self.steps = steps

    def _get_voice_driver_fields(self, response: VoiceDriverModelResponse) -> None:
        if response.voice:
            self.voice = response.voice
        if isinstance(response.voice_tone, str):
            self.voice_tone = response.voice_tone
        if isinstance(response.voice_speed, float):
            self.voice_speed = response.voice_speed
        if isinstance(response.voice_volume, float):
            self.voice_volume = response.voice_volume

    @classmethod
    def from_response(
        cls, response: Union[DriverModelResponse, VoiceDriverModelResponse]
    ) -> "Driver":
        inst = cls(response.name)
        inst._get_driver_fields(response)
        if isinstance(response, VoiceDriverModelResponse):
            inst._get_voice_driver_fields(response)
        return inst


@_attrs_define
class Target:
    """Named simulation target wrapper.

    Wraps one target implementation (text or voice) so it can be created,
    retrieved, and referenced by name in `Okareo.run_simulation(...)`.
    """

    name: str
    target: Union[
        OpenAIModel,
        CustomMultiturnTarget,
        GenerationModel,
        CustomEndpointTarget,
        CustomMultiturnTargetAsync,
        OpenAIVoiceTarget,
        DeepgramVoiceTarget,
        TwilioVoiceTarget,
        PhoneTarget,
        SipTarget,
        VonagePhoneTarget,
        TelnyxPhoneTarget,
        ReceivingPhoneTarget,
        dict,
    ]
    id: Optional[str] = None

    def to_dict(self) -> dict:
        target_payload = (
            self.target if isinstance(self.target, dict) else self.target.params()
        )
        out: dict = {"name": self.name, "target": target_payload, "id": self.id}

        # Promote any declared sensitive fields to top-level
        if not isinstance(self.target, dict):
            sensitive = self.target.get_sensitive_fields()
            if sensitive:
                out["sensitive_fields"] = sensitive
        return out

    @classmethod
    def from_response(
        cls,
        response: ModelUnderTestResponse | TargetModelResponse,
        target_data: Optional[dict] = None,
    ) -> "Target":
        target: dict | None = None
        if isinstance(response, ModelUnderTestResponse):
            assert (
                target_data is not None
            ), "Target constructed from ModelUnderTestResponse must have target_data"
            target = target_data
        if isinstance(response, TargetModelResponse):
            target = response.target.to_dict()
        assert target is not None
        inst = cls(response.name, target)
        if response.id:
            inst.id = str(response.id)
        return inst


@_attrs_define
class Simulation:
    """Simulation runtime parameters for multiturn test runs.

    Includes turn controls, stop conditions, and optional augmentation settings
    used by `Okareo.run_simulation(...)`.
    """

    stop_check: Union[StopConfig, dict, None] = None
    repeats: Optional[int] = 1
    max_turns: Optional[int] = 5
    first_turn: Optional[str] = "target"
    checks_at_every_turn: Optional[bool] = False
    concurrent_ask_probability: Optional[float] = 0.0
    turn_transition_time: Optional[int] = 1000
    augmentation: Optional[Union[Augmentation, dict[str, Any]]] = None
    # Voice only. How long the caller waits for the agent to start replying, in
    # milliseconds (500-30000). None: the Target's own setting if it has one,
    # else the platform default (10 s).
    silence_timeout_ms: Optional[int] = None
    # Voice only. Hang up once the agent has produced no recognizable speech --
    # hold music, ringing, dead air -- for this long, in milliseconds
    # (10000-600000). The clock starts once the caller's line has finished and
    # restarts whenever the agent says something recognizable. None: the
    # Target's own setting if it has one, else off.
    hold_timeout_ms: Optional[int] = None

    def __attrs_post_init__(self) -> None:
        if isinstance(self.stop_check, dict):
            self.stop_check = StopConfig(**self.stop_check)

    def to_dict(self) -> dict:
        d = {
            "repeats": self.repeats,
            "max_turns": self.max_turns,
            "first_turn": self.first_turn,
            "stop_check": (
                self.stop_check.params()
                if isinstance(self.stop_check, StopConfig)
                else self.stop_check
            ),
            "checks_at_every_turn": self.checks_at_every_turn,
            "concurrent_ask_probability": self.concurrent_ask_probability,
            "turn_transition_time": self.turn_transition_time,
        }
        if self.augmentation:
            d["augmentation"] = (
                self.augmentation.to_dict()
                if isinstance(self.augmentation, Augmentation)
                else self.augmentation
            )
        # Only when set, so a run that leaves them alone keeps the platform's
        # defaults rather than sending an explicit null.
        if self.silence_timeout_ms is not None:
            d["silence_timeout_ms"] = self.silence_timeout_ms
        if self.hold_timeout_ms is not None:
            d["hold_timeout_ms"] = self.hold_timeout_ms
        return d


@_attrs_define
class MultiTurnDriver(BaseModel):
    """
    A driver model for Okareo multiturn evaluation.

    Arguments:
        target: Target model under test to use in the multiturn evaluation.
        stop_check: A valid StopConfig or a dict that can be converted to StopConfig.
        driver_model_id: Deprecated and ignored, with a DeprecationWarning. Okareo picks
            the Driver's model.
        driver_temperature: Deprecated and ignored, with a DeprecationWarning. Okareo
            picks the Driver's temperature.
        repeats: Number of times to run a conversation per scenario row. Defaults to 1.
        max_turns: Maximum number of turns to run in a conversation. Defaults to 5.
        first_turn: Name of model (i.e., "target" or "driver") that should initiate each conversation. Defaults to "target".
        driver_prompt_template: Optional system prompt template to pass to the driver model.
            Uses mustache syntax for variable substitution, e.g. `{input}`.
    """

    type = "driver"
    target: Union[
        OpenAIModel,
        CustomMultiturnTarget,
        CustomMultiturnTargetAsync,
        GenerationModel,
        CustomEndpointTarget,
        OpenAIVoiceTarget,
        DeepgramVoiceTarget,
        TwilioVoiceTarget,
    ]
    stop_check: Union[StopConfig, dict, None] = None
    driver_model_id: Optional[str] = field(default=None, repr=False, eq=False)
    driver_temperature: Optional[float] = field(default=None, repr=False, eq=False)
    repeats: Optional[int] = 1
    max_turns: Optional[int] = 5
    first_turn: Optional[str] = "target"
    driver_prompt_template: Optional[str] = None
    checks_at_every_turn: Optional[bool] = False

    def __attrs_post_init__(self) -> None:
        _warn_ignored_driver_settings(
            "MultiTurnDriver",
            {
                "driver_model_id": self.driver_model_id,
                "driver_temperature": self.driver_temperature,
            },
            stacklevel=3,
        )
        self.driver_model_id = None
        self.driver_temperature = None
        if isinstance(self.stop_check, dict):
            self.stop_check = StopConfig(**self.stop_check)

    def params(self) -> dict:
        target_params = self.target.params()
        deprecated_params = {
            "deprecated_params": {
                "driver_temperature": _DRIVER_TEMPERATURE_OLDER_SERVERS_REQUIRE,
                "driver_prompt_template": self.driver_prompt_template,
                "repeats": self.repeats,
                "max_turns": self.max_turns,
                "first_turn": self.first_turn,
                "stop_check": (
                    self.stop_check.params()
                    if isinstance(self.stop_check, StopConfig)
                    else self.stop_check
                ),
                "checks_at_every_turn": self.checks_at_every_turn,
            }
        }
        # add deprecated params to target
        return {**target_params, **deprecated_params}


@_attrs_define
class CustomBatchModel(BaseModel):
    """A custom batch model definition for an Okareo evaluation.
    Requires a valid `invoke_batch` definition that operates on a single input.
    """

    type = "custom_batch"
    name: str
    batch_size: int = 1

    @abstractmethod
    def invoke_batch(
        self, input_batch: list[dict[str, Union[dict, list, str]]]
    ) -> list[dict[str, Union[ModelInvocation, Any]]]:
        """Method for taking a batch of scenario inputs and returning a corresponding batch of model outputs

        Arguments:
            input_batch: list[dict[str, Union[dict, list, str]]] - batch of inputs to the model. Expects a list of
            dicts of the format `{ 'id': str, 'input_value': Union[dict, list, str] }`.

        Returns:
            List of dicts of format `{ 'id': str, 'model_invocation': Union[ModelInvocation, Any] }`. 'id' must match
            the corresponding input_batch element's 'id'.
        """

    def params(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "batch_size": self.batch_size,
            "model_invoker": self.invoke_batch,
        }
