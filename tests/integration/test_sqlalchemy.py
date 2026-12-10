# coding=utf-8

import asyncio
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, text

from scout_apm.sqlalchemy import (
    after_cursor_execute,
    before_cursor_execute,
    instrument_sqlalchemy,
)
from tests.tools import n_plus_one_thresholds


@contextmanager
def conn_with_scout():
    """
    Create an instrumented SQLAlchemy connection to an in-memory SQLite database.

    """
    engine = create_engine("sqlite:///:memory:")
    instrument_sqlalchemy(engine)
    conn = engine.connect()
    try:
        yield conn
    finally:
        conn.close()


def test_single_query(tracked_request):
    with conn_with_scout() as conn:
        result = conn.execute(text("SELECT 'Hello World!'"))

    assert list(result) == [("Hello World!",)]
    assert len(tracked_request.complete_spans) == 1
    span = tracked_request.complete_spans[0]
    assert span.operation == "SQL/Query"
    assert span.tags["db.statement"] == "SELECT 'Hello World!'"


def test_many_query(tracked_request):
    tracked_request.start_span(operation="parent")
    with conn_with_scout() as conn:
        conn.execute(text("CREATE TABLE t(i integer)"))
        values = [1, 2]
        param_list = [{"value": value} for value in values]
        conn.execute(text("INSERT INTO t(i) VALUES (:value)"), param_list)

    spans = tracked_request.complete_spans
    assert len(spans) == 2
    assert spans[0].operation == "SQL/Query"
    assert spans[0].tags["db.statement"] == "CREATE TABLE t(i integer)"
    assert spans[1].operation == "SQL/Many"
    assert spans[1].tags["db.statement"] == "INSERT INTO t(i) VALUES (?)"


def test_execute_capture_backtrace(tracked_request):
    with n_plus_one_thresholds(count=1, duration=0.0), conn_with_scout() as conn:
        result = conn.execute(text("SELECT 'Hello World!'"))

    assert list(result) == [("Hello World!",)]
    assert len(tracked_request.complete_spans) == 1
    span = tracked_request.complete_spans[0]
    assert span.operation == "SQL/Query"
    assert span.tags["db.statement"] == "SELECT 'Hello World!'"
    assert "stack" in span.tags


def test_executemany_capture_backtrace(tracked_request):
    tracked_request.start_span(operation="parent")
    with n_plus_one_thresholds(count=2, duration=0.0), conn_with_scout() as conn:
        conn.execute(text("CREATE TABLE t(i integer)"))
        values = [1, 2]
        param_list = [{"value": value} for value in values]
        conn.execute(text("INSERT INTO t(i) VALUES (:value)"), param_list)

    assert len(tracked_request.complete_spans) == 2
    span = tracked_request.complete_spans[1]
    assert span.operation == "SQL/Many"
    assert span.tags["db.statement"] == "INSERT INTO t(i) VALUES (?)"
    assert "stack" in span.tags


@pytest.mark.asyncio
async def test_concurrent_queries_stop_their_own_spans(tracked_request):
    """
    With an async engine, the cursor events of one query run on either side of
    an await, so another task's query can start and finish in between. Drive
    the event hooks from two overlapping tasks the same way.
    """
    controller = tracked_request.start_span(operation="Controller/concurrent")
    first_started, first_release = asyncio.Event(), asyncio.Event()
    second_started, second_release = asyncio.Event(), asyncio.Event()

    async def query(statement, started, release):
        before_cursor_execute(None, None, statement, {}, None, False)
        started.set()
        await release.wait()
        after_cursor_execute(None, None, statement, {}, None, False)

    first_task = asyncio.create_task(
        query("SELECT 'first'", first_started, first_release)
    )
    await first_started.wait()
    second_task = asyncio.create_task(
        query("SELECT 'second'", second_started, second_release)
    )
    await second_started.wait()

    first_release.set()
    await first_task
    await asyncio.sleep(0.01)
    second_release.set()
    await second_task

    assert tracked_request.active_spans == [controller]
    first, second = tracked_request.complete_spans
    assert first.tags["db.statement"] == "SELECT 'first'"
    assert second.tags["db.statement"] == "SELECT 'second'"
    assert first.end_time < second.end_time
    assert first.parent == controller.span_id
    assert second.parent == controller.span_id


def test_instrument_engine_is_idempotent():
    engine = create_engine("sqlite:///:memory:")
    instrument_sqlalchemy(engine)
    instrument_sqlalchemy(engine)  # does nothing, doesn't crash
