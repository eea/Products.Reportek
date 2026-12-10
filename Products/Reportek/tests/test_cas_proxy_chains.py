"""A CAS ticket that came through proxies (a proxy ticket, which laxValidate
and proxyValidate accept) logs a user in only when its proxies are allowed:
acceptAnyProxy, or a chain of allowedProxyChains."""

import unittest
from unittest.mock import Mock, patch

from Products.Reportek.ReportekCASPlugin import ReportekCASAssertion, ReportekCASPlugin

from .testReportekCASPlugin import DummyRequest, DummySession

SERVICE = "https://bdr.example/"
PROXY_A = "https://proxy-a.example/pgtCallback"
PROXY_B = "https://proxy-b.example/pgtCallback"


def cas_response(proxies=()):
    chain = ""
    if proxies:
        chain = "<cas:proxies>%s</cas:proxies>" % "".join(
            "<cas:proxy>%s</cas:proxy>" % proxy for proxy in proxies
        )
    return (
        '<cas:serviceResponse xmlns:cas="https://ecas.ec.europa.eu/cas/schemas">'
        "<cas:authenticationSuccess>"
        "<cas:user>ecas-id-1</cas:user><cas:moniker>user.one</cas:moniker>"
        "%s"
        "</cas:authenticationSuccess></cas:serviceResponse>" % chain
    ).encode("utf-8")


class ProxyChainTest(unittest.TestCase):
    def plugin(self, proxies=(), accept_any=False, allowed=()):
        plugin = ReportekCASPlugin("eCas")
        plugin.serviceUrl = SERVICE
        plugin.serviceValidationEndpoint = "laxValidate"
        plugin.internalMapping = False
        plugin.acceptAnyProxy = accept_any
        plugin.allowedProxyChains = allowed
        client = Mock()
        client.get_verification_response.return_value = cas_response(proxies)
        plugin._cas_client = Mock(return_value=client)
        return plugin

    def validate(self, plugin):
        return plugin.validateServiceTicket(SERVICE, "PT-1")

    def test_a_service_ticket_as_before(self):
        assertion = self.plugin().validateServiceTicket(SERVICE, "ST-1")
        self.assertIsInstance(assertion, ReportekCASAssertion)

    def test_no_proxy_by_default(self):
        plugin = self.plugin(proxies=(PROXY_A,))
        self.assertFalse(plugin.acceptAnyProxy)
        # the logging of the test runner can disable the logger: its calls
        with patch("Products.Reportek.ReportekCASPlugin.LOG") as log, self.assertRaises(
            ValueError
        ):
            self.validate(plugin)
        # the chain, to be allowed if it is a proxy of the site
        message, chain = log.warning.call_args[0]
        self.assertIn("proxy chain", message)
        self.assertEqual(chain, PROXY_A)

    def test_any_proxy_when_accepted(self):
        plugin = self.plugin(proxies=(PROXY_A, PROXY_B), accept_any=True)
        self.assertIsInstance(self.validate(plugin), ReportekCASAssertion)

    def test_an_allowed_chain(self):
        plugin = self.plugin(
            proxies=(PROXY_A, PROXY_B),
            allowed=("https://other.example/cb", " %s  %s " % (PROXY_A, PROXY_B)),
        )
        self.assertIsInstance(self.validate(plugin), ReportekCASAssertion)

    def test_only_the_whole_chain_in_its_order(self):
        for proxies in ((PROXY_B, PROXY_A), (PROXY_A,), (PROXY_A, PROXY_B, PROXY_A)):
            plugin = self.plugin(
                proxies=proxies, allowed=("%s %s" % (PROXY_A, PROXY_B),)
            )
            with self.assertRaises(ValueError, msg=proxies):
                self.validate(plugin)

    def test_the_proxy_ticket_helper(self):
        plugin = self.plugin(proxies=(PROXY_A,))
        self.assertEqual(plugin.validateProxyTicket("PT-1"), (False, None))
        plugin.acceptAnyProxy = True
        ok, assertion = plugin.validateProxyTicket("PT-1")
        self.assertTrue(ok)
        self.assertIsInstance(assertion, ReportekCASAssertion)

    def test_no_login_through_a_proxy_that_is_not_allowed(self):
        from Products.Reportek.session import ZopeBeakerSessionWrapper

        plugin = self.plugin(proxies=(PROXY_A,))
        plugin._isBdrDeployment = lambda: True
        session = ZopeBeakerSessionWrapper(DummySession())
        request = DummyRequest(session=session, ticket="PT-1")
        self.assertIsNone(plugin.extractCredentials(request))
        self.assertIsNone(session.get(plugin.CAS_ASSERTION))

    def test_the_chain_of_the_response(self):
        self.assertEqual(ReportekCASPlugin._proxy_chain(cas_response()), ())
        self.assertEqual(
            ReportekCASPlugin._proxy_chain(cas_response((PROXY_A, PROXY_B))),
            (PROXY_A, PROXY_B),
        )


class ProxyTicketWithoutChainTest(ProxyChainTest):
    def test_a_proxy_ticket_without_its_proxies_is_refused(self):
        # fail closed: proxies the CAS server lists in another way
        plugin = self.plugin()
        with self.assertRaises(ValueError):
            plugin.validateServiceTicket(SERVICE, "PT-1")
        plugin.acceptAnyProxy = True
        self.assertIsInstance(
            plugin.validateServiceTicket(SERVICE, "PT-1"), ReportekCASAssertion
        )

    def test_a_service_ticket_without_proxies(self):
        self.assertIsInstance(
            self.plugin().validateServiceTicket(SERVICE, "ST-1"),
            ReportekCASAssertion,
        )

    def test_only_the_proxies_of_the_success(self):
        response = (
            b'<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">'
            b"<cas:authenticationSuccess><cas:user>u</cas:user>"
            b"<cas:attributes><cas:proxies><cas:proxy>https://x/</cas:proxy>"
            b"</cas:proxies></cas:attributes>"
            b"</cas:authenticationSuccess></cas:serviceResponse>"
        )
        self.assertEqual(ReportekCASPlugin._proxy_chain(response), ())
