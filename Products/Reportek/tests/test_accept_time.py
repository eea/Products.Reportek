"""The accepted status of files is set with POST and leads back to a page of the site."""

import io
from unittest.mock import Mock

from zExceptions import Forbidden
from ZPublisher.HTTPRequest import HTTPRequest
from ZPublisher.HTTPResponse import HTTPResponse

from .test_workflow_roles import (
    WorkflowTestBase,
)


class AcceptTimeTest(WorkflowTestBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.create_envelope()

    def request(self, method, referer):
        env = {
            "SERVER_NAME": "nohost",
            "SERVER_PORT": "80",
            "REQUEST_METHOD": method,
            "HTTP_REFERER": referer,
        }
        request = HTTPRequest(io.BytesIO(b""), env, HTTPResponse())
        request.processInputs()
        request.other["SESSION"] = Mock()
        return request

    def location(self, request):
        return request.RESPONSE.headers.get("location")

    def test_only_with_post(self):
        for name, args in (("setAcceptTime", ()), ("bulkAcceptTime", ("", "x"))):
            request = self.request("GET", self.env.absolute_url())
            with self.assertRaises(Forbidden, msg=name):
                getattr(self.env, name)(*args, REQUEST=request)

    def test_post_sets_and_clears_the_accepted_status(self):
        self.env.manage_addProduct["Reportek"].manage_addDocument(
            "doc.txt", "", "content"
        )
        doc = self.env["doc.txt"]
        self.env.bulkAcceptTime("doc.txt", "accept", REQUEST=self.request("POST", ""))
        self.assertIsNotNone(doc.get_accept_time())
        self.env.bulkAcceptTime("doc.txt", "unaccept", REQUEST=self.request("POST", ""))
        self.assertIsNone(doc.get_accept_time())

    def test_only_files_of_the_envelope(self):
        request = self.request("POST", "")
        self.env.bulkAcceptTime(["getId", "no_such_file"], "accept", REQUEST=request)
        self.assertEqual(
            request.SESSION.set.call_args[0][1]["err"],
            {"getId": 1, "no_such_file": 1},
        )

    def test_a_file_is_not_accepted_by_its_own_url(self):
        from ZPublisher import zpublish_marked

        from Products.Reportek.Document import Document

        self.assertTrue(zpublish_marked(Document.set_accept_time))
        self.assertFalse(Document.set_accept_time.__zpublishable__)

    def test_back_to_the_page_on_this_site_only(self):
        request = self.request("POST", "https://evil.example/")
        self.env.setAcceptTime(REQUEST=request)
        self.assertEqual(self.location(request), self.env.absolute_url())
        back = self.env.absolute_url() + "/statuses"
        request = self.request("POST", back)
        self.env.bulkAcceptTime("", "accept", REQUEST=request)
        self.assertEqual(self.location(request), back)
