# coding=utf-8

import asyncio
import sys
from contextlib import contextmanager

try:
    from contextvars import ContextVar
except ImportError:
    ContextVar = None

import pytest

from scout_apm.core import objtrace
from scout_apm.core.n_plus_one_tracker import NPlusOneTracker
from tests.compat import mock, nullcontext

skip_if_objtrace_not_extension = pytest.mark.skipif(
    not objtrace.is_extension, reason="Requires objtrace C extension"
)
skip_if_objtrace_is_extension = pytest.mark.skipif(
    objtrace.is_extension, reason="Requires no objtrace C extension"
)

skip_if_missing_context_vars = pytest.mark.skipif(
    ContextVar is None, reason="Requires ContextVars"
)

# Python 3.15's contextlib.ContextDecorator wraps coroutine functions, so a
# plain (non-.async_) decorator keeps its span open while the coroutine runs.
skip_if_context_decorator_wraps_coroutines = pytest.mark.skipif(
    sys.version_info >= (3, 15),
    reason="ContextDecorator wraps coroutine functions on Python 3.15+",
)
skip_unless_context_decorator_wraps_coroutines = pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="Requires ContextDecorator to wrap coroutine functions (Python 3.15+)",
)


@contextmanager
def delete_attributes(obj, *attributes):
    origs = [getattr(obj, attr) for attr in attributes]
    for attr in attributes:
        delattr(obj, attr)
    yield
    for attr, orig in zip(attributes, origs):
        setattr(obj, attr, orig)


@contextmanager
def pretend_package_unavailable(name):
    # Scrub it and sub-modules from sys.modules
    modules_without_package = sys.modules.copy()
    for module_name in list(modules_without_package):
        if module_name == name or module_name.startswith(name + "."):
            modules_without_package[module_name] = None
    mock_unimported = mock.patch.dict(sys.modules, modules_without_package, clear=True)

    # Make it impossible to re-import it
    mock_unfindable = mock.patch.object(sys, "path", [])

    with mock_unimported, mock_unfindable:
        yield


@contextmanager
def n_plus_one_thresholds(count=None, duration=None):
    """
    Reduce the thresholds on NPlusOneTracker to force capture without having to
    run a lot of slow queries
    """
    if count is None:
        mock_count = nullcontext
    else:
        mock_count = mock.patch.object(NPlusOneTracker, "COUNT_THRESHOLD", new=count)
    if duration is None:
        mock_duration = nullcontext
    else:
        mock_duration = mock.patch.object(
            NPlusOneTracker, "DURATION_THRESHOLD", new=duration
        )
    with mock_count, mock_duration:
        yield


def asgi_http_scope(headers=None, **kwargs):
    if headers is None:
        headers = {}
    headers = [
        [k.lower().encode("latin-1"), v.encode("latin-1")] for k, v in headers.items()
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.1"},
        "http_version": "1.1",
        "method": "GET",
        "query_string": b"",
        "server": ("testserver", 80),
        "headers": headers,
    }
    scope.update(kwargs)
    return scope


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
    await asyncio.sleep(0.01)
    second_task = asyncio.create_task(make_call(second_started, second_release))
    await second_started.wait()

    first_release.set()
    await first_task
    await asyncio.sleep(0.01)
    second_release.set()
    await second_task
