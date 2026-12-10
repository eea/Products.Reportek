# -*- coding: utf-8 -*-
from unittest.mock import Mock, patch
from plone.protect.interfaces import IDisableCSRFProtection
from Testing import ZopeTestCase
from zope.interface import alsoProvides

from Products.Reportek import Converters, constants

from .common import BaseTest, BaseUnitTest, ConfigureReportek
from .fileuploadmock import FileUploadMock
from .utils import create_envelope, create_fake_root

ZopeTestCase.installProduct("Reportek")
ZopeTestCase.installProduct("PythonScripts")


class MockResponse:
    def __init__(self):
        self.headers = {}

    def setHeader(self, name, value):
        self.headers[name] = value

    def write(self, data):
        pass


class FeedbackTestCase(BaseTest, ConfigureReportek):
    def afterSetUp(self):
        super(FeedbackTestCase, self).afterSetUp()
        from AccessControl import getSecurityManager

        self.login()
        user = getSecurityManager().getUser()
        self.app.REQUEST["AUTHENTICATED_USER"] = user

        # Disable CSRF protection for tests
        alsoProvides(self.app.REQUEST, IDisableCSRFProtection)
        self.createStandardDependencies()
        self.createStandardCollection()
        self.assertTrue(
            hasattr(self.app, "collection"), "Collection did not get created"
        )
        self.assertNotEqual(self.app.collection, None)
        self.envelope = self.createStandardEnvelope()
        setattr(
            self.envelope.getPhysicalRoot(),
            constants.CONVERTERS_ID,
            Converters.Converters(),
        )
        safe_html = Mock(convert=Mock(text="feedbacktext"))
        getattr(
            self.envelope.getPhysicalRoot(), constants.CONVERTERS_ID
        ).__getitem__ = Mock(return_value=safe_html)

    def create_feedback(self):
        """Create an automatic feedback in the envelope"""
        adder = self.envelope.manage_addProduct["Reportek"]
        adder.manage_addFeedback(
            "feedbackid",
            "Title",
            "Feedback text",
            "",
            "WorkflowEngine/begin_end",
            1,
        )
        self.feedback = self.envelope.feedbackid

    def testCreation(self):
        self.create_feedback()
        self.assertTrue(
            hasattr(self.envelope, "feedbackid"),
            "Feedback did not get created",
        )

    def testZipSimple(self):
        self.create_feedback()
        # Mock the request as POST
        self.app.REQUEST.method = "POST"
        self.app.REQUEST.PARENTS = [self.envelope, self.app.collection]

        MOCKRESPONSE = MockResponse()
        self.envelope.canViewContent = Mock(return_value=True)
        self.envelope.envelope_zip(self.app.REQUEST, MOCKRESPONSE)
        self.assertTrue(
            MOCKRESPONSE.headers["Content-Type"].startswith("application/x-zip")
        )

    def testNationalChars(self):
        self.envelope.manage_addProduct["Reportek"].manage_addFeedback(
            "feedbackid",
            "Æblegrød title",
            "ÐBlåbærgrød content text",
            "",
            "Script URL",
            0,
        )

    def test_bytes_feedbacktext_is_normalized_on_create(self):
        self.envelope.manage_addProduct["Reportek"].manage_addFeedback(
            "feedbackid",
            "Title",
            "ÐBlåbærgrød content text".encode("utf-8"),
            "",
            "Script URL",
            0,
        )
        self.assertIsInstance(self.envelope.feedbackid.feedbacktext, str)

    def test_set_html_feedback_small_text_stores_text_not_bytes(self):
        self.create_feedback()
        text = "smałl html feedback"

        self.feedback.set_html_feedback(
            text,
            {"content-type": "application/x-mock"},
        )

        self.assertIsInstance(self.feedback.feedbacktext, str)
        self.assertEqual(self.feedback.feedbacktext, text)
        self.assertEqual(self.feedback.content_type, "application/x-mock")

    def test_render_feedbacktext_handles_legacy_bytes(self):
        self.create_feedback()
        self.feedback.feedbacktext = "smałl html feedback".encode("utf-8")

        rendered = self.feedback.renderFeedbacktext()

        self.assertIsInstance(rendered, str)
        self.assertIn("smałl html feedback", rendered)

    def test_render_feedbacktext_runs_no_template_code(self):
        self.create_feedback()
        self.feedback.feedbacktext = (
            '<div xmlns:z="http://xml.zope.org/namespaces/tal">'
            '<p tal:content="python: 6*7">a</p><p z:content="python: 6*8">b</p>'
            '<tal:x replace="python: 6*9">c</tal:x></div>'
        )

        rendered = self.feedback.renderFeedbacktext()

        for value in ("42", "48", "54"):
            self.assertNotIn(value, rendered)
        # not compiled: shown as it is stored
        self.assertEqual(rendered, self.feedback.feedbacktext)

    def render(self, text):
        self.create_feedback()
        self.feedback.feedbacktext = text
        with patch("Products.Reportek.Feedback.logger") as logger:
            rendered = self.feedback.renderFeedbacktext()
        # compiled, not the raw text of the fallback
        logger.warning.assert_not_called()
        return rendered

    def test_render_feedbacktext_keeps_qa_markup(self):
        # as QA feedback is stored: i18n declared with the zcml namespace
        rendered = self.render(
            '<div xmlns:i18n="http://namespaces.zope.org/i18n">'
            '<p i18n:translate="">Check passed</p>'
            '<p i18n:translate="">Found <span i18n:name="n">3</span> errors</p>'
            "<script>function toggle(divName, linkName) { return 1; }</script>"
            "<a href=\"javascript:toggle('d1', 'l1')\">show</a></div>"
        )
        # its messages are translated, as without the declaration
        self.assertNotIn("i18n:", rendered)
        self.assertNotIn("namespaces.zope.org", rendered)
        self.assertIn("<p>Check passed</p>", rendered)
        self.assertIn("Found <span>3</span> errors", rendered)
        # and its scripts kept
        self.assertIn("function toggle(divName, linkName)", rendered)
        self.assertIn("javascript:toggle('d1', 'l1')", rendered)

    def test_the_zcml_declaration_opens_no_template_code(self):
        self.create_feedback()
        for text in (
            '<div xmlns:i18n="http://namespaces.zope.org/i18n">'
            '<p tal:content="python: 6*7">a</p></div>',
            '<div xmlns:i18n="http://namespaces.zope.org/i18n">'
            '<p i18n:attributes="title python: 6*7" title="t">a</p></div>',
            '<div xmlns:i18n="http://namespaces.zope.org/i18n" '
            'xmlns:z="http://xml.zope.org/namespaces/tal">'
            '<p z:content="python: 6*7">a</p></div>',
        ):
            self.feedback.feedbacktext = text
            rendered = self.feedback.renderFeedbacktext()
            self.assertNotIn("42", rendered)
            # not compiled: shown as it is stored
            self.assertEqual(rendered, text)

    def test_only_the_zcml_i18n_declaration_goes(self):
        from Products.Reportek.Feedback import with_i18n_messages

        self.assertEqual(
            with_i18n_messages(
                "<div xmlns:i18n='HTTP://namespaces.zope.org/i18n/' class='x'>"
            ),
            "<div class='x'>",
        )
        for text in (
            '<div xmlns:i18n="http://example.org/i18n">',
            '<div xmlns="http://namespaces.zope.org/i18n">',
            '<div xmlns:other="http://namespaces.zope.org/i18n">',
        ):
            self.assertEqual(with_i18n_messages(text), text)

    def test_render_feedbacktext_still_processes_i18n(self):
        rendered = self.render(
            '<p i18n:translate="">Found <span i18n:name="n">3</span> errors</p>'
        )
        self.assertNotIn("i18n:", rendered)
        self.assertIn("Found <span>3</span> errors", rendered)

    def testZipNational(self):
        self.testNationalChars()
        self.app.REQUEST.method = "POST"
        self.app.REQUEST.PARENTS = [self.envelope, self.app.collection]
        MOCKRESPONSE = MockResponse()
        self.envelope.canViewContent = Mock(return_value=True)
        self.envelope.envelope_zip(self.app.REQUEST, MOCKRESPONSE)
        self.assertTrue(
            MOCKRESPONSE.headers["Content-Type"].startswith("application/x-zip")
        )

    def test_uploadFeedback(self):
        """Test the manage_uploadFeedback method"""
        self.create_feedback()
        # Create a file inside it
        file = FileUploadMock("C:\\TEMP\\testfile.txt", "content here")
        self.feedback.manage_uploadFeedback(file)
        self.assertTrue(
            hasattr(self.feedback, "testfile.txt"), "File did not get created"
        )
        with self.feedback["testfile.txt"].data_file.open() as f:
            self.assertEqual(f.read(), b"content here")

    def test_add_feedback_with_attached_file(self):
        upload_file = FileUploadMock("testfile.txt", "content here")
        adder = self.envelope.manage_addProduct["Reportek"]
        adder.manage_addFeedback(
            "feedbackid",
            "Title",
            "Feedback text",
            upload_file,
            "WorkflowEngine/begin_end",
            1,
        )
        feedback = self.envelope.feedbackid
        self.assertTrue(hasattr(feedback, "testfile.txt"), "File did not get created")
        with feedback["testfile.txt"].data_file.open() as f:
            self.assertEqual(f.read(), b"content here")

    def test_add_feedback_with_attached_multiple_files(self):
        files = []
        files.append(FileUploadMock("testfile1.txt", "content here"))
        files.append(FileUploadMock("testfile2.txt", "content here"))
        adder = self.envelope.manage_addProduct["Reportek"]
        adder.manage_addFeedback(
            "feedbackid",
            "Title",
            "Feedback text",
            files,
            "WorkflowEngine/begin_end",
            1,
        )
        feedback = self.envelope.feedbackid
        for f in files:
            self.assertTrue(
                hasattr(feedback, f.filename),
                "File {0} did not get created".format(f.filename),
            )
        for fmock in files:
            with feedback[fmock.filename].data_file.open() as f:
                self.assertEqual(f.read(), b"content here")

    def test_AttFeedback(self):
        """Test the manage_uploadAttFeedback method
        Replace the content of an existing file with
        manage_uploadAttFeedback
        Test the delete of an attachement
        """
        self.create_feedback()
        # Create a file inside it
        file = FileUploadMock("C:\\TEMP\\testfile.txt", "content here")
        self.feedback.manage_uploadFeedback(file)
        self.assertTrue(
            hasattr(self.feedback, "testfile.txt"), "File did not get created"
        )

        # Replace the file content
        FileUploadMock("C:\\TEMP\\anotherfile.txt", "something else here")
        self.feedback.manage_uploadAttFeedback("testfile.txt", file)
        self.assertTrue(hasattr(self.feedback, "testfile.txt"))
        self.assertFalse(hasattr(self.feedback, "anotherfile.txt"))

        # Delete the attachment
        self.app.REQUEST.set("go", "Delete")
        self.feedback.manage_deleteAttFeedback("testfile.txt", self.app.REQUEST)
        self.assertFalse(hasattr(self.feedback, "testfile.txt"))

    def test_restrictFeedback(self):
        self.create_feedback()
        self.feedback.manage_restrictFeedback()
        assert self.feedback.acquiredRolesAreUsedBy("View") == ""

        self.feedback.manage_unrestrictFeedback()
        assert self.feedback.acquiredRolesAreUsedBy("View") == "CHECKED"


