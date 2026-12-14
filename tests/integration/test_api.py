# coding=utf-8

import asyncio
import threading

import pytest

from scout_apm.api import BackgroundTransaction, WebTransaction, instrument
from scout_apm.core.tracked_request import TrackedRequest
from tests.tools import (
    skip_if_context_decorator_wraps_coroutines,
    skip_unless_context_decorator_wraps_coroutines,
)


@pytest.mark.asyncio
async def test_instrument_decorator_async(tracked_request):
    @instrument.async_("Foo")
    async def foo():
        pass

    @instrument.async_("Bar")
    async def example():
        await foo()

    await example()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 2
    assert tracked_request.complete_spans[0].operation == "Custom/Foo"
    assert tracked_request.complete_spans[1].operation == "Custom/Bar"


def test_instrument_decorator_async_for_sync_function(tracked_request):
    @instrument.async_("Bar")
    def example():
        pass

    with pytest.warns(RuntimeWarning):
        example()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 0


@skip_if_context_decorator_wraps_coroutines
@pytest.mark.asyncio
async def test_instrument_decorator_async_misconfigured(tracked_request):
    """
    Test case where .async_ isn't used from parent instrument.
    Only misbehaves on Python < 3.15.
    """

    @instrument.async_("Foo")
    async def foo():
        pass

    @instrument("Bar")
    async def example():
        await foo()

    await example()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 1
    assert tracked_request.complete_spans[0].operation == "Custom/Bar"


@skip_unless_context_decorator_wraps_coroutines
@pytest.mark.asyncio
async def test_instrument_decorator_async_without_async_(tracked_request):
    """On Python 3.15+, instrument works on async functions without .async_"""

    @instrument.async_("Foo")
    async def foo():
        pass

    @instrument("Bar")
    async def example():
        await foo()

    await example()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 2
    assert tracked_request.complete_spans[0].operation == "Custom/Foo"
    assert tracked_request.complete_spans[1].operation == "Custom/Bar"


@pytest.mark.asyncio
async def test_instrument_decorator_async_classmethod(tracked_request):
    class Example(object):
        @classmethod
        @instrument.async_("Test Decorator")
        async def method(cls):
            pass

    await Example.method()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 1
    assert tracked_request.complete_spans[0].operation == "Custom/Test Decorator"


@pytest.mark.asyncio
async def test_instrument_decorator_async_staticmethod(tracked_request):
    class Example(object):
        @staticmethod
        @instrument.async_("Test Decorator")
        async def method():
            pass

    await Example.method()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 1
    assert tracked_request.complete_spans[0].operation == "Custom/Test Decorator"


@pytest.mark.asyncio
async def test_instrument_decorator_async_return_awaitable(tracked_request):
    @instrument.async_("Foo")
    async def foo():
        pass

    @instrument.async_("Bar")
    def return_awaitable():
        return foo()

    await return_awaitable()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 2
    assert tracked_request.complete_spans[0].operation == "Custom/Foo"
    assert tracked_request.complete_spans[1].operation == "Custom/Bar"


@pytest.mark.asyncio
async def test_instrument_decorator_async_return_awaitable_misconfigured(
    tracked_request,
):
    """Test case where .async_ isn't used from parent instrument"""

    @instrument.async_("Foo")
    async def foo():
        pass

    @instrument("Bar")
    def return_awaitable():
        return foo()

    await return_awaitable()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 1
    assert tracked_request.complete_spans[0].operation == "Custom/Bar"


@pytest.mark.asyncio
async def test_instrument_context_manager_async_await_later(tracked_request):
    """
    Test proving that if an awaitable goes unawaited in a context manager,
    the spans are lost.
    """

    @instrument.async_("Outer")
    async def foo():
        with instrument("Inner"):
            pass

    async def example():
        await foo()

    with instrument("Test Decorator"):
        awaitable = example()

    await awaitable

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 1
    assert tracked_request.complete_spans[0].operation == "Custom/Test Decorator"


async def run_overlapping(make_call):
    """
    Run two calls of make_call(started, release) as concurrent tasks so that
    their spans overlap: the first call starts first and also finishes first,
    while the second call is still running.
    """
    first_started, first_release = asyncio.Event(), asyncio.Event()
    second_started, second_release = asyncio.Event(), asyncio.Event()

    first_task = asyncio.create_task(make_call(first_started, first_release))
    await first_started.wait()
    second_task = asyncio.create_task(make_call(second_started, second_release))
    await second_started.wait()

    first_release.set()
    await first_task
    await asyncio.sleep(0.01)
    second_release.set()
    await second_task


def assert_stopped_in_start_order(spans, parent):
    # The first call finishes first, so the first span recorded must be the one
    # that started first, and it must end before the second one ends.
    first, second = spans
    assert first.start_time < second.start_time
    assert first.end_time < second.end_time
    assert first.parent == parent.span_id
    assert second.parent == parent.span_id


@pytest.mark.asyncio
async def test_instrument_context_manager_concurrent_tasks(tracked_request):
    controller = tracked_request.start_span(operation="Controller/concurrent")

    async def call(started, release):
        with instrument("Call"):
            started.set()
            await release.wait()

    await run_overlapping(call)

    assert tracked_request.active_spans == [controller]
    assert_stopped_in_start_order(tracked_request.complete_spans, controller)


@pytest.mark.asyncio
async def test_instrument_decorator_async_concurrent_calls(tracked_request):
    controller = tracked_request.start_span(operation="Controller/concurrent")

    @instrument.async_("Call")
    async def call(started, release):
        started.set()
        await release.wait()

    await run_overlapping(call)

    assert tracked_request.active_spans == [controller]
    assert_stopped_in_start_order(tracked_request.complete_spans, controller)


