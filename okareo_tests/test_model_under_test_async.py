import logging
import threading
import time
from typing import Any, List, Optional, Set
from unittest import mock
from unittest.mock import Mock

import pytest
from okareo_tests.common import random_string
from pytest_httpx import HTTPXMock

from okareo import Okareo
from okareo.model_under_test import ModelUnderTest

GLOBAL_PROJECT_RESPONSE = [
    {
        "id": "0156f5d7-4ac4-4568-9d44-24750aa08d1a",
        "name": "Global",
        "onboarding_status": "onboarding_status",
        "tags": [],
        "additional_properties": {},
    }
]


@pytest.fixture
def rnd() -> str:
    return random_string(5)


@pytest.fixture
def okareo_client(httpx_mock: HTTPXMock) -> Okareo:
    httpx_mock.add_response(
        json=GLOBAL_PROJECT_RESPONSE,
        status_code=201,
    )
    return Okareo("foo", "http://mocked.com")


def get_mut_fixture(name: Optional[str] = None) -> dict:
    rnd_str = random_string(5)
    return {
        "id": "0156f5d7-4ac4-4568-9d44-24750aa08d1a",
        "project_id": "0156f5d7-4ac4-4568-9d44-24750aa08d1a",
        "version": 1,
        "name": name if name else f"CI-Async-Tests-{rnd_str}",
        "tags": ["ci-testing"],
        "time_created": "foo",
    }


def long_add_data_point(*k: Any, **kw: Any) -> None:
    time.sleep(1)


def test_non_blocking_call(okareo_client: Okareo, httpx_mock: HTTPXMock) -> None:
    fixture = get_mut_fixture()
    httpx_mock.add_response(status_code=201, json=fixture)

    mut = okareo_client.register_model(name=fixture["name"], tags=fixture["tags"])

    start = time.time()
    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=long_add_data_point)
        mut.add_data_point_async(
            feedback=0.1,
            context_token="SOME_CONTEXT_TOKEN",
        )
        # check if call was (almost) instant
        assert time.time() - start < 0.1
        # wait for long_add_data_point to execute
        time.sleep(2)
        assert endpoint.sync.called


def test_flush_leftovers(okareo_client: Okareo, httpx_mock: HTTPXMock) -> None:
    fixture = get_mut_fixture()
    httpx_mock.add_response(status_code=201, json=fixture)

    mut = okareo_client.register_model(name=fixture["name"], tags=fixture["tags"])

    start = time.time()
    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=long_add_data_point)
        mut.add_data_point_async(
            feedback=0.5,
            context_token="SOME_CONTEXT_TOKEN",
        )
        # should wait for long_add_data_point to comlpete
        mut.flush()
        assert time.time() - start > 1
        assert endpoint.sync.called


def test_retry_on_error(okareo_client: Okareo, httpx_mock: HTTPXMock) -> None:
    fixture = get_mut_fixture()
    httpx_mock.add_response(status_code=201, json=fixture)

    mut = okareo_client.register_model(name=fixture["name"], tags=fixture["tags"])

    time.time()
    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=Exception("Test"))
        mut.add_data_point_async(
            feedback=1,
            context_token="SOME_CONTEXT_TOKEN",
        )
        time.sleep(3)
        # there should be up to 5 retries
        assert endpoint.sync.call_count == 5


