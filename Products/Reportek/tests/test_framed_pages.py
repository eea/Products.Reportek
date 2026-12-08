"""HTML that is not the site's (the output of the QA services, the HTML of a
feedback) is shown on the pages of the site in a frame, as a page of its own
in a sandbox: its scripts run, as if on a site of their own."""

import unittest
from unittest.mock import Mock, patch

from AccessControl import Unauthorized
from Acquisition import aq_base
from plone.protect.interfaces import IDisableCSRFProtection
from Testing import ZopeTestCase
from zope.interface import alsoProvides

from Products.Reportek import Converters, RepUtils, constants
from Products.Reportek.blob import OfsBlobFile
from Products.Reportek.RepUtils import (
    FRAME_SANDBOX,
    FRAMED_PAGE_POLICY,
    ISOLATED_PAGE_POLICY,
    framed_page,
    framed_page_frame,
    set_framed_page_headers,
)

from .authutils import loginAnonymous, loginUser, setupUser
from .common import BaseTest, ConfigureReportek

ZopeTestCase.installProduct("Reportek")

PAYLOAD = '<img src="x" onerror="document.body.dataset.xss=1">'
QA_OUTPUT = (
    '<div class="feedbacktext"><span id="feedbackStatus" class="INFO">OK'
    "</span><script>function toggle(divName, linkName) {}</script>"
    '<a href="javascript:toggle(\'a\', \'b\')">Show records</a>' + PAYLOAD + "</div>"
)


def context_on(site_url):
    context = Mock()
    context.getPhysicalRoot.return_value.absolute_url.return_value = site_url
    return context


class Headers:
    def __init__(self):
        self.headers = {}

    def setHeader(self, name, value):
        self.headers[name.lower()] = value

    def write(self, data):
        self.body = data


class PolicyTest(unittest.TestCase):
    def test_a_framed_page_runs_as_if_on_a_site_of_its_own(self):
        self.assertTrue(FRAMED_PAGE_POLICY.startswith(ISOLATED_PAGE_POLICY))
        self.assertNotIn("allow-same-origin", FRAMED_PAGE_POLICY)
        self.assertIn("allow-scripts", FRAMED_PAGE_POLICY)

    def test_a_link_the_user_clicks_opens_in_the_page(self):
        self.assertIn("allow-top-navigation-by-user-activation", FRAMED_PAGE_POLICY)
        self.assertNotIn(" allow-top-navigation ", FRAMED_PAGE_POLICY + " ")

    def test_the_frame_has_the_sandbox_of_the_page(self):
        self.assertEqual(
            FRAME_SANDBOX.split(), FRAMED_PAGE_POLICY.split()[1:]
        )

    def test_the_headers(self):
        response = Headers()
        set_framed_page_headers(response)
        self.assertEqual(
            response.headers,
            {
                "content-type": "text/html; charset=utf-8",
                "x-content-type-options": "nosniff",
                "content-security-policy": FRAMED_PAGE_POLICY,
            },
        )


class FramedPageTest(unittest.TestCase):
    def test_the_links_are_relative_to_the_page_it_was_shown_in(self):
        start, end = framed_page(
            context_on("https://cdr.example"), "https://cdr.example/env/fb/"
        )
        self.assertIn('<base href="https://cdr.example/env/fb/" />', start)
        self.assertTrue(start.startswith("<!DOCTYPE html>"))

    def test_the_styles_and_the_script_of_the_site(self):
        start, end = framed_page(context_on("https://cdr.example"), "/")
        self.assertIn(
            'href="https://cdr.example/++resource++static/eionet/screen.css"',
            start,
        )
        self.assertIn('href="/styles/eionet2007.css"', start)
        self.assertIn(
            '<script type="text/javascript" '
            'src="https://cdr.example/++resource++static/framed_page.js">',
            end,
        )
        self.assertTrue(end.endswith("</body></html>"))

    def test_the_urls_are_escaped(self):
        start, end = framed_page(
            context_on('https://cdr.example/"><x'), 'https://e/"><script>/'
        )
        self.assertNotIn('"><x', start + end)
        self.assertNotIn('"><script>', start)

    def test_the_frame(self):
        frame = framed_page_frame(
            context_on("https://cdr.example"),
            'https://cdr.example/fb/framed_content?a=1&b="2"',
            title="Feedback",
        )
        self.assertIn(
            'src="https://cdr.example/fb/framed_content?a=1&amp;b=&quot;2&quot;"',
            frame,
        )
        self.assertIn('sandbox="{}"'.format(FRAME_SANDBOX), frame)
        self.assertIn('class="framed-page"', frame)
        self.assertIn('title="Feedback"', frame)
        self.assertIn(
            'src="https://cdr.example/++resource++static/framed_page_host.js"',
            frame,
        )


