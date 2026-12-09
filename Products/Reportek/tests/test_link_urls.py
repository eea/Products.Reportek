"""Hyperlinks and referrals link only to safe URLs."""

import re
import unittest
from unittest.mock import Mock

from zExceptions import BadRequest

from Products.Reportek import RepUtils
from Products.Reportek.Hyperlink import ReportHyperlink, manage_addHyperlink
from Products.Reportek.Referral import Referral

from .common import BaseTest, ConfigureReportek
from .test_workflow_roles import WorkflowTestBase
from .utils import create_temp_reposit


class LinkURLTest(unittest.TestCase):
    SAFE = (
        "http://example.com/a",
        "HTTPS://example.com",
        "ftp://example.com/file",
        "mailto:someone@example.com",
        "relative/path",
        "/absolute/path",
        "../up",
        "?q=1",
        "#anchor",
        "www.example.com",
        "page.html?a=b:c",
    )
    UNSAFE = (
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        " javascript:alert(1)",
        "java\tscript:alert(1)",
        "java\nscript:alert(1)",
        "\x01javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "\x00javascript:alert(1)",
    )

    def test_safe_links(self):
        for url in self.SAFE:
            self.assertTrue(RepUtils.is_safe_link_url(url), url)

    def test_unsafe_links(self):
        for url in self.UNSAFE:
            self.assertFalse(RepUtils.is_safe_link_url(url), repr(url))

    def test_check_refuses_unsafe_links(self):
        for url in self.UNSAFE:
            with self.assertRaises(BadRequest, msg=repr(url)):
                RepUtils.check_link_url(url)
        self.assertEqual(RepUtils.check_link_url(""), "")

    def test_hyperlinks(self):
        container = Mock()
        with self.assertRaises(BadRequest):
            manage_addHyperlink(container, "", "", "javascript:alert(1)")
        container._setObject.assert_not_called()
        link = ReportHyperlink("link", "", "http://example.com")
        with self.assertRaises(BadRequest):
            link.manage_editHyperlink("", "javascript:alert(1)")
        self.assertEqual(link.hyperlinkurl, "http://example.com")
        self.assertEqual(link.safe_hyperlinkurl(), "http://example.com")
        # a link saved before is not shown as a link
        link.hyperlinkurl = "javascript:alert(1)"
        self.assertEqual(link.safe_hyperlinkurl(), "")

    def test_referrals(self):
        referral = Referral.__new__(Referral)
        referral.referral_url = "http://example.com"
        for method in (referral.manage_changeReferral, referral.manage_editReferral):
            with self.assertRaises(BadRequest):
                method(
                    title="t",
                    descr="",
                    referral_url="javascript:alert(1)",
                    year="",
                    endyear="",
                    partofyear="",
                    country="",
                    locality="",
                )
        self.assertEqual(referral.referral_url, "http://example.com")
        self.assertEqual(referral.safe_referral_url(), "http://example.com")
        referral.referral_url = "javascript:alert(1)"
        self.assertEqual(referral.safe_referral_url(), "")

    def test_values_that_are_not_text(self):
        for value in (None, 1, ["http://example.com"]):
            self.assertFalse(RepUtils.is_safe_link_url(value), repr(value))

    def test_a_full_width_colon_is_no_scheme(self):
        # browsers read it as a relative URL: harmless, and kept as such
        self.assertTrue(RepUtils.is_safe_link_url("javascript\uff1aalert(1)"))

    def test_the_properties_form(self):
        link = ReportHyperlink("link", "", "http://example.com")
        with self.assertRaises(BadRequest):
            link.manage_changeProperties(hyperlinkurl="javascript:alert(1)")
        self.assertEqual(link.hyperlinkurl, "http://example.com")
        link.manage_changeProperties(hyperlinkurl="https://example.org")
        self.assertEqual(link.hyperlinkurl, "https://example.org")


class HyperlinkRDFTest(WorkflowTestBase):
    """The envelope's RDF lists its hyperlinks, with their URL encoded."""

    def test_hyperlinks_are_in_the_rdf(self):
        self.create_envelope()
        self.env.manage_addProduct["Reportek"].manage_addHyperlink(
            id="link", hyperlinkurl='http://example.com/a?b="x"&c=<d>'
        )
        chunks = self.env.get_custom_cobjs_rdf_meta()
        [chunk] = [c for c in chunks if "example.com" in c]
        self.assertIn(
            '<File rdf:about="http://example.com/a?b=&quot;x&quot;&amp;c=&lt;d&gt;">',
            chunk,
        )


class AddHyperlinkFormTest(BaseTest, ConfigureReportek):
    """The page to add a hyperlink, in a released envelope: its "back" link
    goes to the envelope, whatever the request says it came from."""

    def afterSetUp(self):
        super().afterSetUp()
        self._cleanup_temp_reposit = create_temp_reposit()
        self.createStandardDependencies()
        self.createStandardCollection()
        self.envelope = self.createStandardEnvelope()
        self.envelope.released = 1

    def beforeTearDown(self):
        self._cleanup_temp_reposit()

    def test_back_to_the_envelope(self):
        request = self.envelope.REQUEST
        for referer in ("https://elsewhere.example/page", "javascript:alert(1)", None):
            with self.subTest(referer=referer):
                if referer is None:
                    request.environ.pop("HTTP_REFERER", None)
                else:
                    request.environ["HTTP_REFERER"] = referer
                page = self.envelope.manage_addHyperlinkForm()
                links = re.findall(r'<a href="([^"]*)">back</a>', page)
                self.assertEqual(links, [self.envelope.absolute_url()])
