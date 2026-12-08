"""HTTP Basic credentials only for requests the user makes on this site.

A browser that has HTTP Basic credentials for the site sends them with every
request to it, also with the ones another site, or a page shown in a sandbox
(the stored files, see RepUtils.file_content_policy), makes it send; the
SameSite rule of cookies does not apply to them. Browsers say where such a
request comes from, HTTP clients (the registries, the QA services, scripts)
do not, so these requests are published as anonymous:

* ``Origin: null``, but from the site itself: from a page in a sandbox, or a
  document with no origin;
* ``Sec-Fetch-Site: cross-site``: made by a page of another site, unless the
  user goes to this site (a link followed: a page, GET or HEAD; a frame is
  not one);
* browsers that do not send ``Sec-Fetch-Site``: an ``Origin`` of another site.

Without the credentials, the user is not asked for them again: a browser
would forget the ones it has. Such a request that needs a user is refused
(403) instead.
"""

import ipaddress
import logging
from urllib.parse import urlsplit

logger = logging.getLogger("Reportek.basic_auth_guard")

SAFE_METHODS = ("GET", "HEAD")
# what a link followed loads; a frame, an object... is "iframe", "object"...
PAGE_DESTINATIONS = ("document", "")
# on the request, when its credentials were dropped
DROPPED = "_reportek_basic_credentials_dropped"


def _header(request, name):
    return (request.getHeader(name) or "").strip().lower()


def _site(host):
    """The site of a host as browsers see it for SameSite: its last two
    labels (europa.eu for cdr.eionet.europa.eu), an IP address or a name
    with one label as it is."""
    host = (host or "").strip().lower().rstrip(".")
    if host.startswith("["):  # IPv6
        return host.split("]")[0] + "]"
    host = host.split(":")[0]
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        return ".".join(host.split(".")[-2:])


def _request_host(request):
    """The host of the site the request is for: of the virtual host when it
    is one (the rewrite to it has not been done yet), else the Host."""
    parts = (request.get("PATH_INFO") or "").split("/")
    if len(parts) > 3 and parts[1] == "VirtualHostBase":
        return parts[3]
    return request.get("HTTP_HOST") or request.get("SERVER_NAME") or ""


def is_foreign_browser_request(request):
    """Whether a browser sends the request for a page of another site, or of
    no site, and not because the user goes to this site."""
    origin = _header(request, "Origin")
    fetch_site = _header(request, "Sec-Fetch-Site")
    method = (request.get("REQUEST_METHOD") or "GET").upper()
    if origin == "null":
        return fetch_site != "same-origin"
    if fetch_site == "cross-site":
        return not (
            _header(request, "Sec-Fetch-Mode") == "navigate"
            and _header(request, "Sec-Fetch-Dest") in PAGE_DESTINATIONS
            and method in SAFE_METHODS
        )
    if not fetch_site and origin:
        # a browser that does not say where a request comes from
        return _site(urlsplit(origin).netloc) != _site(_request_host(request))
    return False


def drop_foreign_basic_credentials(event):
    """IPubStart subscriber: forget the HTTP Basic credentials of a request
    that is_foreign_browser_request, before the user is identified, and do
    not ask for them."""
    request = event.request
    authorization = getattr(request, "_auth", None) or ""
    if not authorization.lower().startswith("basic "):
        return
    if not is_foreign_browser_request(request):
        return
    request._auth = None
    request.other[DROPPED] = True
    logger.debug(
        "Basic credentials ignored for %s %s (Origin %r, Sec-Fetch-Site %r, "
        "Sec-Fetch-Mode %r, Sec-Fetch-Dest %r)",
        request.get("REQUEST_METHOD"),
        request.get("PATH_INFO"),
        request.getHeader("Origin"),
        request.getHeader("Sec-Fetch-Site"),
        request.getHeader("Sec-Fetch-Mode"),
        request.getHeader("Sec-Fetch-Dest"),
    )


def refuse_without_challenge(event):
    """IPubBeforeAbort subscriber: a request whose credentials were dropped
    and that needs a user is refused, without asking for credentials (the
    WWW-Authenticate of Zope or of the Basic plugin)."""
    request = event.request
    if not request.other.get(DROPPED):
        return
    response = request.response
    if response.getStatus() != 401:
        return
    for name in [n for n in response.headers if n.lower() == "www-authenticate"]:
        del response.headers[name]
    response.accumulated_headers = [
        (n, v)
        for n, v in response.accumulated_headers
        if n.lower() != "www-authenticate"
    ]
    response.setStatus(403)
