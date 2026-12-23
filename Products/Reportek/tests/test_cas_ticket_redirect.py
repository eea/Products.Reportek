"""After a CAS login with the ticket in the URL of a page a browser shows, the
browser is sent to that URL without the ticket, before the page is published:
the ticket does not stay in the address bar, the history or the Referer of
what follows, and the page runs once."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from zExceptions import Redirect

from Products.Reportek.ReportekCASPlugin import (
    TICKET_REDIRECT,
    ReportekCASAssertion,
    ReportekCASPlugin,
    ReportekCASPrincipal,
    redirect_without_ticket,
)
from Products.Reportek.session import ZopeBeakerSessionWrapper

from .testReportekCASPlugin import DummyRequest, DummySession

PAGE = "https://bdr.example/fgases/de/envelope"
NAVIGATION = {"Sec-Fetch-Mode": "navigate", "Accept": "text/html"}


class Request(DummyRequest):
    def __init__(self, headers=(), **data):
        ticket = data.pop("ticket", None)
        session = data.pop("session", None)
        super().__init__(session=session, ticket=ticket)
        self._data.update(data)
        self.headers = dict(headers)
        self.other = {}

    def getHeader(self, name, default=None):
        return self.headers.get(name, default)

    def set(self, key, value):
        self.other[key] = value
        self._data[key] = value


class MarkTest(unittest.TestCase):
    def setUp(self):
        self.plugin = ReportekCASPlugin("eCas")
        self.plugin.serviceUrl = "https://bdr.example/"
        self.plugin._isBdrDeployment = lambda: True
        assertion = ReportekCASAssertion(
            ReportekCASPrincipal("user.one", ecas_id="ecas-1", plugin=self.plugin)
        )
        self.plugin.validateServiceTicket = lambda service, ticket: assertion

    def login(
        self,
        ticket="ST-1",
        method="GET",
        query="a=1&ticket=ST-1&b=2",
        headers=NAVIGATION,
        session=True,
    ):
        request = Request(
            headers=headers,
            ticket=ticket,
            session=ZopeBeakerSessionWrapper(DummySession()) if session else None,
            REQUEST_METHOD=method,
            ACTUAL_URL=PAGE,
            QUERY_STRING=query,
        )
        credentials = self.plugin.extractCredentials(request)
        return credentials, request.other.get(TICKET_REDIRECT)

    def test_the_page_without_the_ticket(self):
        credentials, url = self.login()
        self.assertEqual(credentials["login"], "ecas-1")
        self.assertEqual(url, PAGE + "?a=1&b=2")

    def test_the_ticket_alone(self):
        self.assertEqual(self.login(query="ticket=ST-1")[1], PAGE)

    def test_head_too(self):
        self.assertEqual(self.login(method="HEAD")[1], PAGE + "?a=1&b=2")

    def test_a_browser_without_fetch_metadata(self):
        url = self.login(headers={"Accept": "text/html,application/xhtml+xml"})[1]
        self.assertEqual(url, PAGE + "?a=1&b=2")

    def test_not_a_form_that_was_sent(self):
        credentials, url = self.login(method="POST")
        self.assertEqual(credentials["login"], "ecas-1")
        self.assertIsNone(url)

    def test_not_what_a_page_loads(self):
        # a frame, a script... of the page: not what the user goes to
        for headers in ({"Sec-Fetch-Mode": "cors"}, {"Accept": "*/*"}, {}):
            self.assertIsNone(self.login(headers=headers)[1], headers)

    def test_not_a_proxy_ticket_of_a_service(self):
        self.plugin.acceptAnyProxy = True
        credentials, url = self.login(ticket="PT-1")
        self.assertEqual(credentials["login"], "ecas-1")
        self.assertIsNone(url)

    def test_not_without_a_session_to_keep_the_login(self):
        # the next request would have neither the ticket nor the login
        self.plugin.useSession = False
        self.assertIsNone(self.login()[1])
        self.plugin.useSession = True
        self.assertIsNone(self.login(session=False)[1])

    def test_not_without_the_url_of_the_page(self):
        request = Request(
            headers=NAVIGATION,
            ticket="ST-1",
            session=ZopeBeakerSessionWrapper(DummySession()),
            REQUEST_METHOD="GET",
        )
        self.assertEqual(self.plugin.extractCredentials(request)["login"], "ecas-1")
        self.assertNotIn(TICKET_REDIRECT, request.other)

    def test_not_when_the_ticket_is_refused(self):
        def refuse(service, ticket):
            raise ValueError("refused")

        self.plugin.validateServiceTicket = refuse
        credentials, url = self.login()
        self.assertIsNone(credentials)
        self.assertIsNone(url)


class RedirectTest(unittest.TestCase):
    def event(self, url=None):
        other = {TICKET_REDIRECT: url} if url else {}
        return SimpleNamespace(request=SimpleNamespace(other=other))

    def test_sent_to_the_page_before_it_is_published(self):
        with patch("Products.Reportek.ReportekCASPlugin.transaction") as tm:
            event = self.event(PAGE + "?a=1")
            with self.assertRaises(Redirect) as raised:
                redirect_without_ticket(event)
        self.assertEqual(raised.exception.headers["Location"], PAGE + "?a=1")
        # what the login wrote is kept, the redirect aborts
        tm.commit.assert_called_once_with()

    def test_nothing_for_other_requests(self):
        with patch("Products.Reportek.ReportekCASPlugin.transaction") as tm:
            redirect_without_ticket(self.event())
            redirect_without_ticket(SimpleNamespace(request=SimpleNamespace()))
        tm.commit.assert_not_called()

    def test_registered_for_every_request(self):
        import os
        import xml.etree.ElementTree as ET

        import Products.Reportek

        path = os.path.join(
            os.path.dirname(Products.Reportek.__file__), "configure.zcml"
        )
        handlers = {
            (s.get("for"), s.get("handler"))
            for s in ET.parse(path).getroot().iter()
            if s.tag.endswith("subscriber")
        }
        self.assertIn(
            (
                "ZPublisher.interfaces.IPubAfterTraversal",
                ".ReportekCASPlugin.redirect_without_ticket",
            ),
            handlers,
        )
