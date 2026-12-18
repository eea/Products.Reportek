"""No WebDAV: its request methods are refused, and so are the WebDAV methods
of objects published by their name (a GET of <file>/DELETE deleted it)."""

import os
from unittest.mock import patch
from xml.etree import ElementTree

import transaction
from OFS.DTMLMethod import addDTMLMethod
from OFS.Image import manage_addFile
from Testing import ZopeTestCase as ztc
from zope.component import getGlobalSiteManager, provideHandler
from ZPublisher.interfaces import IPubAfterTraversal

import Products.Reportek
from Products.Reportek.webdav_guard import is_webdav_method, refuse_webdav

DESTINATION = {"HTTP_DESTINATION": "http://nohost/test_folder_1_/copy"}


class RegistrationTest(ztc.ZopeTestCase):
    def test_registered(self):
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
                ".webdav_guard.refuse_webdav",
            ),
            subscribers,
        )


class RuleTest(ztc.ZopeTestCase):
    def afterSetUp(self):
        manage_addFile(self.folder, "file", b"data", content_type="text/plain")

    def test_webdav_methods(self):
        f = self.folder.file
        for name in ("DELETE", "MOVE", "COPY", "PUT", "PROPFIND", "LOCK"):
            self.assertTrue(is_webdav_method(getattr(f, name), "GET"), name)
            self.assertTrue(is_webdav_method(getattr(f, name), name), name)
        for obj, name in (
            (f, "manage_DAVget"),
            (self.folder, "listDAVObjects"),
            (f, "wl_clearLocks"),
        ):
            self.assertTrue(is_webdav_method(getattr(obj, name), "GET"), name)

    def test_head_and_options_only_for_their_request(self):
        f = self.folder.file
        self.assertFalse(is_webdav_method(f.HEAD, "HEAD"))
        self.assertFalse(is_webdav_method(f.OPTIONS, "OPTIONS"))
        self.assertTrue(is_webdav_method(f.HEAD, "GET"))
        self.assertTrue(is_webdav_method(f.OPTIONS, "POST"))

    def test_other_methods(self):
        f = self.folder.file
        for published in (f.index_html, f.manage_main, f.title_or_id, f, None):
            self.assertFalse(is_webdav_method(published, "GET"), published)


class PublishedTest(ztc.FunctionalTestCase):
    """Through the publisher, as a WebDAV client or a link sends them, and as
    the WSGI server gets the answer: without the test harness turning the
    exceptions Zope does not handle into their status (an exception raised
    before traversal is one: the server answers 500)."""

    def afterSetUp(self):
        self.app.acl_users.userFolderAddUser("admin", "secret", ["Manager"], [])
        # the error page of the sites, which Zope renders the errors with
        addDTMLMethod(self.app, "standard_error_message", file="<dtml-var error_type>")
        provideHandler(refuse_webdav, (IPubAfterTraversal,))

    def beforeTearDown(self):
        getGlobalSiteManager().unregisterHandler(refuse_webdav, (IPubAfterTraversal,))

    def publish_on_file(self, path, method="GET"):
        """Publish on a new file; the status and what is left in the folder."""
        for id in ("file", "copy"):
            if id in self.folder.objectIds():
                self.folder.manage_delObjects([id])
        manage_addFile(self.folder, "file", b"data", content_type="text/plain")
        transaction.commit()
        with patch(
            "Testing.ZopeTestCase.functional.HTTPExceptionHandler", lambda app: app
        ):
            response = self.publish(
                "/test_folder_1_/" + path,
                basic="admin:secret",
                request_method=method,
                env=DESTINATION,
            )
        return response, sorted(self.folder.objectIds())

    def test_webdav_requests_are_refused(self):
        for method in (
            "PROPFIND",
            "PROPPATCH",
            "LOCK",
            "UNLOCK",
            "PUT",
            "DELETE",
            "MKCOL",
            "COPY",
            "MOVE",
            "TRACE",
            "PATCH",
        ):
            response, ids = self.publish_on_file("file", method)
            self.assertEqual(response.getStatus(), 405, method)
            self.assertEqual(
                response.getHeader("Allow"), "GET, HEAD, POST, OPTIONS", method
            )
            self.assertEqual(ids, ["acl_users", "file"], method)

    def test_webdav_methods_by_name_are_refused(self):
        for name in ("DELETE", "MOVE", "COPY", "PROPFIND", "LOCK", "PUT"):
            for method in ("GET", "POST"):
                response, ids = self.publish_on_file("file/" + name, method)
                self.assertEqual(response.getStatus(), 403, (method, name))
                self.assertEqual(ids, ["acl_users", "file"], (method, name))
        response, _ = self.publish_on_file("file/HEAD")
        self.assertEqual(response.getStatus(), 403)
        response, _ = self.publish_on_file("file/OPTIONS", "POST")
        self.assertEqual(response.getStatus(), 403)

    def test_the_site_still_works(self):
        for path, method, status in (
            ("file", "GET", 200),
            ("file", "HEAD", 200),
            ("file", "OPTIONS", 200),
            ("file/title_or_id", "POST", 200),
            ("manage_main", "GET", 200),
        ):
            response, ids = self.publish_on_file(path, method)
            self.assertEqual(response.getStatus(), status, (path, method))
            self.assertEqual(ids, ["acl_users", "file"], (path, method))
