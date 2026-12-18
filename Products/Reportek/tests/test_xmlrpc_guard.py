"""Over XML-RPC only getXMLFiles (WebQ lists the XML files of an envelope)
is published; every other method is refused."""

import io
import os
import xmlrpc.client
from xml.etree import ElementTree

from AccessControl.class_init import InitializeClass
from App.config import getConfiguration
from OFS.Folder import Folder
from Testing import ZopeTestCase as ztc
from zope.component import getGlobalSiteManager, provideHandler
from ZPublisher.interfaces import IPubAfterTraversal

import Products.Reportek
from Products.Reportek.EnvelopeRemoteServicesManager import (
    EnvelopeRemoteServicesManager,
)
from Products.Reportek.xmlrpc_guard import refuse_unlisted_xmlrpc


class FakeEnvelope(EnvelopeRemoteServicesManager, Folder):
    """The WebQ methods of an envelope, without what an envelope needs."""

    meta_type = "Fake Envelope"


InitializeClass(FakeEnvelope)


class RegistrationTest(ztc.ZopeTestCase):
    def test_registered_after_traversal(self):
        path = os.path.join(
            os.path.dirname(Products.Reportek.__file__), "configure.zcml"
        )
        subscribers = {
            (e.get("for"), e.get("handler"))
            for e in ElementTree.parse(path).getroot()
            if e.tag.endswith("}subscriber")
        }
        self.assertIn(
            (
                "ZPublisher.interfaces.IPubAfterTraversal",
                ".xmlrpc_guard.refuse_unlisted_xmlrpc",
            ),
            subscribers,
        )

    def test_envelopes_use_the_allowed_getXMLFiles(self):
        # an Envelope.getXMLFiles of its own would be refused: WebQ would
        # break
        from Products.Reportek.Envelope import Envelope

        self.assertIs(Envelope.getXMLFiles, EnvelopeRemoteServicesManager.getXMLFiles)


class PublishedTest(ztc.FunctionalTestCase):
    """Through the publisher, as WebQ (Apache XML-RPC) sends the call."""

    def afterSetUp(self):
        self.app.acl_users.userFolderAddUser("admin", "secret", ["Manager"], [])
        self.app._setObject("env", FakeEnvelope("env"))
        provideHandler(refuse_unlisted_xmlrpc, (IPubAfterTraversal,))
        config = getConfiguration()
        self._enable_xmlrpc = getattr(config, "enable_xmlrpc", True)
        config.enable_xmlrpc = True

    def beforeTearDown(self):
        getGlobalSiteManager().unregisterHandler(
            refuse_unlisted_xmlrpc, (IPubAfterTraversal,)
        )
        getConfiguration().enable_xmlrpc = self._enable_xmlrpc

    def call(self, path, method, *params):
        body = xmlrpc.client.dumps(params, method).encode("utf-8")
        response = self.publish(
            path,
            basic="admin:secret",
            env={"CONTENT_TYPE": "text/xml", "CONTENT_LENGTH": str(len(body))},
            request_method="POST",
            stdin=io.BytesIO(body),
        )
        return response.getStatus(), response.getBody()

    def test_getXMLFiles_is_published(self):
        status, body = self.call("/env", "getXMLFiles")
        self.assertEqual(status, 200)
        self.assertEqual(xmlrpc.client.loads(body)[0], ({},))

    def test_other_methods_are_refused(self):
        for path, method in (
            ("/env", "getXMLSchemas"),
            ("/env", "title_or_id"),
            ("/env", "manage_delObjects"),
            ("/test_folder_1_", "title_or_id"),
        ):
            status, _ = self.call(path, method)
            self.assertEqual(status, 403, method)

    def test_other_requests_are_left_alone(self):
        # the same methods over HTTP
        response = self.publish("/env/getXMLSchemas", basic="admin:secret")
        self.assertIn(response.getStatus(), (200, 204))  # 204: no schemas
        response = self.publish("/env/title_or_id", basic="admin:secret")
        self.assertEqual(response.getStatus(), 200)
        self.assertEqual(response.getBody(), b"env")