class RemoteApplicationFeedbackTest(BaseUnitTest):
    def setUp(self):
        from Products.Reportek.RemoteApplication import RemoteApplication

        self.root = create_fake_root()
        self.root.getWorkitemsActiveForMe = Mock(return_value=[])
        self.envelope = create_envelope(self.root)
        self.envelope.getEngine = Mock()
        self.envelope.REQUEST = Mock()

        self.remoteapp = RemoteApplication(
            "remoteapp", "", "", "the_service", "the_app"
        ).__of__(self.envelope)
        self.remoteapp.the_workitem = Mock(
            the_app={
                "getResult": {
                    "the_jobid": {
                        "fileURL": "http://example.com/results_file",
                    },
                }
            }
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

    @patch("Products.Reportek.RemoteApplication.xmlrpc.client")
    def receive_feedback(self, text, mock_xmlrpc_client):
        mock_server = mock_xmlrpc_client.ServerProxy.return_value
        getResult = mock_server.the_service.getResult
        getResult.return_value = {
            "CODE": "0",
            "VALUE": text,
            "SCRIPT_TITLE": "mock script",
            "FEEDBACK_STATUS": "success",
            "METATYPE": "application/x-mock",
        }
        self.remoteapp._RemoteApplication__getResult4XQueryServiceJob(
            "the_workitem", "the_jobid"
        )

    def test_24_char_feedback_is_saved_inline(self):
        text = "smałl aut°mătic feedback"
        self.receive_feedback(text)

        [feedback] = self.envelope.objectValues()
        self.assertEqual(feedback.objectValues(), [])
        self.assertEqual(feedback.content_type, "application/x-mock")
        self.assertEqual(feedback.feedbacktext, text)

    def test_100k_char_feedback_creates_attachment_and_explanation(self):
        text = "large automatic feedback: " + ("[10 chąṛŝ]" * 10240)
        self.receive_feedback(text)

        [feedback] = self.envelope.objectValues()
        [attach] = feedback.objectValues()
        with attach.data_file.open() as f:
            self.assertEqual(f.read().decode("utf-8"), text)

        self.assertEqual(attach.data_file.content_type, "application/x-mock")

        self.assertIn("see attachment", feedback.feedbacktext)
        self.assertEqual(feedback.content_type, "text/html")

    def test_feedback_for_file_with_space_chars(self):
        file_url = "http://example.com/name%20with%20spaces.txt"
        self.remoteapp.the_workitem = Mock(
            the_app={
                "getResult": {
                    "the_jobid": {
                        "fileURL": file_url,
                    },
                }
            }
        )

        from Products.Reportek.Document import Document

        doc = Document("name with spaces.txt", "", content_type="text/plain")
        doc = doc.__of__(self.envelope)
        self.envelope._setObject("name with spaces.txt", doc)

        assert self.envelope["name with spaces.txt"]
        self.receive_feedback("text")
        [feedback] = [
            item
            for item in self.envelope.objectValues()
            if item.meta_type == "Report Feedback"
        ]
        self.assertEqual("name with spaces.txt", feedback.document_id)


class BlockerFeedbackTest(BaseUnitTest):
    def setUp(self):
        from Products.Reportek.RemoteApplication import RemoteApplication

        self.root = create_fake_root()
        self.root.getWorkitemsActiveForMe = Mock(return_value=[])
        self.envelope = create_envelope(self.root)
        self.envelope.getEngine = Mock()
        self.envelope.REQUEST = Mock()
        self.envelope.addWorkitem("AutomaticQA", False)

        self.remoteapp = RemoteApplication(
            "remoteapp", "", "", "the_service", "the_app"
        ).__of__(self.envelope)
        workitem = getattr(self.envelope, "0")
        workitem.the_app = {
            "getResult": {
                "the_jobid": {
                    "fileURL": "http://example.com/results_file",
                },
            }
        }
        setattr(
            self.envelope.getPhysicalRoot(),
            constants.CONVERTERS_ID,
            Converters.Converters(),
        )
        safe_html = Mock(convert=Mock(text="feedbacktext"))
        getattr(
            self.envelope.getPhysicalRoot(), constants.CONVERTERS_ID
        ).__getitem__ = Mock(return_value=safe_html)

    @patch("Products.Reportek.RemoteApplication.xmlrpc.client")
    def receive_feedback(self, text, result, mock_xmlrpc_client):
        mock_server = mock_xmlrpc_client.ServerProxy.return_value
        getResult = mock_server.the_service.getResult
        getResult.return_value = result
        self.remoteapp._RemoteApplication__getResult4XQueryServiceJob("0", "the_jobid")

    def test_workitem_blocker_attr_is_set_to_True(self):
        text = "blocker feedback"
        [workitem] = self.envelope.objectValues("Workitem")
        # assert the workitem has the 'blocker' attribute
        # and is False by default
        self.assertEqual(False, getattr(workitem, "blocker", None))
        result = {
            "CODE": "0",
            "VALUE": text,
            "SCRIPT_TITLE": "mock script",
            "METATYPE": "application/x-mock",
            "FEEDBACK_STATUS": "BLOCKER",
            "FEEDBACK_MESSAGE": "Blocker error",
        }
        self.receive_feedback(text, result)
        # assert 'blocker' is set to True due to errors in feedback
        self.assertEqual(True, workitem.blocker)

    def test_workitem_blocker_attr_remains_False(self):
        text = "blocker feedback"
        [workitem] = self.envelope.objectValues("Workitem")
        # assert the workitem has the 'blocker' attribute
        # and is False by default
        self.assertEqual(False, getattr(workitem, "blocker", None))
        result = {
            "CODE": "0",
            "VALUE": text,
            "SCRIPT_TITLE": "mock script",
            "METATYPE": "application/x-mock",
            "FEEDBACK_STATUS": "INFO",
            "FEEDBACK_MESSAGE": "Non blocker error",
        }
        self.receive_feedback(text, result)
        # assert 'blocker' is set to True due to errors in feedback
        self.assertEqual(False, workitem.blocker)

    def test_envelope_blocked_by_feedback(self):
        text = "blocker feedback"
        self.assertEqual(False, getattr(self.envelope, "is_blocked", None))
        result = {
            "CODE": "0",
            "VALUE": text,
            "SCRIPT_TITLE": "mock script",
            "METATYPE": "application/x-mock",
            "FEEDBACK_STATUS": "BLOCKER",
            "FEEDBACK_MESSAGE": "Non blocker error",
        }
        self.receive_feedback(text, result)
        self.assertEqual(True, self.envelope.is_blocked)

    def test_envelope_is_blocked_by_feedback(self):
        text = "blocker feedback"
        [workitem] = self.envelope.objectValues("Workitem")
        # assert the workitem has the 'blocker' attribute
        # and is False by default
        self.assertEqual(False, getattr(workitem, "blocker", None))
        result = {
            "CODE": "0",
            "VALUE": text,
            "SCRIPT_TITLE": "mock script",
            "METATYPE": "application/x-mock",
            "FEEDBACK_STATUS": "INFO",
            "FEEDBACK_MESSAGE": "Non blocker error",
        }
        self.receive_feedback(text, result)
        self.assertEqual(False, self.envelope.is_blocked)


class GetAllFeedbackTest(RemoteApplicationFeedbackTest):
    def test_feedback_objects_details_small_file(self):
        self.receive_feedback("AQ feedback")
        self.maxDiff = None
        [feedback] = self.envelope.getFeedbacks()
        self.assertEqual(
            {
                "feedbacks": [
                    {
                        "title": feedback.title,
                        "releasedate": feedback.releasedate.HTML4(),
                        "isautomatic": feedback.automatic,
                        "content_type": feedback.content_type,
                        "referred_file": "%s/%s"
                        % (self.envelope.absolute_url(), feedback.document_id),
                        "qa_output_url": "%s" % feedback.absolute_url(),
                    },
                ]
            },
            self.envelope.feedback_objects_details(),
        )

    def test_feedback_objects_details_big_file(self):
        self.maxDiff = None
        text = "large automatic feedback: " + ("[10 chąṛŝ]" * 10240)
        self.receive_feedback(text)
        [feedback] = self.envelope.objectValues()
        self.assertEqual(
            {
                "feedbacks": [
                    {
                        "title": feedback.title,
                        "releasedate": feedback.releasedate.HTML4(),
                        "isautomatic": feedback.automatic,
                        "content_type": feedback.content_type,
                        "referred_file": "%s/%s"
                        % (self.envelope.absolute_url(), feedback.document_id),
                        "qa_output_url": "%s/qa-output" % feedback.absolute_url(),
                    },
                ]
            },
            self.envelope.feedback_objects_details(),
        )

    def test_feedback_objects_details_without_reffered_file(self):
        self.maxDiff = None
        text = "short text"
        self.receive_feedback(text)
        [feedback] = self.envelope.objectValues()
        feedback.document_id = None
        self.assertEqual(
            {
                "feedbacks": [
                    {
                        "title": feedback.title,
                        "releasedate": feedback.releasedate.HTML4(),
                        "isautomatic": feedback.automatic,
                        "content_type": feedback.content_type,
                        "referred_file": "",
                        "qa_output_url": "%s" % feedback.absolute_url(),
                    },
                ]
            },
            self.envelope.feedback_objects_details(),
        )