def test_send_once_above_queue_size_threshold(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    fixture = get_mut_fixture()
    httpx_mock.add_response(status_code=201, json=fixture)

    mut = okareo_client.register_model(name=fixture["name"], tags=fixture["tags"])

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        with mock.patch("okareo.async_utils._DEFAULT_MAX_BATCH_SIZE", return_value=2):
            endpoint.sync = Mock()
            mut.add_data_point_async(
                feedback=0,
                context_token="SOME_CONTEXT_TOKEN",
            )
            assert not endpoint.sync.called
            mut.add_data_point_async(
                feedback=1,
                context_token="SOME_CONTEXT_TOKEN",
            )
            mut.add_data_point_async(
                feedback=2,
                context_token="SOME_CONTEXT_TOKEN",
            )

            assert not endpoint.sync.called


WORKER_NAME = "OkareoDatapointsProcessor"


def started_since(before: Set[threading.Thread]) -> List[threading.Thread]:
    """Threads alive now that were not alive when `before` was taken.

    The same measure as comparing threading.active_count(), without its noise:
    under `pytest -n auto` other tests' daemon threads end at arbitrary moments,
    which moves the count while nothing in this test changed.
    """
    return [thread for thread in threading.enumerate() if thread not in before]


def register(okareo_client: Okareo, httpx_mock: HTTPXMock) -> ModelUnderTest:
    fixture = get_mut_fixture()
    httpx_mock.add_response(status_code=201, json=fixture)
    return okareo_client.register_model(name=fixture["name"], tags=fixture["tags"])


def slow_add_data_point(*k: Any, **kw: Any) -> None:
    time.sleep(0.05)


def test_building_a_model_starts_no_thread(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    before = set(threading.enumerate())
    mut = register(okareo_client, httpx_mock)

    assert mut.worker_thread is None
    assert started_since(before) == []

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock()
        mut.add_data_point_async(feedback=0.1, context_token="SOME_CONTEXT_TOKEN")
        assert [thread.name for thread in started_since(before)] == [WORKER_NAME]
        mut.close()


def test_close_delivers_queued_datapoints_and_stops_the_thread(
    okareo_client: Okareo, httpx_mock: HTTPXMock, capsys: pytest.CaptureFixture
) -> None:
    mut = register(okareo_client, httpx_mock)
    capsys.readouterr()
    before = set(threading.enumerate())

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=slow_add_data_point)
        for feedback in range(3):
            mut.add_data_point_async(
                feedback=feedback, context_token="SOME_CONTEXT_TOKEN"
            )
        mut.close()

    delivered = [call.kwargs["body"].feedback for call in endpoint.sync.call_args_list]
    assert delivered == [0, 1, 2]
    assert mut.worker_thread is not None
    assert not mut.worker_thread.is_alive()
    assert started_since(before) == []
    assert capsys.readouterr().out == ""

    mut.close()  # a second close is a no-op
    assert capsys.readouterr().out == ""


def slower_add_data_point(*k: Any, **kw: Any) -> None:
    time.sleep(0.1)


def test_close_without_a_timeout_waits_for_a_slow_delivery(
    okareo_client: Okareo, httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="okareo.async_utils")
    mut = register(okareo_client, httpx_mock)

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=slower_add_data_point)
        for feedback in range(5):
            mut.add_data_point_async(
                feedback=feedback, context_token="SOME_CONTEXT_TOKEN"
            )
        mut.close()

    delivered = [call.kwargs["body"].feedback for call in endpoint.sync.call_args_list]
    assert delivered == [0, 1, 2, 3, 4]
    assert mut.worker_thread is not None
    assert not mut.worker_thread.is_alive()
    assert [r for r in caplog.records if r.name == "okareo.async_utils"] == []


def test_close_with_a_timeout_stops_waiting_and_logs_the_unsent_count(
    okareo_client: Okareo,
    httpx_mock: HTTPXMock,
    capsys: pytest.CaptureFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="okareo.async_utils")
    mut = register(okareo_client, httpx_mock)
    capsys.readouterr()
    sends: List[float] = []
    second_send_started = threading.Event()
    release = threading.Event()

    def second_send_blocks(*k: Any, **kw: Any) -> None:
        sends.append(kw["body"].feedback)
        if len(sends) == 2:
            second_send_started.set()
            release.wait(5)

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=second_send_blocks)
        for feedback in range(5):
            mut.add_data_point_async(
                feedback=feedback, context_token="SOME_CONTEXT_TOKEN"
            )
        # One datapoint is sent and the worker holds the second, so four are unsent.
        assert second_send_started.wait(5)

        started = time.monotonic()
        mut.close(timeout=0.1)
        waited = time.monotonic() - started

        release.set()
        mut.close()

    assert waited < 1.0
    records = [r for r in caplog.records if r.name == "okareo.async_utils"]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (
            logging.WARNING,
            "close() stopped waiting after 0.1 s; 4 datapoints not yet sent",
        )
    ]
    assert capsys.readouterr().out == ""
    assert sends == [0, 1, 2, 3, 4]


