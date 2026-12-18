"""No WebDAV.

Zope answers WebDAV on every object: the request method names the method of
the object it calls (PROPFIND, PUT, DELETE, COPY, MOVE, LOCK...). These are
also methods like any other, so a GET or a POST of ``<object>/DELETE`` calls
them too. Reportek offers no WebDAV and no client of it uses it: both ways
are refused, once the request is traversed and before anything is called:

* a request whose method is not GET, HEAD, POST or OPTIONS: 405 (OPTIONS is
  kept: browsers ask it before some requests of the web forms, the CORS
  preflight);
* a WebDAV method of an object, published by its name: 403 (HEAD and OPTIONS
  only for the request of that method).

Not refused earlier (IPubStart): no object is traversed yet, so Zope has no
error page for the exception, which then reaches the WSGI server (a 500).
"""

import logging

from zExceptions import Forbidden, MethodNotAllowed

logger = logging.getLogger("Reportek.webdav_guard")

ALLOWED_REQUEST_METHODS = ("GET", "HEAD", "POST", "OPTIONS")

# the methods objects answer WebDAV (and FTP) with, wherever they are
# defined (webdav.Resource and Collection, OFS.Image, the scripts and
# templates...)
WEBDAV_METHODS = frozenset(
    (
        "PUT",
        "DELETE",
        "PROPFIND",
        "PROPPATCH",
        "MKCOL",
        "COPY",
        "MOVE",
        "LOCK",
        "UNLOCK",
        "TRACE",
        "manage_DAVget",
        "manage_FTPget",
        "manage_FTPlist",
        "listDAVObjects",
    )
)
# published for the request of that method only
REQUEST_METHOD_HANDLERS = ("HEAD", "OPTIONS")
# the WebDAV and lock helpers of webdav.Resource and webdav.Lockable
WEBDAV_PREFIXES = ("dav__", "wl_")


def _request_method(request):
    return (request.get("REQUEST_METHOD") or "GET").upper()


def is_webdav_method(published, request_method):
    """Whether the published object is a WebDAV method of an object (by the
    name of its function: an alias of one is one too)."""
    func = getattr(published, "__func__", None)
    name = getattr(func, "__name__", None)
    if not isinstance(name, str):
        return False
    if name in REQUEST_METHOD_HANDLERS:
        return name != request_method
    return name in WEBDAV_METHODS or name.startswith(WEBDAV_PREFIXES)


def refuse_webdav(event):
    """IPubAfterTraversal subscriber: refuse the request methods Reportek
    does not answer (405) and the WebDAV methods of objects published by
    their name (403)."""
    request = event.request
    method = _request_method(request)
    if method not in ALLOWED_REQUEST_METHODS:
        logger.info(
            "%s refused: %r (user agent %r)",
            method[:20],
            request.get("PATH_INFO"),
            request.get("HTTP_USER_AGENT"),
        )
        request.response.setHeader("Allow", ", ".join(ALLOWED_REQUEST_METHODS))
        raise MethodNotAllowed("This request method is not supported.")
    if is_webdav_method(request.get("PUBLISHED"), method):
        logger.info(
            "WebDAV method refused: %s %r (user agent %r)",
            method,
            request.get("PATH_INFO"),
            request.get("HTTP_USER_AGENT"),
        )
        raise Forbidden("WebDAV is not supported.")
