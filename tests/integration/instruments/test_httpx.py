# coding=utf-8

import asyncio
import logging

import httpx
import pytest

from scout_apm.core.config import scout_config
from scout_apm.core.tracked_request import TrackedRequest
from scout_apm.instruments import ensure_all_installed
from scout_apm.instruments.httpx import ensure_installed
from tests.compat import mock

MODULE = "scout_apm.instruments.httpx"


def handler(request):
    return httpx.Response(200, text="Hello World!")


@pytest.fixture(autouse=True)
def restore_httpx():
    """
    Undo any patching of httpx so each test starts from a pristine client.
    """
    sync_send = httpx.Client.send
    async_send = httpx.AsyncClient.send
    with mock.patch(MODULE + ".have_patched_client_send", new=False), mock.patch(
        MODULE + ".have_patched_async_client_send", new=False
    ):
        try:
            yield
        finally:
            httpx.Client.send = sync_send
            httpx.AsyncClient.send = async_send


def test_ensure_installed_twice(caplog):
    ensure_installed()
    ensure_installed()

    # Not wrapped a second time
    assert not hasattr(httpx.Client.send.__wrapped__, "__wrapped__")
    assert not hasattr(httpx.AsyncClient.send.__wrapped__, "__wrapped__")
    assert caplog.record_tuples == 2 * [(MODULE, logging.DEBUG, "Instrumenting httpx.")]


def test_install_fail_no_httpx(caplog):
    with mock.patch(MODULE + ".httpx", new=None):
        ensure_installed()

    assert caplog.record_tuples == [
        (MODULE, logging.DEBUG, "Instrumenting httpx."),
        (MODULE, logging.DEBUG, "Couldn't import httpx - probably not installed."),
    ]


def test_install_fail_no_send_attribute(caplog):
    with mock.patch(MODULE + ".httpx") as mocked_httpx:
        del mocked_httpx.Client.send
        del mocked_httpx.AsyncClient.send

        ensure_installed()

    assert len(caplog.record_tuples) == 3
    assert caplog.record_tuples[0] == (MODULE, logging.DEBUG, "Instrumenting httpx.")
    for (logger, level, message), name in zip(
        caplog.record_tuples[1:], ["Client", "AsyncClient"]
    ):
        assert logger == MODULE
        assert level == logging.WARNING
        assert message.startswith(
            "Failed to instrument httpx.{}.send: AttributeError".format(name)
        )


def test_request(tracked_request):
    ensure_installed()

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        response = client.get("https://example.com/some/path")

    assert response.status_code == 200
    assert response.text == "Hello World!"
    assert len(tracked_request.complete_spans) == 1
    span = tracked_request.complete_spans[0]
    assert span.operation == "HTTP/GET"
    assert span.tags["url"] == "https://example.com"


def test_request_post_with_port(tracked_request):
    ensure_installed()

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        client.post("http://example.com:8080/submit", content=b"data")

    assert len(tracked_request.complete_spans) == 1
    span = tracked_request.complete_spans[0]
    assert span.operation == "HTTP/POST"
    assert span.tags["url"] == "http://example.com:8080"


def test_request_does_not_record_sensitive_url_parts(tracked_request):
    ensure_installed()

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        client.get("https://user:hunter2@example.com/path?token=secret#fragment")

    assert len(tracked_request.complete_spans) == 1
    span = tracked_request.complete_spans[0]
    assert span.tags["url"] == "https://example.com"
    for value in span.tags.values():
        assert "hunter2" not in str(value)
        assert "secret" not in str(value)
        assert "path" not in str(value)


def test_request_ipv6_host(tracked_request):
    ensure_installed()

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        client.get("http://[::1]:8000/")

    assert tracked_request.complete_spans[0].tags["url"] == "http://[::1]:8000"


def test_request_error_still_records_span(tracked_request):
    ensure_installed()

    def failing_handler(request):
        raise httpx.ConnectError("boom", request=request)

    with httpx.Client(transport=httpx.MockTransport(failing_handler)) as client:
        with pytest.raises(httpx.ConnectError):
            client.get("https://example.com/")

    assert len(tracked_request.complete_spans) == 1
    assert tracked_request.complete_spans[0].operation == "HTTP/GET"


def test_request_ignore_errors_host(tracked_request):
    ensure_installed()

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        response = client.post("https://errors.scoutapm.com/apps/error.scout")

    assert response.status_code == 200
    assert len(tracked_request.complete_spans) == 0


def test_request_disabled_instrument(tracked_request):
    scout_config.set(disabled_instruments=["httpx"])
    try:
        ensure_all_installed()
    finally:
        scout_config.reset_all()

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        response = client.get("https://example.com/")

    assert response.status_code == 200
    assert len(tracked_request.complete_spans) == 0


def test_request_enabled_via_ensure_all_installed(tracked_request):
    ensure_all_installed()

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        client.get("https://example.com/")

    assert len(tracked_request.complete_spans) == 1


def test_async_request(tracked_request):
    ensure_installed()

    async def make_request():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await client.get("https://example.com/some/path?q=1")

    response = asyncio.run(make_request())

    assert response.status_code == 200
    assert response.text == "Hello World!"
    assert len(tracked_request.complete_spans) == 1
    span = tracked_request.complete_spans[0]
    assert span.operation == "HTTP/GET"
    assert span.tags["url"] == "https://example.com"


def test_async_request_span_covers_await(tracked_request):
    ensure_installed()

    async def slow_handler(request):
        await asyncio.sleep(0.05)
        return httpx.Response(200)

    async def make_request():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(slow_handler)
        ) as client:
            await client.get("https://example.com/")

    asyncio.run(make_request())

    assert len(tracked_request.complete_spans) == 1
    span = tracked_request.complete_spans[0]
    assert span.duration() >= 0.04


def test_async_request_uses_task_tracked_request():
    ensure_installed()
    seen = []

    async def make_request(client):
        # Each task gets its own TrackedRequest through the context variable.
        tracked_request = TrackedRequest.instance()
        await client.get("https://example.com/")
        seen.append(tracked_request)
        tracked_request.finish()

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await asyncio.gather(
                asyncio.create_task(make_request(client)),
                asyncio.create_task(make_request(client)),
            )

    asyncio.run(main())

    assert len(seen) == 2
    assert seen[0] is not seen[1]
    for tracked_request in seen:
        assert len(tracked_request.complete_spans) == 1
        assert tracked_request.complete_spans[0].operation == "HTTP/GET"


def test_async_request_ignore_errors_host(tracked_request):
    ensure_installed()

    async def make_request():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await client.post("https://errors.scoutapm.com/")

    response = asyncio.run(make_request())

    assert response.status_code == 200
    assert len(tracked_request.complete_spans) == 0
