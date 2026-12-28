"""Sending the files of an envelope to the remote QA service: what is stored
on the workitem and logged when the service takes them, has nothing to
assess, or fails (retried until no retries are left, or failed for good).
The service is replaced, nothing is sent."""

import json
import unittest
import xmlrpc.client
from unittest.mock import Mock, patch

import requests
from DateTime import DateTime

from Products.Reportek.RemoteApplication import RemoteApplication
from Products.Reportek.RemoteRestQaApplication import RemoteRestQaApplication


class AnalyzeBase:
    cls = None
    args = ()

    def setUp(self):
        self.app = self.make_app()
        self.events = []
        wi = Mock(failure=False)
        wi.addEvent = self.events.append
        self.app.wi = self.wi = wi
        # the state __initializeWorkitem sets up
        getattr(self.app, f"_{self.cls.__name__}__initializeWorkitem")("wi")
        self.prop = wi.qa
        self.prop["analyze"]["retries_left"] = 2
        self.prop["analyze"]["next_run"] = DateTime(1000)

    def analyze(self):
        analyze = getattr(self.app, f"_{self.cls.__name__}__analyzeDocuments")
        return analyze("wi", *self.args)

    def assert_jobs_started(self):
        self.assertEqual(1, self.prop["analyze"]["code"])
        jobs = self.prop["getResult"]
        self.assertEqual({"11", "12", "13"}, set(jobs))
        self.assertEqual(0, jobs["11"]["code"])
        self.assertEqual(3, jobs["11"]["retries_left"])  # nJobRetries
        self.assertEqual("http://x/env/a.xml", jobs["11"]["fileURL"])
        self.assertEqual(
            [
                (
                    "qa job(s) in progress: <ul><li>#11, #12 for file a.xml</li>"
                    "<li>#13 for file b.xml</li></ul>"
                )
            ],
            self.events,
        )
        self.assertFalse(self.wi.failure)

    def assert_retry(self, error):
        analyze = self.prop["analyze"]
        self.assertEqual(0, analyze["code"])
        self.assertEqual(1, analyze["retries_left"])
        self.assertEqual(DateTime(1300), analyze["next_run"])  # + retryFrequency
        self.assertEqual(error, analyze["last_error"])
        self.assertEqual([], self.events)
        self.assertFalse(self.wi.failure)

    def assert_failed(self, error, event):
        self.assertEqual(-2, self.prop["analyze"]["code"])
        self.assertEqual(error, self.prop["analyze"]["last_error"])
        self.assertEqual(["Error in sending files to qa: " + event], self.events)
        self.assertTrue(self.wi.failure)


class XmlRpcAnalyzeTest(AnalyzeBase, unittest.TestCase):
    cls = RemoteApplication
    args = ({"http://schema": ["http://x/env/a.xml"]},)

    def make_app(self):
        app = RemoteApplication(
            "qa", "", "http://qa.example/RPC2", "the_service", "qa",
            nRetries=2, nJobRetries=3, retryFrequency=300,
        )  # fmt: skip
        patcher = patch("Products.Reportek.RemoteApplication.xmlrpc.client.ServerProxy")
        self.addCleanup(patcher.stop)
        self.analyze_files = patcher.start().return_value.the_service.analyzeXMLFiles
        return app

    def test_jobs_started(self):
        self.analyze_files.return_value = [
            (11, "http://x/env/a.xml"),
            (12, "http://x/env/a.xml"),
            (13, "http://x/env/b.xml"),
        ]
        self.assertEqual(1, self.analyze())
        self.analyze_files.assert_called_once_with(self.args[0])
        self.assert_jobs_started()

    def test_nothing_to_assess(self):
        self.analyze_files.return_value = []
        self.assertEqual(0, self.analyze())
        self.assertEqual(2, self.prop["analyze"]["code"])
        self.assertEqual([], self.events)

    def test_fault_is_retried(self):
        self.analyze_files.side_effect = xmlrpc.client.Fault(7, "busy")
        self.assertEqual(1, self.analyze())
        self.assert_retry("Code: 7\nDescription: busy")

    def test_fault_without_retries_fails(self):
        self.prop["analyze"]["retries_left"] = 0
        self.analyze_files.side_effect = xmlrpc.client.Fault(7, "busy")
        self.analyze()
        self.assert_failed("Code: 7\nDescription: busy", "busy")

    def test_protocol_error_is_retried(self):
        error = xmlrpc.client.ProtocolError("http://qa", 503, "Unavailable", {})
        self.analyze_files.side_effect = error
        self.analyze()
        self.assert_retry("Code: 503\nDescription: Unavailable")

    def test_protocol_error_without_retries_fails(self):
        self.prop["analyze"]["retries_left"] = 0
        error = xmlrpc.client.ProtocolError("http://qa", 503, "Unavailable", {})
        self.analyze_files.side_effect = error
        self.analyze()
        self.assert_failed("Code: 503\nDescription: Unavailable", "Unavailable")

    def test_response_error_fails(self):
        error = xmlrpc.client.ResponseError("garbled")
        self.analyze_files.side_effect = error
        self.analyze()
        self.assert_failed("Response error\nDescription: " + str(error), str(error))

    def test_client_error_fails(self):
        self.analyze_files.side_effect = xmlrpc.client.Error()
        self.analyze()
        self.assertEqual(-2, self.prop["analyze"]["code"])
        self.assertTrue(self.wi.failure)

    def test_other_error_fails(self):
        self.analyze_files.side_effect = OSError("refused")
        self.analyze()
        self.assert_failed("refused", "refused")


