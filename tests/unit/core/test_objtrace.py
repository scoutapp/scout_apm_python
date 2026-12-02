# coding=utf-8

import importlib.util
import sys
import sysconfig

import pytest

from scout_apm.core import objtrace
from tests.compat import mock
from tests.tools import skip_if_objtrace_not_extension


@pytest.fixture(autouse=True)
def reset_objtrace_counts():
    objtrace.reset_counts()
    try:
        yield
    finally:
        objtrace.disable()
        objtrace.reset_counts()


def test_enables_and_disabled():
    objtrace.enable()
    objtrace.get_counts()
    objtrace.disable()


def test_enable_twice():
    objtrace.enable()
    objtrace.enable()


def test_disable_twice():
    objtrace.disable()
    objtrace.disable()


def test_get_counts():
    objtrace.enable()
    counts = objtrace.get_counts()
    assert isinstance(counts, tuple)
    assert len(counts) == 4
    assert all(isinstance(x, int) for x in counts)


@skip_if_objtrace_not_extension
def test_get_counts_allocations():
    lists = []
    objtrace.enable()
    lists.extend([1] for _ in range(100))
    objtrace.disable()
    counts = objtrace.get_counts()
    assert counts[0] > 0


@skip_if_objtrace_not_extension
def test_get_counts_multiple_allocations():
    objtrace.enable()
    bytes(123)
    bytes(456)
    counts = objtrace.get_counts()
    assert counts[1] > 0


@skip_if_objtrace_not_extension
@pytest.mark.skipif(
    sys.version_info >= (3, 11),
    reason="For some reason can only force a realloc on Python > 3.5 and < 3.11",
)
def test_get_counts_reallocations():
    text = "some text"
    leg = " scout"
    objtrace.enable()
    for _ in range(3):
        text += leg
    counts = objtrace.get_counts()
    assert counts[2] > 0


@skip_if_objtrace_not_extension
def test_get_counts_frees():
    import gc

    objtrace.enable()
    # Create actual objects that will be allocated and freed
    for i in range(10):
        temp = [i] * 10  # noqa: F841

    # Force garbage collection to ensure objects are freed
    # This is needed for Python 3.14's incremental GC
    gc.collect()

    counts = objtrace.get_counts()
    assert counts[3] > 0


@pytest.mark.skipif(
    not sysconfig.get_config_var("Py_GIL_DISABLED"),
    reason="Requires free-threaded Python build",
)
def test_freethreaded_uses_fallback_without_enabling_gil():
    is_gil_enabled = getattr(sys, "_is_gil_enabled", None)
    assert is_gil_enabled is not None
    assert not is_gil_enabled()
    assert not objtrace.is_extension
    assert objtrace.get_counts() == (0, 0, 0, 0)


def test_py_gil_disabled_skips_extension_import():
    spec = importlib.util.spec_from_file_location(
        "_test_objtrace_freethreaded", objtrace.__file__
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(
        sysconfig,
        "get_config_var",
        side_effect=lambda name: 1 if name == "Py_GIL_DISABLED" else None,
    ):
        spec.loader.exec_module(module)
    assert module.is_extension is False
    assert module.get_counts() == (0, 0, 0, 0)
