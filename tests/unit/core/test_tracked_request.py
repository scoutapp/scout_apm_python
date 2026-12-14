# coding=utf-8

import asyncio
import datetime as dt
import logging

import pytest

from scout_apm.core import objtrace
from scout_apm.core.config import scout_config
from scout_apm.core.tracked_request import TrackedRequest
from tests.compat import copy_context, mock
from tests.tools import (
    skip_if_missing_context_vars,
    skip_if_objtrace_is_extension,
    skip_if_objtrace_not_extension,
)


@pytest.fixture(autouse=True)
def clear_sampler():
    """Reset the sampler before each test"""
    TrackedRequest._sampler = None


@pytest.fixture
def reset_config():
    """
    Reset scout configuration after a test
    """
    try:
        yield
    finally:
        # Reset Scout configuration.
        scout_config.reset_all()
        # Clear the sampler
        TrackedRequest._sampler = None


def test_tracked_request_repr(tracked_request):
    assert repr(tracked_request).startswith("<TrackedRequest(")


def test_tracked_request_instance_is_a_singleton():
    tracked_request_1 = TrackedRequest.instance()
    tracked_request_2 = TrackedRequest.instance()
    try:
        assert tracked_request_2 is tracked_request_1
    finally:
        tracked_request_1.finish()
        tracked_request_2.finish()


@skip_if_missing_context_vars
def test_tracked_request_copied_into_new_context(tracked_request):
    ctx = copy_context()

    def generate_new_tracked_request(existing_tracked_request):
        new_tracked_request = TrackedRequest.instance()
        assert existing_tracked_request is new_tracked_request

    ctx.run(generate_new_tracked_request, tracked_request)


def test_is_real_request_default_false(tracked_request):
    assert not tracked_request.is_real_request


def test_tag_request(tracked_request):
    tracked_request.tag("foo", "bar")
    assert tracked_request.tags == {"foo": "bar"}


def test_tag_request_overwrite(tracked_request):
    tracked_request.tag("foo", "bar")
    tracked_request.tag("foo", "baz")

    assert tracked_request.tags == {"foo": "baz"}


def test_span_repr(tracked_request):
    span = tracked_request.start_span(operation="myoperation")
    repr_ = repr(span)
    tracked_request.stop_span()

    assert repr_.startswith("<Span(")
    assert "operation='myoperation'" in repr_


def test_tag_span(tracked_request):
    with tracked_request.span(operation="myoperation") as span:
        span.tag("foo", "bar")

    assert tracked_request.complete_spans[0].tags["foo"] == "bar"


def test_tag_span_overwrite(tracked_request):
    span = tracked_request.start_span(operation="myoperation")
    span.tag("foo", "bar")
    span.tag("foo", "baz")
    tracked_request.stop_span()

    assert tracked_request.complete_spans[0].tags["foo"] == "baz"


def test_start_span_wires_parents(tracked_request):
    span1 = tracked_request.start_span(operation="myoperation")
    span2 = tracked_request.start_span(operation="myoperation2")
    assert span1.parent is None
    assert span2.parent == span1.span_id


def test_sequential_spans_keep_own_durations_and_nesting(tracked_request):
    with tracked_request.span(operation="outer") as outer:
        with tracked_request.span(operation="middle") as middle:
            with tracked_request.span(operation="inner") as inner:
                pass

    assert outer.parent is None
    assert middle.parent == outer.span_id
    assert inner.parent == middle.span_id

    assert outer.start_time <= middle.start_time <= inner.start_time
    assert inner.end_time <= middle.end_time <= outer.end_time

    assert [span.operation for span in tracked_request.complete_spans] == [
        "inner",
        "middle",
        "outer",
    ]
    assert tracked_request.active_spans == []


@pytest.mark.asyncio
async def test_concurrent_spans_keep_own_durations_and_are_siblings(tracked_request):
    tracked_request.is_real_request = True
    controller = tracked_request.start_span(operation="Controller/concurrent")

    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release_first = asyncio.Event()
    release_second = asyncio.Event()

    async def work(operation, started, release):
        with tracked_request.span(operation=operation) as span:
            started.set()
            await release.wait()
        return span

    first_task = asyncio.create_task(work("HTTP/first", first_started, release_first))
    await first_started.wait()
    await asyncio.sleep(0.01)
    second_task = asyncio.create_task(
        work("HTTP/second", second_started, release_second)
    )
    await second_started.wait()

    # Close the first span while the second one is still open.
    release_first.set()
    first_span = await first_task
    await asyncio.sleep(0.05)
    release_second.set()
    second_span = await second_task

    # Each span keeps its own window.
    assert first_span.start_time < second_span.start_time
    assert first_span.end_time < second_span.end_time
    assert first_span.duration() < second_span.duration()

    # Concurrent spans are siblings under the controller, not nested.
    assert first_span.parent == controller.span_id
    assert second_span.parent == controller.span_id

    # Each span is recorded once, in the order it actually finished.
    assert [span.operation for span in tracked_request.complete_spans] == [
        "HTTP/first",
        "HTTP/second",
    ]
    assert tracked_request.active_spans == [controller]

    tracked_request.stop_span()
    assert [span.operation for span in tracked_request.complete_spans] == [
        "HTTP/first",
        "HTTP/second",
        "Controller/concurrent",
    ]
    assert tracked_request.active_spans == []