class FeedbackFrameTest(BaseTest, ConfigureReportek):
    def afterSetUp(self):
        super().afterSetUp()
        from AccessControl import getSecurityManager

        self.login()
        self.app.REQUEST["AUTHENTICATED_USER"] = getSecurityManager().getUser()
        alsoProvides(self.app.REQUEST, IDisableCSRFProtection)
        self.createStandardDependencies()
        self.createStandardCollection()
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
        self.envelope.manage_addProduct["Reportek"].manage_addFeedback(
            "AutomaticQA_1", "QA", "", "", "WorkflowEngine/begin_end", 1
        )
        self.feedback = self.envelope.AutomaticQA_1
        # as the QA applications store it
        self.feedback.feedbacktext = QA_OUTPUT
        self.feedback.content_type = "text/html;charset=UTF-8"

    def deployment(self, name):
        return patch.object(
            type(aq_base(self.app.ReportekEngine)),
            "getDeploymentType",
            Mock(return_value=name),
        )

    def test_the_page_shows_the_html_in_a_frame_only(self):
        with self.deployment("CDR"):
            page = self.feedback.index_html()
        self.assertNotIn(PAYLOAD, page)
        self.assertNotIn("function toggle", page)
        self.assertIn('<iframe class="framed-page"', page)
        self.assertIn(self.feedback.absolute_url() + "/framed_content", page)
        self.assertIn('sandbox="{}"'.format(FRAME_SANDBOX), page)

    def test_in_bdr_too(self):
        with self.deployment("BDR"):
            page = self.feedback.index_html()
        self.assertNotIn(PAYLOAD, page)
        self.assertIn('<iframe class="framed-page"', page)

    def test_html_without_its_type_is_framed_too(self):
        self.feedback.content_type = "text/plain"
        self.feedback.feedbacktext = PAYLOAD
        with self.deployment("CDR"):
            page = self.feedback.index_html()
        self.assertNotIn(PAYLOAD, page)
        self.assertIn('<iframe class="framed-page"', page)

    def test_plain_text_is_shown_as_text(self):
        self.feedback.content_type = "text/plain"
        self.feedback.feedbacktext = "a & b"
        with self.deployment("CDR"):
            page = self.feedback.index_html()
        self.assertIn("a &amp; b", page)
        self.assertNotIn("<iframe", page)

    def test_the_framed_page_has_the_html_as_it_is(self):
        request = self.app.REQUEST
        with self.deployment("CDR"):
            body = self.feedback.framed_content(request)
        self.assertIn(QA_OUTPUT, body)
        self.assertIn(
            '<base href="{}/" />'.format(self.feedback.absolute_url()), body
        )
        self.assertEqual(
            request.RESPONSE.getHeader("Content-Security-Policy"),
            FRAMED_PAGE_POLICY,
        )
        self.assertEqual(
            request.RESPONSE.getHeader("X-Content-Type-Options"), "nosniff"
        )
        self.assertTrue(
            request.RESPONSE.getHeader("Content-Type").startswith("text/html")
        )

    def test_in_bdr_the_framed_page_has_the_messages_translated(self):
        with self.deployment("BDR"), patch.object(
            type(aq_base(self.feedback)),
            "renderFeedbacktext",
            Mock(return_value="<p>translated</p>"),
        ):
            body = self.feedback.framed_content(self.app.REQUEST)
        self.assertIn("<p>translated</p>", body)
        self.assertNotIn(PAYLOAD, body)

    def test_the_feedback_on_a_page_of_its_own_is_in_the_sandbox(self):
        response = Headers()
        body = self.feedback.compileFeedbacktext(Mock(RESPONSE=response))
        self.assertEqual(body, QA_OUTPUT)
        self.assertEqual(
            response.headers["content-security-policy"], ISOLATED_PAGE_POLICY
        )
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_a_restricted_feedback_is_not_shown_to_anonymous(self):
        # the envelope, and so its feedback, is public
        self.envelope.manage_permission("View", ["Anonymous"], acquire=1)
        adder = self.envelope.manage_addProduct["Reportek"]
        adder.manage_addFeedback(
            "AutomaticQA_2", "QA", "", "", "WorkflowEngine/begin_end", 1
        )
        for feedback in (self.feedback, self.envelope.AutomaticQA_2):
            feedback._setObject("qa-output", OfsBlobFile("qa-output"))
        self.feedback.manage_restrictFeedback()

        def paths(feedback_id):
            return [
                feedback_id + "/framed_content",
                feedback_id + "/compileFeedbacktext",
                feedback_id + "/qa-output/framed_content",
                feedback_id + "/qa-output/view",
            ]

        user = setupUser(self.app, "reviewer", ["Manager"])
        loginUser(user, self.app)
        for path in paths("AutomaticQA_1"):
            self.envelope.restrictedTraverse(path)
        loginAnonymous()
        for path in paths("AutomaticQA_2"):
            self.envelope.restrictedTraverse(path)
        for path in paths("AutomaticQA_1"):
            with self.assertRaises(Unauthorized, msg=path):
                self.envelope.restrictedTraverse(path)


