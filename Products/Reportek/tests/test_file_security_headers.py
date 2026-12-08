"""Stored files are sent as their type says. One that a browser could show as
a page is sent in a sandbox: XML keeps the origin of the site but nothing in
it runs, any other page runs as if on a site of its own."""

import unittest
from unittest.mock import Mock, patch

import transaction
from zope.datetime import rfc1123_date

from Products.Reportek import RepUtils
from Products.Reportek.RepUtils import (
    ISOLATED_PAGE_POLICY,
    XML_DOCUMENT_POLICY,
    file_content_policy,
)

from .common import BaseUnitTest
from .fileuploadmock import FileUploadMock
from .utils import MockDatabase, create_temp_reposit, publish_view


class ContentPolicyTest(unittest.TestCase):
    def test_plain_files_have_no_policy(self):
        # a policy would stop the browser's PDF viewer
        for ct in (
            "application/pdf",
            "text/plain",
            "text/plain; charset=utf-8",
            "image/png",
            "IMAGE/JPEG",
            "application/zip",
            "application/octet-stream",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.oasis.opendocument.text",
            "application/vnd.ms-excel",
        ):
            self.assertIsNone(file_content_policy(ct), ct)

    def test_xml_keeps_the_origin_without_running_anything(self):
        for ct in (
            "text/xml",
            "application/xml",
            "text/xml; charset=utf-8",
            "application/gml+xml",
            "application/rdf+xml",
        ):
            self.assertEqual(file_content_policy(ct), XML_DOCUMENT_POLICY, ct)
        self.assertNotIn("allow-scripts", XML_DOCUMENT_POLICY)
        self.assertNotIn("allow-forms", XML_DOCUMENT_POLICY)
        self.assertIn("allow-same-origin", XML_DOCUMENT_POLICY)

    def test_xml_loads_nothing_from_other_sites(self):
        # a stylesheet reads the site as the user (XSLT document()): what it
        # reads must not be sent elsewhere
        directives = dict(
            d.strip().split(" ", 1) for d in XML_DOCUMENT_POLICY.split(";")[1:]
        )
        self.assertEqual(directives["default-src"], "'self'")
        for name, value in directives.items():
            for source in value.split():
                self.assertIn(
                    source, ("'self'", "'none'", "'unsafe-inline'", "data:"), name
                )

    def test_office_types_ending_in_xml_are_xml(self):
        for ct in (
            "application/vnd.oasis.opendocument.text+xml",
            "application/vnd.openxmlformats-officedocument.custom+xml",
        ):
            self.assertEqual(file_content_policy(ct), XML_DOCUMENT_POLICY, ct)

    def test_pages_run_on_an_origin_of_their_own(self):
        for ct in (
            "text/html",
            "TEXT/HTML",
            " text/html ; charset=utf-8",
            "application/xhtml+xml",
            "image/svg+xml",
            "text/javascript",
            "multipart/x-mixed-replace",
            "application/x-unknown",
        ):
            self.assertEqual(file_content_policy(ct), ISOLATED_PAGE_POLICY, ct)
        self.assertTrue(ISOLATED_PAGE_POLICY.startswith("sandbox "))
        self.assertNotIn("allow-same-origin", ISOLATED_PAGE_POLICY)

    def test_a_list_of_types_is_a_page(self):
        # browsers use the last type of a list
        for ct in (
            "image/png, text/html",
            "text/plain,text/html",
            "application/pdf,text/xml",
            "text/xml, text/html",
        ):
            self.assertEqual(file_content_policy(ct), ISOLATED_PAGE_POLICY, ct)

    def test_a_type_that_is_not_well_formed_is_a_page(self):
        for ct in ("", None, "text", "text/", "/html", "text/ html", "a/b/c", "\x00"):
            self.assertEqual(file_content_policy(ct), ISOLATED_PAGE_POLICY, repr(ct))

    def test_every_file_is_sent_as_its_type(self):
        for ct in ("application/pdf", "text/xml", "text/html", ""):
            response = Mock()
            RepUtils.set_file_security_headers(response, ct)
            headers = dict(c.args for c in response.setHeader.call_args_list)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff", ct)