def test_close_without_a_timeout_waits_with_no_limit(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    mut = register(okareo_client, httpx_mock)

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock()
        mut.add_data_point_async(feedback=0.1, context_token="SOME_CONTEXT_TOKEN")
        assert mut.worker_thread is not None
        with mock.patch.object(
            mut.worker_thread, "join", wraps=mut.worker_thread.join
        ) as join:
            mut.close()

    join.assert_called_once_with(None)


def test_close_with_a_timeout_after_everything_is_delivered_logs_nothing(
    okareo_client: Okareo,
    httpx_mock: HTTPXMock,
    capsys: pytest.CaptureFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="okareo.async_utils")
    mut = register(okareo_client, httpx_mock)
    capsys.readouterr()
    delivered = threading.Event()

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=lambda *k, **kw: delivered.set())
        mut.add_data_point_async(feedback=0.1, context_token="SOME_CONTEXT_TOKEN")
        assert delivered.wait(5)
        # The worker counts a send as done only after the send returns.
        time.sleep(0.2)
        mut.close(timeout=0)

    assert [r for r in caplog.records if r.name == "okareo.async_utils"] == []
    assert capsys.readouterr().out == ""


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_close_logs_the_unsent_count_when_the_worker_has_stopped(
    okareo_client: Okareo,
    httpx_mock: HTTPXMock,
    capsys: pytest.CaptureFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="okareo.async_utils")
    mut = register(okareo_client, httpx_mock)
    capsys.readouterr()

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        # Not an Exception, so the send's retries let it end the worker thread.
        endpoint.sync = Mock(side_effect=SystemExit)
        for feedback in range(3):
            mut.add_data_point_async(
                feedback=feedback, context_token="SOME_CONTEXT_TOKEN"
            )
        mut.close()

    assert endpoint.sync.call_count == 1
    records = [r for r in caplog.records if r.name == "okareo.async_utils"]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (
            logging.WARNING,
            "close() found the worker thread stopped; 3 datapoints not yet sent",
        )
    ]
    assert capsys.readouterr().out == ""


@pytest.mark.timeout(10)
def test_close_blames_the_timeout_when_the_last_send_finishes_during_close(
    okareo_client: Okareo,
    httpx_mock: HTTPXMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="okareo.async_utils")
    mut = register(okareo_client, httpx_mock)
    sending = threading.Event()
    release = threading.Event()
    delivered: List[float] = []

    def held_send(*k: Any, **kw: Any) -> None:
        sending.set()
        release.wait(5)
        delivered.append(kw["body"].feedback)

    real_unsent_count = mut._unsent_count
    counted: List[int] = []

    def count_then_let_the_worker_finish() -> int:
        # The count is taken while the send is held. The worker then finishes
        # before close() can look at the thread again.
        count = real_unsent_count()
        counted.append(count)
        release.set()
        assert mut.worker_thread is not None
        mut.worker_thread.join(5)
        return count

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint, mock.patch.object(
        mut, "_unsent_count", side_effect=count_then_let_the_worker_finish
    ):
        endpoint.sync = Mock(side_effect=held_send)
        mut.add_data_point_async(feedback=0.1, context_token="SOME_CONTEXT_TOKEN")
        assert sending.wait(5)
        mut.close(timeout=0.1)

    assert counted == [1]
    assert delivered == [0.1]
    assert mut.worker_thread is not None
    assert not mut.worker_thread.is_alive()
    records = [r for r in caplog.records if r.name == "okareo.async_utils"]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (
            logging.WARNING,
            "close() stopped waiting after 0.1 s; 1 datapoints not yet sent",
        )
    ]


def test_with_block_closes_the_model(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=slow_add_data_point)
        with register(okareo_client, httpx_mock) as mut:
            mut.add_data_point_async(feedback=0.1, context_token="SOME_CONTEXT_TOKEN")

    assert endpoint.sync.call_count == 1
    assert mut.worker_thread is not None
    assert not mut.worker_thread.is_alive()


