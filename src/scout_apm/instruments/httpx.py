# coding=utf-8

import logging

import wrapt

from scout_apm.core.config import scout_config
from scout_apm.core.tracked_request import TrackedRequest

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None

logger = logging.getLogger(__name__)

have_patched_client_send = False
have_patched_async_client_send = False


def ensure_installed():
    global have_patched_client_send, have_patched_async_client_send

    logger.debug("Instrumenting httpx.")

    if httpx is None:
        logger.debug("Couldn't import httpx - probably not installed.")
        return False

    if not have_patched_client_send:
        try:
            httpx.Client.send = wrapped_client_send(httpx.Client.send)
        except Exception as exc:
            logger.warning(
                "Failed to instrument httpx.Client.send: %r",
                exc,
                exc_info=exc,
            )
        else:
            have_patched_client_send = True

    if not have_patched_async_client_send:
        try:
            httpx.AsyncClient.send = wrapped_async_client_send(httpx.AsyncClient.send)
        except Exception as exc:
            logger.warning(
                "Failed to instrument httpx.AsyncClient.send: %r",
                exc,
                exc_info=exc,
            )
        else:
            have_patched_async_client_send = True


def _extract_request(request, *args, **kwargs):
    return request


def _method_and_url(args, kwargs):
    """
    Return the span operation method and the URL to tag the span with.

    The URL only contains the scheme, host and port, mirroring the urllib3
    instrument. The path, query string and userinfo are deliberately left out
    since they may contain sensitive data.
    """
    try:
        request = _extract_request(*args, **kwargs)
    except TypeError:
        return "Unknown", "Unknown"

    try:
        method = str(request.method)
    except Exception:
        method = "Unknown"

    try:
        url = request.url
        host = url.host
        if ":" in host:
            # IPv6 literal
            host = "[{}]".format(host)
        netloc = host if url.port is None else "{}:{}".format(host, url.port)
        url = "{}://{}".format(url.scheme, netloc)
    except Exception:
        logger.exception("Could not get URL for httpx request")
        url = "Unknown"

    return method, url


@wrapt.decorator
def wrapped_client_send(wrapped, instance, args, kwargs):
    method, url = _method_and_url(args, kwargs)

    # Don't instrument ErrorMonitor calls
    if url.startswith(scout_config.value("errors_host")):
        return wrapped(*args, **kwargs)

    tracked_request = TrackedRequest.instance()
    with tracked_request.span(operation="HTTP/{}".format(method)) as span:
        span.tag("url", url)
        return wrapped(*args, **kwargs)


@wrapt.decorator
async def wrapped_async_client_send(wrapped, instance, args, kwargs):
    method, url = _method_and_url(args, kwargs)

    # Don't instrument ErrorMonitor calls
    if url.startswith(scout_config.value("errors_host")):
        return await wrapped(*args, **kwargs)

    tracked_request = TrackedRequest.instance()
    with tracked_request.span(operation="HTTP/{}".format(method)) as span:
        span.tag("url", url)
        return await wrapped(*args, **kwargs)