def http_response(status, body):
    response = Mock(status_code=status, content=json.dumps(body))
    response.json.return_value = body
    if status >= 400:
        response.raise_for_status.side_effect = requests.exceptions.HTTPError()
    return response


class RestAnalyzeTest(AnalyzeBase, unittest.TestCase):
    cls = RemoteRestQaApplication

    def make_app(self):
        app = RemoteRestQaApplication(
            "qa", "", "http://qa.example/restapi", "token", "qa",
            nRetries=2, nJobRetries=3, retryFrequency=300,
        )  # fmt: skip
        app.makeHTTPRequest = Mock()
        patcher = patch(
            "Products.Reportek.RemoteRestQaApplication.RepUtils.service_url",
            return_value="http://site/col/env",
        )
        self.addCleanup(patcher.stop)
        patcher.start()
        return app

    def test_jobs_started(self):
        jobs = [
            {"jobId": 11, "fileUrl": "http://x/env/a.xml"},
            {"jobId": 12, "fileUrl": "http://x/env/a.xml"},
            {"jobId": 13, "fileUrl": "http://x/env/b.xml"},
        ]
        self.app.makeHTTPRequest.return_value = http_response(200, {"jobs": jobs})
        self.assertEqual(1, self.analyze())
        self.app.makeHTTPRequest.assert_called_once_with(
            "asynctasks/qajobs/batch",
            method="POST",
            data={"envelopeUrl": "http://site/col/env"},
        )
        self.assert_jobs_started()

    def test_nothing_to_assess(self):
        self.app.makeHTTPRequest.return_value = http_response(200, {"jobs": []})
        self.assertEqual(0, self.analyze())
        self.assertEqual(2, self.prop["analyze"]["code"])

    def test_http_error_is_retried(self):
        body = {"errorMessage": "busy"}
        self.app.makeHTTPRequest.return_value = http_response(503, body)
        self.assertEqual(1, self.analyze())
        self.assert_retry("Code: 503\nDescription: busy")

    def test_http_error_without_retries_fails(self):
        self.prop["analyze"]["retries_left"] = 0
        body = {"errorMessage": "busy"}
        self.app.makeHTTPRequest.return_value = http_response(503, body)
        self.analyze()
        self.assert_failed("Code: 503\nDescription: busy", "busy")

    def test_other_error_fails(self):
        self.app.makeHTTPRequest.side_effect = OSError("refused")
        self.analyze()
        self.assert_failed("refused", "refused")


class FirstRunTest(unittest.TestCase):
    """__call__: the first run of the application on a workitem."""

    def run_app(self, cls, has_files=True, analyze_result=1, analyze_code=1):
        prefix = f"_{cls.__name__}__"
        app = cls("qa", "", "http://qa.example", "x", "qa")
        events = []
        mine = Mock(activity_id="qa", id="fb_mine")
        other = Mock(activity_id="other", id="fb_other")
        envelope = Mock()
        envelope.objectValues.side_effect = lambda kind: (
            [mine, other] if kind == "Report Feedback" else [Mock()] * has_files
        )
        wi = Mock(failure=False)
        wi.getMySelf.return_value = envelope
        wi.addEvent = events.append
        app.wi = wi
        app.getDocumentsForRemoteService = Mock(
            return_value={"schema": ["a.xml"]} if has_files else {}
        )

        def analyze(workitem_id, *args):
            wi.qa["analyze"]["code"] = analyze_code
            return analyze_result

        finish = Mock()
        setattr(app, prefix + "analyzeDocuments", analyze)
        setattr(app, prefix + "finishApplication", finish)
        request = Mock()
        self.assertEqual(1, app("wi", request))
        envelope.manage_delObjects.assert_called_once_with("fb_mine")
        return wi, events, finish, request

    def check(self, cls):
        # no files: done
        wi, events, finish, request = self.run_app(cls, has_files=False)
        self.assertEqual(["Operation completed: no files to analyze"], events)
        self.assertEqual(2, wi.qa["analyze"]["code"])
        request.set.assert_any_call("RemoteApplicationSucceded", 1)
        finish.assert_called_once_with("wi", request)

        # no scripts for the files: done
        wi, events, finish, request = self.run_app(cls, analyze_result=0)
        self.assertIn("no QC scripts available", events[0])
        request.set.assert_any_call("RemoteApplicationSucceded", 1)
        finish.assert_called_once_with("wi", request)

        # the service failed: done, failed
        wi, events, finish, request = self.run_app(cls, analyze_code=-2)
        self.assertTrue(events[0].startswith("Operation failed:"))
        request.set.assert_any_call("RemoteApplicationSucceded", 0)
        finish.assert_called_once_with("wi", request)

        # jobs started: wait for them
        wi, events, finish, request = self.run_app(cls)
        self.assertEqual([], events)
        self.assertFalse(finish.called)
        self.assertEqual({}, wi.qa["getResult"])

    def test_both_applications(self):
        for cls in (RemoteApplication, RemoteRestQaApplication):
            with self.subTest(cls=cls.__name__):
                self.check(cls)