@skip_if_objtrace_not_extension
def test_tags_allocations_for_spans(tracked_request):
    objtrace.enable()
    span = tracked_request.start_span(operation="myoperation")
    tracked_request.stop_span()
    assert span.tags["allocations"] > 0


@skip_if_objtrace_is_extension
def test_tags_allocations_for_spans_no_objtrace_extension(tracked_request):
    objtrace.enable()
    span = tracked_request.start_span(operation="myoperation")
    tracked_request.stop_span()
    assert "allocations" not in span.tags


def test_start_span_does_not_ignore_children(tracked_request):
    with tracked_request.span(operation="parent"):
        with tracked_request.span(operation="myoperation") as child1:
            with tracked_request.span(operation="myoperation") as child2:
                pass

    assert not child1.ignore
    assert not child1.ignore_children
    assert not child2.ignore
    assert not child2.ignore_children
    assert len(tracked_request.complete_spans) == 3
    assert tracked_request.complete_spans[2].operation == "parent"


def test_start_span_ignores_children(tracked_request):
    tracked_request.start_span(operation="parent", ignore_children=True)
    child1 = tracked_request.start_span(operation="child1")
    assert child1.ignore
    assert child1.ignore_children
    child2 = tracked_request.start_span(operation="child2")
    assert child2.ignore
    assert child2.ignore_children
    tracked_request.stop_span()
    tracked_request.stop_span()
    tracked_request.stop_span()
    assert 1 == len(tracked_request.complete_spans)
    assert "parent" == tracked_request.complete_spans[0].operation


@mock.patch("scout_apm.core.tracked_request.TrackedRequest.MAX_COMPLETE_SPANS", new=1)
def test_start_span_at_max_ignores_span(caplog, tracked_request):
    tracked_request.start_span(operation="parent")
    tracked_request.start_span(operation="child1")
    tracked_request.stop_span()
    child2 = tracked_request.start_span(operation="child2")

    assert child2.ignore
    assert child2.ignore_children
    assert caplog.record_tuples == [
        (
            "scout_apm.core.tracked_request",
            logging.DEBUG,
            "Hit the maximum number of spans, this trace will be incomplete.",
        )
    ]


def test_span_captures_backtrace(tracked_request):
    span = tracked_request.start_span(operation="Sql/Work")
    # Pretend it was started 1 second ago
    span.start_time = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
    tracked_request.stop_span()
    assert "stack" in span.tags


def test_should_capture_backtrace_default_true(tracked_request):
    span = tracked_request.start_span(operation="Something")
    # Trigger 'slow' condition
    span.start_time -= dt.timedelta(seconds=2)

    tracked_request.stop_span()

    stack = span.tags["stack"]
    assert all(set(i.keys()) == {"file", "line", "function"} for i in stack)


def test_should_capture_backtrace_false(tracked_request):
    span = tracked_request.start_span("Something", should_capture_backtrace=False)
    # Trigger 'slow' condition
    span.start_time -= dt.timedelta(seconds=2)

    tracked_request.stop_span()

    assert "stack" not in span.tags


def test_extra_stop_span_is_ignored(tracked_request):
    tracked_request.stop_span()  # does not crash


def test_finish_does_not_capture_memory(tracked_request):
    tracked_request.finish()

    assert "mem_delta" not in tracked_request.tags


def test_finish_does_captures_memory_on_real_requests(tracked_request):
    tracked_request.is_real_request = True
    tracked_request.finish()

    assert "mem_delta" in tracked_request.tags


def test_finish_log_request_info(tracked_request, caplog):
    tracked_request.is_real_request = True
    tracked_request.start_span(operation="Something")
    tracked_request.stop_span()

    assert (
        "scout_apm.core.tracked_request",
        logging.DEBUG,
        "Stopping request: {}".format(tracked_request.request_id),
    ) in caplog.record_tuples

    assert (
        "scout_apm.core.tracked_request",
        logging.DEBUG,
        "Sending request: {}.".format(tracked_request.request_id),
    ) in caplog.record_tuples

    assert (
        "scout_apm.core.tracked_request",
        logging.DEBUG,
        (
            "Request {} ".format(tracked_request.request_id)
            + "start_time={} ".format(tracked_request.start_time)
            + "end_time={} ".format(tracked_request.end_time)
            + "duration={} ".format(
                (tracked_request.end_time - tracked_request.start_time).total_seconds()
            )
            + "active_spans=0 "
            + "complete_spans=1 "
            + "tags=1 "
            + "hit_max=False "
            + "is_real_request=True "
            + "sent=True"
        ),
    ) in caplog.record_tuples