def test_with_block_closes_the_model_when_the_body_raises(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=slow_add_data_point)
        with pytest.raises(RuntimeError, match="boom"):
            with register(okareo_client, httpx_mock) as mut:
                mut.add_data_point_async(
                    feedback=0.1, context_token="SOME_CONTEXT_TOKEN"
                )
                raise RuntimeError("boom")

    assert endpoint.sync.call_count == 1
    assert mut.worker_thread is not None
    assert not mut.worker_thread.is_alive()


def test_close_without_a_thread_is_safe_and_refuses_later_datapoints(
    okareo_client: Okareo, httpx_mock: HTTPXMock, capsys: pytest.CaptureFixture
) -> None:
    mut = register(okareo_client, httpx_mock)
    capsys.readouterr()

    mut.close()
    mut.close()

    assert mut.worker_thread is None
    assert capsys.readouterr().out == ""
    # Closed means closed: nothing is queued and no thread starts.
    assert (
        mut.add_data_point_async(feedback=0.1, context_token="SOME_CONTEXT_TOKEN")
        is False
    )
    assert mut.worker_thread is None
    assert len(mut.queue) == 0


def test_a_failed_thread_start_leaves_the_model_usable(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    mut = register(okareo_client, httpx_mock)
    real_start = threading.Thread.start
    refused: List[threading.Thread] = []

    def refuse_the_first_worker(self: threading.Thread) -> None:
        if self.name == WORKER_NAME and not refused:
            refused.append(self)
            raise RuntimeError("can't start new thread")
        real_start(self)

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint, mock.patch.object(
        threading.Thread, "start", refuse_the_first_worker
    ):
        endpoint.sync = Mock()
        with pytest.raises(RuntimeError, match="can't start new thread"):
            mut.add_data_point_async(feedback=1, context_token="SOME_CONTEXT_TOKEN")
        assert mut.add_data_point_async(feedback=2, context_token="SOME_CONTEXT_TOKEN")
        mut.close()

    delivered = [call.kwargs["body"].feedback for call in endpoint.sync.call_args_list]
    assert delivered == [2]
    assert mut.worker_thread is not None
    assert not mut.worker_thread.is_alive()


def test_flush_still_delivers_and_prints(
    okareo_client: Okareo, httpx_mock: HTTPXMock, capsys: pytest.CaptureFixture
) -> None:
    mut = register(okareo_client, httpx_mock)
    capsys.readouterr()

    with mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=slow_add_data_point)
        mut.add_data_point_async(feedback=0.1, context_token="SOME_CONTEXT_TOKEN")
        mut.flush()

    assert endpoint.sync.call_count == 1
    assert mut.worker_thread is not None
    assert not mut.worker_thread.is_alive()
    assert capsys.readouterr().out == "Shutting down\n"


def test_flush_without_a_thread_still_prints(
    okareo_client: Okareo, httpx_mock: HTTPXMock, capsys: pytest.CaptureFixture
) -> None:
    mut = register(okareo_client, httpx_mock)
    capsys.readouterr()

    mut.flush()

    assert mut.worker_thread is None
    assert capsys.readouterr().out == "Shutting down\n"


def queue_after_barrier(
    mut: ModelUnderTest, barrier: threading.Barrier, feedback: int
) -> None:
    barrier.wait()
    mut.add_data_point_async(feedback=feedback, context_token="SOME_CONTEXT_TOKEN")