class ResponseHeadersTest(unittest.TestCase):
    def respond(self, content_type, if_modified_since=None):
        response = Mock()
        request = Mock()
        request.get_header.return_value = if_modified_since
        RepUtils.http_response_with_file(
            request, response, Mock(), content_type, 3, 1000
        )
        return response, dict(c.args for c in response.setHeader.call_args_list)

    def test_files_are_sent_with_the_headers(self):
        _, headers = self.respond("text/html")
        self.assertEqual(headers["Content-Type"], "text/html")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Content-Security-Policy"], ISOLATED_PAGE_POLICY)
        _, headers = self.respond("application/pdf")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("Content-Security-Policy", headers)

    def test_not_modified_has_the_headers_too(self):
        # a cache keeps the headers it stored unless the 304 sends others
        response, headers = self.respond("text/html", rfc1123_date(2000))
        response.setStatus.assert_called_once_with(304)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Content-Security-Policy"], ISOLATED_PAGE_POLICY)


class DocumentHeadersTest(BaseUnitTest):
    """Through Document.index_html, as a browser asks for the file."""

    def setUp(self):
        from Products.Reportek.Document import Document

        self._cleanup_temp_reposit = create_temp_reposit()
        self.zodb = MockDatabase()
        self.doc = Document("page.html", "")
        self.zodb.root["root_ob"] = self.doc

    def tearDown(self):
        self.zodb.cleanup()
        self._cleanup_temp_reposit()

    def get(self, environ={}):
        resp = publish_view(self.doc, environ, wsgi=True)
        body = resp.body
        # the file is closed when the body is sent
        if hasattr(body, "close"):
            body.close()
        return resp

    def upload(self, content_type, compress="no", body=None):
        self.doc.data_file._toCompress = compress
        with patch.object(
            self.doc, "getWorkitemsActiveForMe", Mock(return_value=[]), create=True
        ):
            self.doc.manage_file_upload(
                FileUploadMock("page.html", body or "<script>alert(1)</script>" * 50),
                content_type=content_type,
            )
        transaction.commit()

    def test_a_page_the_uploader_typed_as_html(self):
        self.upload("text/html")
        resp = self.get()
        self.assertEqual(resp.getHeader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(
            resp.getHeader("Content-Security-Policy"), ISOLATED_PAGE_POLICY
        )

    def test_a_list_of_types(self):
        self.upload("image/png, text/html")
        resp = self.get()
        self.assertEqual(
            resp.getHeader("Content-Security-Policy"), ISOLATED_PAGE_POLICY
        )

    def test_not_modified(self):
        self.upload("text/html")
        resp = publish_view(
            self.doc,
            {"HTTP_IF_MODIFIED_SINCE": rfc1123_date(self.doc.data_file.mtime)},
        )
        self.assertEqual(resp.status, 304)
        self.assertEqual(
            resp.getHeader("Content-Security-Policy"), ISOLATED_PAGE_POLICY
        )

    def test_sent_compressed(self):
        self.upload("text/html", compress="yes")
        self.assertTrue(self.doc.is_compressed())
        resp = self.get({"HTTP_ACCEPT_ENCODING": "gzip"})
        self.assertEqual(resp.getHeader("Content-Encoding"), "gzip")
        self.assertEqual(
            resp.getHeader("Content-Security-Policy"), ISOLATED_PAGE_POLICY
        )

    def test_an_xml_document(self):
        self.upload("text/xml", body="<?xml-stylesheet href='a.xsl'?><report/>")
        resp = self.get()
        self.assertEqual(resp.getHeader("Content-Security-Policy"), XML_DOCUMENT_POLICY)

    def test_a_pdf_has_no_policy(self):
        self.upload("application/pdf")
        resp = self.get()
        self.assertEqual(resp.getHeader("X-Content-Type-Options"), "nosniff")
        self.assertIsNone(resp.getHeader("Content-Security-Policy"))