def test_instrument_decorator_recursive(tracked_request):
    @instrument("Recurse")
    def recurse(depth):
        if depth > 1:
            recurse(depth - 1)

    recurse(3)

    assert tracked_request.active_spans == []
    inner, middle, outer = tracked_request.complete_spans
    assert outer.parent is None
    assert middle.parent == outer.span_id
    assert inner.parent == middle.span_id


def test_instrument_shared_context_manager_recursive(tracked_request):
    inst = instrument("Recurse")

    def recurse(depth):
        with inst:
            if depth > 1:
                recurse(depth - 1)

    recurse(2)

    assert tracked_request.active_spans == []
    inner, outer = tracked_request.complete_spans
    assert inner.parent == outer.span_id


def test_instrument_shared_context_manager_threads():
    inst = instrument("Shared")
    first_entered = threading.Event()
    second_entered = threading.Event()
    first_exited = threading.Event()
    requests = {}

    def first():
        requests["first"] = TrackedRequest.instance()
        with inst:
            first_entered.set()
            second_entered.wait(timeout=5)
        first_exited.set()

    def second():
        requests["second"] = TrackedRequest.instance()
        first_entered.wait(timeout=5)
        with inst:
            second_entered.set()
            first_exited.wait(timeout=5)

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    for request in requests.values():
        assert request.active_spans == []
        assert [span.operation for span in request.complete_spans] == ["Custom/Shared"]


def test_instrument_decorator_tag_on_instance(tracked_request):
    timer = instrument("Compute")

    @timer
    def compute():
        timer.tag("n", 1)

    compute()

    (span,) = tracked_request.complete_spans
    assert span.tags["n"] == 1


@pytest.mark.asyncio
async def test_web_transaction_decorator_async(tracked_request):
    @instrument.async_("Foo")
    async def foo():
        pass

    @WebTransaction.async_("Bar")
    async def my_transaction():
        await foo()

    await my_transaction()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 2
    assert tracked_request.complete_spans[0].operation == "Custom/Foo"
    assert tracked_request.complete_spans[1].operation == "Controller/Bar"
    assert tracked_request.operation == "Controller/Bar"


@skip_if_context_decorator_wraps_coroutines
@pytest.mark.asyncio
async def test_web_transaction_decorator_async_misconfigured(tracked_request):
    """
    Test case where .async_ isn't used from WebTransaction.
    Only misbehaves on Python < 3.15.
    """

    @instrument.async_("Foo")
    async def foo():
        pass

    @WebTransaction("Bar")
    async def my_transaction():
        await foo()

    await my_transaction()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 1
    assert tracked_request.complete_spans[0].operation == "Controller/Bar"
    assert tracked_request.operation == "Controller/Bar"


@skip_unless_context_decorator_wraps_coroutines
@pytest.mark.asyncio
async def test_web_transaction_decorator_async_without_async_(tracked_request):
    """On Python 3.15+, WebTransaction works on async functions without .async_"""

    @instrument.async_("Foo")
    async def foo():
        pass

    @WebTransaction("Bar")
    async def my_transaction():
        await foo()

    await my_transaction()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 2
    assert tracked_request.complete_spans[0].operation == "Custom/Foo"
    assert tracked_request.complete_spans[1].operation == "Controller/Bar"
    assert tracked_request.operation == "Controller/Bar"


def test_web_transaction_decorator_async_for_sync_function(tracked_request):
    @WebTransaction.async_("Bar")
    def example():
        pass

    with pytest.warns(RuntimeWarning):
        example()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 0


@pytest.mark.asyncio
async def test_background_transaction_decorator_async(tracked_request):
    @instrument.async_("Foo")
    async def foo():
        pass

    @BackgroundTransaction.async_("Bar")
    async def my_transaction():
        await foo()

    await my_transaction()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 2
    assert tracked_request.complete_spans[0].operation == "Custom/Foo"
    assert tracked_request.complete_spans[1].operation == "Job/Bar"
    assert tracked_request.operation == "Job/Bar"


@skip_if_context_decorator_wraps_coroutines
@pytest.mark.asyncio
async def test_background_transaction_decorator_async_misconfigured(tracked_request):
    """
    Test case where .async_ isn't used from BackgroundTransaction.
    Only misbehaves on Python < 3.15.
    """

    @instrument.async_("Foo")
    async def foo():
        pass

    @BackgroundTransaction("Bar")
    async def my_transaction():
        await foo()

    await my_transaction()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 1
    assert tracked_request.complete_spans[0].operation == "Job/Bar"
    assert tracked_request.operation == "Job/Bar"


@skip_unless_context_decorator_wraps_coroutines
@pytest.mark.asyncio
async def test_background_transaction_decorator_async_without_async_(tracked_request):
    """
    On Python 3.15+, BackgroundTransaction works on async functions without .async_
    """

    @instrument.async_("Foo")
    async def foo():
        pass

    @BackgroundTransaction("Bar")
    async def my_transaction():
        await foo()

    await my_transaction()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 2
    assert tracked_request.complete_spans[0].operation == "Custom/Foo"
    assert tracked_request.complete_spans[1].operation == "Job/Bar"
    assert tracked_request.operation == "Job/Bar"


def test_background_transaction_decorator_async_for_sync_function(tracked_request):
    @BackgroundTransaction.async_("Bar")
    def example():
        pass

    with pytest.warns(RuntimeWarning):
        example()

    assert len(tracked_request.active_spans) == 0
    assert len(tracked_request.complete_spans) == 0