class AttachmentFrameTest(BaseTest, ConfigureReportek):
    def afterSetUp(self):
        super().afterSetUp()
        self.blob = OfsBlobFile("qa-output")
        self.app._setObject("qa-output", self.blob)
        self.blob = self.app["qa-output"]

    def store(self, content_type, data):
        self.blob.data_file.content_type = content_type
        with self.blob.data_file.open("wb", orig_size=len(data)) as handle:
            handle.write(data)

    def test_the_view_of_a_page_shows_it_in_a_frame_only(self):
        self.store("text/html", PAYLOAD.encode("utf-8"))
        with patch.object(
            OfsBlobFile, "_view_tmpl", Mock(side_effect=lambda content: content)
        ):
            page = self.blob.view(self.app.REQUEST, self.app.REQUEST.RESPONSE)
        self.assertNotIn(PAYLOAD, page)
        self.assertIn('<iframe class="framed-page"', page)
        self.assertIn(self.blob.absolute_url() + "/framed_content", page)

    def test_the_framed_page_has_the_html_as_it_is(self):
        self.store("text/html", PAYLOAD.encode("utf-8"))
        response = self.app.REQUEST.RESPONSE
        body = b"".join(self.blob.framed_content(self.app.REQUEST, response))
        self.assertIn(PAYLOAD.encode("utf-8"), body)
        self.assertIn(
            '<base href="{}/" />'.format(self.blob.absolute_url()).encode(), body
        )
        self.assertEqual(
            response.getHeader("Content-Security-Policy"), FRAMED_PAGE_POLICY
        )

    def test_the_framed_page_of_a_file_that_is_not_a_page_is_the_file(self):
        self.store("application/pdf", b"%PDF-1.4")
        response = self.app.REQUEST.RESPONSE
        with patch.object(
            RepUtils, "framed_page", Mock(side_effect=AssertionError)
        ):
            body = self.blob.framed_content(self.app.REQUEST, response)
        self.assertEqual(body.read(), b"%PDF-1.4")
        body.close()
        self.assertEqual(response.getHeader("Content-Type"), "application/pdf")
        self.assertIsNone(response.getHeader("Content-Security-Policy"))
