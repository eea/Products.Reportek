"""XML-RPC only for the methods its clients call.

Zope publishes every method a user may call over XML-RPC too, when it is on
(``enable-xmlrpc``). Its one client is WebQ, which lists the XML files of an
envelope (getXMLFiles) before it opens a web form; it cannot be turned off
without breaking the forms. Every other XML-RPC call is refused (403;
the publisher answers with its error page, not an XML-RPC fault).

Zope's own hook (IXmlrpcChecker) runs before the body is read, so it does
not know the method called: the check is made once the request is traversed.
"""

import logging

from zExceptions import Forbidden
from ZPublisher.xmlrpc import Response as XMLRPCResponse

from Products.Reportek.EnvelopeRemoteServicesManager import (
    EnvelopeRemoteServicesManager,
)

logger = logging.getLogger("Reportek.xmlrpc_guard")

ALLOWED_METHODS = (EnvelopeRemoteServicesManager.getXMLFiles,)


def is_xmlrpc_request(request):
    return isinstance(getattr(request, "response", None), XMLRPCResponse)


def refuse_unlisted_xmlrpc(event):
    """IPubAfterTraversal subscriber: an XML-RPC request is published only
    when it calls one of ALLOWED_METHODS."""
    request = event.request
    if not is_xmlrpc_request(request):
        return
    published = request.get("PUBLISHED")
    if getattr(published, "__func__", None) in ALLOWED_METHODS:
        return
    logger.warning(
        "XML-RPC call refused: %r (user agent %r)",
        request.get("PATH_INFO"),
        request.get("HTTP_USER_AGENT"),
    )
    raise Forbidden("This method is not available over XML-RPC.")
