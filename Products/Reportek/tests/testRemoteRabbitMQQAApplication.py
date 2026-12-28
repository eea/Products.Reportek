# -*- coding: utf-8 -*-
from unittest.mock import Mock, patch

from Products.Reportek import Converters, constants
from Products.Reportek.RemoteRabbitMQQAApplication import (
    RemoteRabbitMQQAApplication,
)
from .common import BaseUnitTest
from .utils import create_envelope, create_fake_root


class RemoteRabbitMQApplicationFeedbackTest(BaseUnitTest):
    def setUp(self):
        self.root = create_fake_root()
        self.root.getWorkitemsActiveForMe = Mock(return_value=[])
        self.envelope = create_envelope(self.root)
        self.envelope.getEngine = Mock()
        self.envelope.REQUEST = Mock()

        self.remoteapp = RemoteRabbitMQQAApplication(
            "remoteapp", "", "", "", "", "", "token", "the_app"
        ).__of__(self.envelope)
        self.remoteapp.the_workitem = Mock(
            activity_id="mock-activity",
            addEvent=Mock(),
        )
        setattr(
            self.envelope.getPhysicalRoot(),
            constants.CONVERTERS_ID,
            Converters.Converters(),
        )
        safe_html = Mock(convert=Mock(text="feedbacktext"))
        getattr(
            self.envelope.getPhysicalRoot(), constants.CONVERTERS_ID
        ).__getitem__ = Mock(return_value=safe_html)

    def test_direct_bytes_feedback_content_is_saved_as_text(self):
        text = '<div class="feedbacktext">smałl aut°mătic feedback</div>'
        payload = {
            "jobId": "the-job-id",
            "documentURL": "http://example.com/results_file",
            "scriptTitle": "mock script",
            "jobResult": {
                "feedbackContent": text.encode("utf-8"),
                "feedbackContentType": "text/html",
                "feedbackMessage": "message",
                "feedbackStatus": "SUCCESS",
            },
        }

        self.remoteapp.handle_result(self.remoteapp.the_workitem, payload)

        [feedback] = self.envelope.objectValues()
        self.assertIsInstance(feedback.feedbacktext, str)
        self.assertEqual(feedback.feedbacktext, text)
        self.assertEqual(feedback.content_type, "text/html")

    @patch("Products.Reportek.BaseRemoteApplication.requests.get")
    def test_remote_file_html_bytes_are_saved_as_text(self, mock_get):
        text = '<div class="feedbacktext">smałl aut°mătic feedback</div>'
        response = Mock(
            status_code=200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            content=text.encode("utf-8"),
            close=Mock(),
        )
        mock_get.return_value = response

        self.remoteapp.handle_remote_file(
            "http://example.com/qa-output",
            "results_file",
            "the_workitem",
            {
                "SCRIPT_TITLE": "mock script",
                "feedbackContentType": "text/html",
                "feedbackStatus": "SUCCESS",
                "feedbackMessage": "message",
            },
            "the-job-id",
        )

        [feedback] = self.envelope.objectValues()
        self.assertIsInstance(feedback.feedbacktext, str)
        self.assertEqual(feedback.feedbacktext, text)
        self.assertEqual(feedback.content_type, "text/html")


class CallApplicationTest(BaseUnitTest):
    """The QA service posts its results to callApplication."""

    def setUp(self):
        self.root = create_fake_root()
        self.root.getWorkitemsActiveForMe = Mock(return_value=[])
        self.envelope = create_envelope(self.root)
        self.envelope.REQUEST = {}
        app = RemoteRabbitMQQAApplication(
            "remoteapp", "", "", "", "", "", "token", "the_app"
        ).__of__(self.envelope)
        self.wk = Mock(failure=False)
        app.the_workitem = self.wk
        self.metadata = {
            "jobs_summary": {},
            "number_of_jobs": 2,
            "requests": {"published": True},
        }
        app.get_act_metadata = Mock(return_value=self.metadata)
        app.check_uuid = Mock(return_value=True)
        app.update_act_metadata = Mock()
        app.handle_result = Mock()
        app.do_request = Mock()
        self.finish = Mock()
        app._RemoteRabbitMQQAApplication__finishApplication = self.finish
        self.app = app

    def call(self, body):
        self.envelope.REQUEST = {"BODY": body}
        with patch("Products.Reportek.RemoteRabbitMQQAApplication.feedback_log") as log:
            self.assertEqual(self.app.callApplication("the_workitem"), 1)
        return log

    def test_a_payload_that_is_not_json_is_logged(self):
        log = self.call("{not json")
        self.assertTrue(log.exception.called)
        self.assertIn("Invalid payload", log.warning.call_args[0][0])
        self.app.update_act_metadata.assert_not_called()
        self.wk.getMySelf()._check_service_account.assert_not_called()

    def test_a_payload_of_another_request_is_ignored(self):
        self.app.check_uuid.return_value = False
        log = self.call('{"uuid": "other", "jobId": "j"}')
        self.assertIn("Invalid payload", log.warning.call_args[0][0])
        self.app.handle_result.assert_not_called()
        # QA results are for the service account, whichever request they are
        self.wk.getMySelf()._check_service_account.assert_called_with(
            "deliver QA results"
        )

    def test_an_error_ends_the_application_as_failed(self):
        self.call('{"uuid": "u", "errorMessage": "boom"}')
        self.assertTrue(self.wk.failure)
        self.assertIn("boom", self.wk.addEvent.call_args[0][0])
        self.finish.assert_called_once_with("the_workitem", None)
        self.app.handle_result.assert_not_called()
        self.app.update_act_metadata.assert_called_once()

    def test_a_result_is_handled_and_the_last_one_ends_the_application(self):
        self.call('{"uuid": "u", "jobId": "j1"}')
        self.app.handle_result.assert_called_once()
        self.finish.assert_not_called()
        self.metadata["jobs_summary"] = {
            "j1": {"completed": True, "valid": True},
            "j2": {"completed": True, "valid": True},
            "j3": {"completed": True, "valid": False},
            "j4": {"completed": False, "valid": True},
        }
        self.call('{"uuid": "u", "jobId": "j2"}')
        self.finish.assert_called_once_with("the_workitem", None)

    def test_the_analysis_is_requested_until_it_is_published(self):
        self.call('{"uuid": "u", "jobId": "j1"}')
        self.app.do_request.assert_not_called()
        self.metadata["requests"]["published"] = False
        self.call("")
        self.app.do_request.assert_called_once_with("the_workitem")