class SlowWorkerThread(threading.Thread):
    """A Thread that takes 10 ms to build the datapoint worker.

    The pause lets every racing caller reach the "is there a worker?" check before
    the first worker exists, so a check made outside the lock starts several.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if kwargs.get("name") == WORKER_NAME:
            time.sleep(0.01)
        super().__init__(*args, **kwargs)


def test_concurrent_first_calls_start_one_worker(
    okareo_client: Okareo, httpx_mock: HTTPXMock
) -> None:
    callers = 8
    for _ in range(20):
        mut = register(okareo_client, httpx_mock)
        before = set(threading.enumerate())
        barrier = threading.Barrier(callers)

        with mock.patch(
            "okareo.model_under_test.add_datapoint_v0_datapoints_post"
        ) as endpoint, mock.patch(
            "okareo.async_utils.threading.Thread", SlowWorkerThread
        ):
            endpoint.sync = Mock()
            threads = [
                threading.Thread(
                    target=queue_after_barrier, args=(mut, barrier, feedback)
                )
                for feedback in range(callers)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            workers = [t for t in started_since(before) if t.name == WORKER_NAME]
            assert workers == [mut.worker_thread]
            mut.close()

        assert endpoint.sync.call_count == callers


def test_a_full_queue_logs_instead_of_printing(
    okareo_client: Okareo,
    httpx_mock: HTTPXMock,
    capsys: pytest.CaptureFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="okareo.async_utils")
    sending = threading.Event()
    release = threading.Event()

    def blocked_send(*k: Any, **kw: Any) -> None:
        sending.set()
        release.wait(5)

    with mock.patch("okareo.async_utils._DEFAULT_MAX_QUEUE_SIZE", 2), mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        mut = register(okareo_client, httpx_mock)
        capsys.readouterr()
        endpoint.sync = Mock(side_effect=blocked_send)
        mut.add_data_point_async(feedback=0, context_token="SOME_CONTEXT_TOKEN")
        assert sending.wait(5)  # the worker is holding the first datapoint
        for feedback in (1, 2, 3):  # the third finds the queue full
            mut.add_data_point_async(
                feedback=feedback, context_token="SOME_CONTEXT_TOKEN"
            )
        release.set()
        mut.close()

    assert capsys.readouterr().out == ""
    records = [r for r in caplog.records if r.name == "okareo.async_utils"]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (logging.WARNING, "Queue is full, data points might get dropped.")
    ]


@pytest.mark.timeout(10)
def test_a_log_handler_can_queue_a_datapoint_from_the_full_queue_warning(
    okareo_client: Okareo,
    httpx_mock: HTTPXMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="okareo.async_utils")
    sending = threading.Event()
    release = threading.Event()
    queued_from_handler: List[bool] = []

    def blocked_send(*k: Any, **kw: Any) -> None:
        sending.set()
        release.wait(5)

    class QueueOnFullWarning(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.getMessage().startswith("Queue is full"):
                queued_from_handler.append(
                    mut.add_data_point_async(
                        feedback=99, context_token="SOME_CONTEXT_TOKEN"
                    )
                )

    handler = QueueOnFullWarning()
    async_utils_logger = logging.getLogger("okareo.async_utils")
    async_utils_logger.addHandler(handler)
    try:
        with mock.patch("okareo.async_utils._DEFAULT_MAX_QUEUE_SIZE", 2), mock.patch(
            "okareo.model_under_test.add_datapoint_v0_datapoints_post"
        ) as endpoint:
            mut = register(okareo_client, httpx_mock)
            endpoint.sync = Mock(side_effect=blocked_send)
            mut.add_data_point_async(feedback=0, context_token="SOME_CONTEXT_TOKEN")
            assert sending.wait(5)  # the worker is holding the first datapoint
            for feedback in (1, 2, 3):  # the third finds the queue full
                mut.add_data_point_async(
                    feedback=feedback, context_token="SOME_CONTEXT_TOKEN"
                )
            release.set()
            mut.close()
    finally:
        async_utils_logger.removeHandler(handler)

    assert queued_from_handler == [True]


def test_a_failing_send_logs_instead_of_printing(
    okareo_client: Okareo,
    httpx_mock: HTTPXMock,
    capsys: pytest.CaptureFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="okareo.async_utils")
    mut = register(okareo_client, httpx_mock)
    capsys.readouterr()

    with mock.patch("okareo.async_utils._DEFAULT_ASYNC_CALL_RETRIES", 2), mock.patch(
        "okareo.model_under_test.add_datapoint_v0_datapoints_post"
    ) as endpoint:
        endpoint.sync = Mock(side_effect=Exception("Test"))
        mut.add_data_point_async(feedback=0.1, context_token="SOME_CONTEXT_TOKEN")
        mut.close()

    assert endpoint.sync.call_count == 2
    assert capsys.readouterr().out == ""
    records = [r for r in caplog.records if r.name == "okareo.async_utils"]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (logging.WARNING, "Error performing async call (attempt 1 of 2)"),
        (logging.WARNING, "Error performing async call (attempt 2 of 2)"),
    ]
    assert all(r.exc_info and str(r.exc_info[1]) == "Test" for r in records)