def test_finish_log_request_info_with_logged_payload(
    tracked_request, caplog, reset_config
):
    scout_config.set(log_payload_content=True)
    tracked_request.is_real_request = True
    tracked_request.start_span(operation="Something")
    tracked_request.stop_span()

    # Find the logged message.
    actual_message = None
    for module, level, message in caplog.record_tuples:
        if module == "scout_apm.core.tracked_request" and level == logging.DEBUG:
            if message.startswith(
                "Sending request: {}. Payload: ".format(tracked_request.request_id)
            ):
                actual_message = message
                break
    assert actual_message
    # Verify the counts of the spans and the request id.
    assert actual_message.count("'StartRequest'") == 1
    assert actual_message.count("'FinishRequest'") == 1
    assert actual_message.count("'TagRequest'") == 1
    assert actual_message.count("'StartSpan'") == 1
    assert actual_message.count("'StopSpan'") == 1
    if objtrace.is_extension:
        assert actual_message.count("'TagSpan'") == 3
        total_requests = 8
    else:
        assert actual_message.count("'TagSpan'") == 0
        total_requests = 5
    # Verify each request id in the payload is the tracked request's.
    assert actual_message.count("'request_id'") == total_requests
    # The actual request id is also included in the log message after Sending request:
    assert actual_message.count(tracked_request.request_id) == total_requests + 1


def test_finish_clears_context():
    tracked_request_1 = TrackedRequest.instance()
    tracked_request_1.is_real_request = True
    tracked_request_2 = TrackedRequest.instance()
    try:
        assert tracked_request_2 is tracked_request_1
    finally:
        tracked_request_1.finish()
        tracked_request_2.finish()

    tracked_request_3 = TrackedRequest.instance()
    try:
        assert tracked_request_3 is not tracked_request_2
    finally:
        tracked_request_3.finish()


def test_is_ignored_default_false(tracked_request):
    assert not tracked_request.is_ignored()


def test_is_ignored_mark_true(tracked_request):
    tracked_request.tag("ignore_transaction", True)
    assert tracked_request.is_ignored()


def test_request_only_sent_once(tracked_request, caplog):
    tracked_request.is_real_request = True
    tracked_request.start_span(operation="Something")
    tracked_request.stop_span()

    assert tracked_request.sent

    sent_log = (
        "scout_apm.core.tracked_request",
        logging.DEBUG,
        "Sending request: {}.".format(tracked_request.request_id),
    )
    info_log = (
        "scout_apm.core.tracked_request",
        logging.DEBUG,
        (
            "Request {} ".format(tracked_request.request_id)
            + "start_time={} ".format(tracked_request.start_time)
            + "end_time={} ".format(tracked_request.end_time)
            + "duration={} ".format(
                (tracked_request.end_time - tracked_request.start_time).total_seconds()
            )
            + "active_spans=0 "
            + "complete_spans=1 "
            + "tags=1 "
            + "hit_max=False "
            + "is_real_request=True "
            + "sent=True"
        ),
    )
    assert (
        len([log_tuple for log_tuple in caplog.record_tuples if log_tuple == sent_log])
        == 1
    )
    assert (
        len([log_tuple for log_tuple in caplog.record_tuples if log_tuple == info_log])
        == 1
    )

    # Call finish again.
    tracked_request.finish()
    assert (
        len([log_tuple for log_tuple in caplog.record_tuples if log_tuple == sent_log])
        == 1
    )
    assert (
        len([log_tuple for log_tuple in caplog.record_tuples if log_tuple == info_log])
        == 2
    )


def test_sampler_behavior(tracked_request):
    """Test that sampler is only created when first needed and shared across requests"""
    assert TrackedRequest._sampler is None
    sampler1 = TrackedRequest.get_sampler()

    assert TrackedRequest._sampler is not None

    # Should get the same sampler instance
    sampler2 = TrackedRequest.get_sampler()
    assert sampler1 is sampler2

    # Test that all TrackedRequests share the same sampler
    request1 = TrackedRequest()
    request2 = TrackedRequest()

    sampler1 = request1.get_sampler()
    sampler2 = request2.get_sampler()

    assert sampler1 is sampler2


@pytest.mark.parametrize(
    "operation,is_real,expected_calls",
    [
        ("Controller/test", True, 1),  # Should check sampling
        ("Controller/test", False, 0),  # Shouldn't check sampling if not real
    ],
)
def test_finish_sampling_behavior(tracked_request, operation, is_real, expected_calls):
    """Test that sampling only occurs under the right conditions"""
    mock_sampler = mock.Mock()
    mock_sampler.should_sample.return_value = True
    TrackedRequest._sampler = mock_sampler

    tracked_request.operation = operation
    tracked_request.is_real_request = is_real
    tracked_request.sent = False

    tracked_request.finish()

    assert mock_sampler.should_sample.call_count == expected_calls
