"""The output of the QA scripts a user runs from the envelope is shown on the
result page in a frame, as a page of its own in a sandbox (as the HTML of a
feedback, see test_framed_pages)."""

from unittest.mock import Mock, patch

from zExceptions import NotFound

from Products.Reportek import qa
from Products.Reportek.EnvelopeRemoteServicesManager import (
    QA_RESULT_KEY,
    EnvelopeRemoteServicesManager,
)
from Products.Reportek.ReportekEngine import ReportekEngine
from Products.Reportek.RepUtils import (
    FRAME_SANDBOX,
    FRAMED_PAGE_POLICY,
    XML_DOCUMENT_POLICY,
)

from .test_qa import QATestBase
from .test_workflow_roles import WorkflowTestBase

PAYLOAD = '<img src="x" onerror="document.body.dataset.xss=1">'
OUTPUT = "<div><script>function toggle() {}</script>" + PAYLOAD + "</div>"


class Session(dict):
    def set(self, key, value):
        self[key] = value


class Response:
    def __init__(self):
        self.headers = {}

    def setHeader(self, name, value):
        self.headers[name.lower()] = value

    def getHeader(self, name):
        return self.headers.get(name.lower())

    def redirect(self, url):
        self.redirected = url


class QAResultFrameTest(QATestBase):
    def setUp(self):
        super().setUp()
        self.session = Session()
        self.request = Mock(SESSION=self.session, RESPONSE=Response(), form={})
        self.request.get = Mock(return_value=None)

    def run_script(self, result=("text/html", OUTPUT), **kwargs):
        with patch.object(qa, "get_qa_application", return_value=Mock()), patch.object(
            qa,
            "run_qa_script",
            return_value=("data.xml", [result[0], qa.QAResult(result[1])]),
        ):
            return self.envelope.runQAScript("data.xml", "42", self.request, **kwargs)

    def token(self):
        return self.session[QA_RESULT_KEY][0]

    def result(self, token=None):
        response = Response()
        request = Mock(SESSION=self.session, RESPONSE=response)
        body = self.envelope.qa_result(token or self.token(), request)
        return body, response

    def test_the_result_page_has_only_a_frame(self):
        self.run_script()
        note = self.session["note_text"]
        self.assertNotIn(PAYLOAD, note)
        self.assertNotIn("function toggle", note)
        self.assertIn('<iframe class="framed-page"', note)
        self.assertIn('sandbox="{}"'.format(FRAME_SANDBOX), note)
        self.assertIn(
            "{}/qa_result?token={}".format(self.envelope.absolute_url(), self.token()),
            note,
        )
        self.assertEqual(self.session["note_content_type"], "text/html")
        self.assertEqual(self.request.RESPONSE.redirected, "note")

    def test_the_frame_shows_the_output_in_the_sandbox(self):
        self.run_script()
        body, response = self.result()
        self.assertIn(OUTPUT, body)
        self.assertIn('<base href="{}/" />'.format(self.envelope.absolute_url()), body)
        self.assertEqual(
            response.getHeader("Content-Security-Policy"), FRAMED_PAGE_POLICY
        )
        self.assertEqual(response.getHeader("X-Content-Type-Options"), "nosniff")

    def test_html_output_in_bytes(self):
        self.run_script(result=("text/html", OUTPUT.encode("utf-8")))
        body, response = self.result()
        self.assertIn(OUTPUT, body)

    def test_output_that_is_not_html_is_sent_as_its_type(self):
        # before, the result page itself was sent as this type
        self.run_script(result=("text/xml", "<r>ok</r>"))
        self.assertEqual(self.session["note_content_type"], "text/html")
        body, response = self.result()
        self.assertEqual(body, "<r>ok</r>")
        self.assertEqual(response.getHeader("Content-Type"), "text/xml")
        self.assertEqual(
            response.getHeader("Content-Security-Policy"), XML_DOCUMENT_POLICY
        )

    def test_several_scripts_in_one_frame(self):
        self.request.form = {"data.xml": "42,43"}
        with patch.object(qa, "get_qa_application", return_value=Mock()), patch.object(
            qa,
            "run_qa_script",
            return_value=("data.xml", ["text/html", qa.QAResult(OUTPUT)]),
        ):
            self.envelope.runQAScripts(self.request)
        self.assertNotIn(PAYLOAD, self.session["note_text"])
        body, response = self.result()
        self.assertEqual(body.count(PAYLOAD), 2)
        self.assertIn("QA results for file data.xml", body)
        self.assertEqual(
            response.getHeader("Content-Security-Policy"), FRAMED_PAGE_POLICY
        )

    def test_only_with_the_token_of_the_session(self):
        self.run_script()
        with self.assertRaises(NotFound):
            self.result("not-a-token")
        # another session (another user) has no results
        self.session = Session()
        with self.assertRaises(NotFound):
            self.result("x")

    def test_a_result_is_shown_once(self):
        # as the result page: reloaded, it has expired
        self.run_script()
        token = self.token()
        self.result(token)
        with self.assertRaises(NotFound):
            self.result(token)
        self.assertIsNone(self.session[QA_RESULT_KEY])

    def test_the_tokens_cannot_be_guessed(self):
        self.run_script()
        first = self.token()
        self.run_script()
        self.assertNotEqual(first, self.token())
        self.assertGreaterEqual(len(first), 20)

    def test_only_the_last_result_is_kept(self):
        self.run_script()
        first = self.token()
        self.run_script(result=("text/html", "<p>second</p>"))
        with self.assertRaises(NotFound):
            self.result(first)
        body, response = self.result()
        self.assertIn("<p>second</p>", body)

    def test_inline_is_off_by_default(self):
        self.assertFalse(ReportekEngine.qa_return_inline)
        # ignored: the page of the result, its output in the frame
        body = self.run_script(return_inline=1)
        self.assertIsNone(body)
        self.assertEqual(self.request.RESPONSE.redirected, "note")
        self.assertIn('<iframe class="framed-page"', self.session["note_text"])
        self.assertEqual(self.request.RESPONSE.headers, {})

    def test_inline_0_from_a_url_is_off(self):
        self.engine.qa_return_inline = True
        self.assertIsNone(self.run_script(return_inline="0"))
        self.assertEqual(self.request.RESPONSE.redirected, "note")

    def test_the_output_asked_for_inline_is_sent_in_a_sandbox(self):
        self.engine.qa_return_inline = True
        self.request.get = Mock(
            side_effect=lambda name, default=None: (
                self.envelope.runQAScript if name == "PUBLISHED" else default
            )
        )
        body = self.run_script(return_inline=1)
        self.assertEqual(body, OUTPUT)
        self.assertEqual(
            self.request.RESPONSE.getHeader("Content-Security-Policy"),
            "sandbox allow-scripts allow-forms allow-popups"
            " allow-popups-to-escape-sandbox allow-modals allow-downloads",
        )
        self.assertEqual(self.request.RESPONSE.getHeader("Content-Type"), "text/html")
        self.assertNotIn(QA_RESULT_KEY, self.session)

    def test_the_output_a_page_asks_for_inline_leaves_its_headers(self):
        self.engine.qa_return_inline = True
        body = self.run_script(return_inline=1)
        self.assertEqual(body, OUTPUT)
        self.assertEqual(self.request.RESPONSE.headers, {})

    def test_without_a_qa_application(self):
        with patch.object(qa, "get_qa_application", return_value=None):
            self.assertIsNone(self.envelope.runQAScript("data.xml", "42", self.request))
            self.assertEqual(self.session["note_title"], "Error")
            self.assertEqual(self.request.RESPONSE.redirected, "note")
            self.engine.qa_return_inline = True
            self.assertEqual(
                self.envelope.runQAScript(
                    "data.xml", "42", self.request, return_inline=1
                ),
                "System error.",
            )

    def test_the_result_for_the_envelope_is_titled_so(self):
        with patch.object(qa, "get_qa_application", return_value=Mock()), patch.object(
            qa, "run_qa_script", return_value=("xml", ["text/html", qa.QAResult("ok")])
        ):
            self.envelope.runQAScript("xml", "42", self.request)
        self.assertEqual(self.session["note_title"], "QA result for envelope")
        self.assertIn("This page is only temporary", self.session["note_tip"])

    def test_an_empty_result_is_an_error(self):
        with patch.object(qa, "get_qa_application", return_value=Mock()), patch.object(
            qa, "run_qa_script", return_value=("data.xml", [])
        ):
            self.envelope.runQAScript("data.xml", "<42>", self.request)
        self.assertEqual(self.session["note_title"], "Error")
        self.assertIn(
            "empty result running script_id: &lt;42&gt;", self.session["note_text"]
        )

    def test_an_error_building_the_result_page_is_shown_as_one(self):
        with patch.object(qa, "get_qa_application", return_value=Mock()), patch.object(
            qa, "run_qa_script", return_value=("xml", ["text/html", qa.QAResult("ok")])
        ), patch.object(
            EnvelopeRemoteServicesManager,
            "_qa_result_frame",
            side_effect=ValueError("frame"),
        ):
            self.assertIsNone(self.envelope.runQAScript("xml", "42", self.request))
        self.assertEqual(self.session["note_title"], "Error")
        self.assertIn("error: frame", self.session["note_text"])
        self.assertNotIn("note_tip", self.session)
        self.assertEqual(self.request.RESPONSE.redirected, "note")

    def failing(self, error, **kwargs):
        with patch.object(qa, "get_qa_application", return_value=Mock()), patch.object(
            qa, "run_qa_script", side_effect=error
        ):
            return self.envelope.runQAScript("data.xml", "42", self.request, **kwargs)

    def test_an_error_is_shown_on_the_note_page(self):
        self.assertIsNone(self.failing(ValueError("<b>boom</b>")))
        self.assertEqual(self.session["note_title"], "Error")
        self.assertIn("error: &lt;b&gt;boom&lt;/b&gt;", self.session["note_text"])
        self.assertEqual(self.request.RESPONSE.redirected, "note")

    def test_an_error_asked_for_inline_is_returned(self):
        self.engine.qa_return_inline = True
        body = self.failing(ValueError("<b>boom</b>"), return_inline=1)
        self.assertEqual(
            body,
            "The operation could not be completed because of the following"
            " error: &lt;b&gt;boom&lt;/b&gt;",
        )
        self.assertNotIn("note_title", self.session)

    def test_a_user_who_cannot_view_the_file_is_refused(self):
        from AccessControl import Unauthorized

        refused = Unauthorized("no")
        with self.assertRaises(Unauthorized):
            self.failing(refused)
        self.assertNotIn("note_title", self.session)


class ReturnInlineSettingTest(WorkflowTestBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.engine._manage_properties = Mock(return_value="page")

    def save(self, **form):
        request = self.engine.REQUEST
        request.set("rdf_export_envs_age", "")
        request["REQUEST_METHOD"] = "POST"
        request.form.update(form)
        for key, value in form.items():
            request.set(key, value)
        self.engine.manage_properties()

    def test_saved_from_the_properties_page(self):
        self.assertFalse(self.engine.qa_return_inline)
        self.save(qa_return_inline="on")
        self.assertIs(self.engine.qa_return_inline, True)
        # a checkbox that is not checked is not sent
        self.engine.REQUEST.form.pop("qa_return_inline")
        self.engine.REQUEST.set("qa_return_inline", None)
        self.save()
        self.assertIs(self.engine.qa_return_inline, False)

    def test_on_the_properties_page(self):
        with open(ReportekEngine._manage_properties.filename) as f:
            page = f.read()
        self.assertIn('name="qa_return_inline"', page)
