"""CAS tickets are checked only for services on the allowed hosts."""

import unittest
from unittest.mock import Mock, patch

from Products.Reportek.ReportekCASPlugin import ReportekCASPlugin


class CASServiceHostTest(unittest.TestCase):
    def plugin(self, hosts):
        plugin = ReportekCASPlugin("eCas")
        plugin.allowedServiceHosts = hosts
        plugin._cas_client = Mock(side_effect=AssertionError("asked CAS"))
        return plugin

    def test_without_hosts_any_service_is_checked(self):
        plugin = self.plugin(())
        plugin._checkServiceHost("https://elsewhere.example/x")

    def test_a_service_on_another_host_is_refused(self):
        plugin = self.plugin(("bdr.eionet.europa.eu",))
        with self.assertRaises(ValueError):
            plugin.validateServiceTicket("https://evil.example/x", "ST-1")
        with self.assertRaises(ValueError):
            plugin.validateServiceTicket("", "ST-1")

    def test_a_service_on_an_allowed_host_is_asked(self):
        plugin = self.plugin(("BDR.eionet.europa.eu ", "localhost:8080"))
        plugin._checkServiceHost("https://bdr.eionet.europa.eu/fgases?a=1")
        plugin._checkServiceHost("http://localhost:8080/")
        with self.assertRaises(ValueError):
            plugin._checkServiceHost("http://localhost/")

    def test_the_property_can_be_edited(self):
        ids = [p["id"] for p in ReportekCASPlugin._properties]
        self.assertIn("allowedServiceHosts", ids)

    def test_port_and_case(self):
        plugin = self.plugin(("BDR.example.eu", "bdr.example.eu:8443"))
        plugin._checkServiceHost("https://bdr.EXAMPLE.eu/x")
        plugin._checkServiceHost("https://bdr.example.eu:8443/x")
        for url in (
            "https://bdr.example.eu:443/x",  # write hosts without the default port
            "https://user@bdr.example.eu/x",
            "https://bdr.example.eu.evil.example/x",
        ):
            with self.assertRaises(ValueError, msg=url):
                plugin._checkServiceHost(url)

    def test_a_configured_service_url_is_not_checked(self):
        # the service is then not taken from the request
        plugin = self.plugin(("bdr.example.eu",))
        plugin.serviceUrl = "https://login-return.example.eu/"
        plugin._checkServiceHost("https://login-return.example.eu/")

    def test_a_refused_ticket_leaves_the_request_anonymous(self):
        plugin = self.plugin(("bdr.example.eu",))
        request = Mock()
        request.form = {"ticket": "ST-1"}
        with patch.object(
            ReportekCASPlugin, "_isBdrDeployment", return_value=True
        ), patch.object(
            ReportekCASPlugin, "_getRequestSession", return_value=None
        ), patch.object(
            ReportekCASPlugin, "getService", return_value="https://evil.example/x"
        ):
            self.assertIsNone(plugin.extractCredentials(request))
        # refused before CAS is asked about the ticket
        plugin._cas_client.assert_not_called()
