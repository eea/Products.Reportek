"""HTTP Basic credentials are ignored on the requests a browser makes for a
page of another site or of no site (a page shown in a sandbox)."""

import io
import os
import unittest
from xml.etree import ElementTree

from Testing import ZopeTestCase as ztc
from zope.component import getGlobalSiteManager, provideHandler
from ZPublisher.HTTPRequest import HTTPRequest
from ZPublisher.HTTPResponse import HTTPResponse
from ZPublisher.interfaces import IPubBeforeAbort, IPubStart
from ZPublisher.pubevents import PubStart

import Products.Reportek
from Products.Reportek.basic_auth_guard import (
    drop_foreign_basic_credentials,
    is_foreign_browser_request,
    refuse_without_challenge,
)

BASIC = "Basic YWRtaW46c2VjcmV0"  # admin:secret  betterleaks:allow (test fixture)


def request(method="GET", auth=BASIC, **headers):
    env = {"SERVER_NAME": "nohost", "SERVER_PORT": "80", "REQUEST_METHOD": method}
    if auth:
        env["HTTP_AUTHORIZATION"] = auth
    for name, value in headers.items():
        env["HTTP_" + name.upper().replace("-", "_")] = value
    req = HTTPRequest(io.BytesIO(b""), env, HTTPResponse())
    req.processInputs()
    return req


def kept(req):
    drop_foreign_basic_credentials(PubStart(req))
    return req._authUserPW()


class RuleTest(unittest.TestCase):
    def test_services_keep_their_credentials(self):
        # requests, curl: no browser headers
        for method in ("GET", "POST", "PUT", "DELETE"):
            self.assertEqual(kept(request(method)), ("admin", "secret"), method)

    def test_the_users_own_requests_keep_them(self):
        for headers in (
            {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"},
            {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "no-cors"},
            {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"},
            {"Origin": "http://nohost", "Sec-Fetch-Site": "same-origin"},
        ):
            self.assertEqual(kept(request("POST", **headers)), ("admin", "secret"))

    def test_following_a_link_from_another_site_keeps_them(self):
        for dest in ("document", None):
            headers = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
            if dest:
                headers["Sec-Fetch-Dest"] = dest
            for method in ("GET", "HEAD"):
                self.assertEqual(
                    kept(request(method, **headers)), ("admin", "secret"), dest
                )

    def test_frames_of_another_site_are_anonymous(self):
        for dest in ("iframe", "frame", "object", "embed"):
            req = request(
                **{
                    "Sec-Fetch-Site": "cross-site",
                    "Sec-Fetch-Mode": "navigate",
                    "Sec-Fetch-Dest": dest,
                }
            )
            self.assertIsNone(kept(req), dest)

    def test_other_sites_of_the_same_site_keep_them(self):
        # the webforms, on another host of the same site, call with CORS
        req = request(
            "POST", **{"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors"}
        )
        self.assertEqual(kept(req), ("admin", "secret"))

    def test_browsers_without_fetch_metadata(self):
        vhost = "/VirtualHostBase/https/cdr.eionet.europa.eu:443/VirtualHostRoot/x"
        for origin, path, expected in (
            ("https://evil.example", None, None),
            ("http://nohost", None, ("admin", "secret")),
            ("https://evil.example", vhost, None),
            ("https://cdr.eionet.europa.eu", vhost, ("admin", "secret")),
            ("https://webforms.eionet.europa.eu", vhost, ("admin", "secret")),
        ):
            req = request("POST", Origin=origin)
            if path:
                req.other["PATH_INFO"] = path
            self.assertEqual(kept(req), expected, (origin, path))

    def test_origin_null_from_the_site_itself_keeps_them(self):
        req = request("POST", Origin="null", **{"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(kept(req), ("admin", "secret"))

    def test_a_retried_request_is_anonymous_too(self):
        # the retry is made from the headers the request came with
        req = request("POST", Origin="null")
        kept(req)
        retried = req.retry()
        self.assertEqual(retried._auth, BASIC)
        self.assertIsNone(kept(retried))

    def test_requests_of_a_page_in_a_sandbox_are_anonymous(self):
        for method, headers in (
            ("POST", {"Origin": "null", "Sec-Fetch-Mode": "navigate"}),
            ("GET", {"Origin": "null", "Sec-Fetch-Mode": "cors"}),
            ("POST", {"Origin": "NULL "}),
            ("POST", {"Origin": "null", "Sec-Fetch-Site": "cross-site"}),
        ):
            self.assertIsNone(kept(request(method, **headers)), headers)

    def test_requests_another_site_makes_are_anonymous(self):
        for method, mode in (
            ("GET", "no-cors"),  # img, script
            ("GET", "cors"),  # fetch
            ("POST", "cors"),
            ("POST", "navigate"),  # a form of another site
            ("GET", ""),
        ):
            req = request(
                method, **{"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": mode}
            )
            self.assertIsNone(kept(req), (method, mode))

    def test_other_credentials_are_left_alone(self):
        req = request(auth="Bearer abc", Origin="null")
        drop_foreign_basic_credentials(PubStart(req))
        self.assertEqual(req._auth, "Bearer abc")
        req = request(auth=None, Origin="null")
        drop_foreign_basic_credentials(PubStart(req))
        self.assertIsNone(req._auth)

    def test_site_of_a_host(self):
        from Products.Reportek.basic_auth_guard import _site

        for host, site in (
            ("cdr.eionet.europa.eu:443", "europa.eu"),
            ("CDR.Eionet.Europa.EU.", "europa.eu"),
            ("localhost:8080", "localhost"),
            ("10.0.0.1:8080", "10.0.0.1"),
            ("[::1]:8080", "[::1]"),
        ):
            self.assertEqual(_site(host), site, host)

    def test_rule(self):
        self.assertFalse(is_foreign_browser_request(request()))
        self.assertTrue(is_foreign_browser_request(request(Origin="null")))

    def test_registered_for_the_start_of_publishing(self):
        path = os.path.join(
            os.path.dirname(Products.Reportek.__file__), "configure.zcml"
        )
        subscribers = {
            (e.get("for"), e.get("handler"))
            for e in ElementTree.parse(path).getroot()
            if e.tag.endswith("}subscriber")
        }
        self.assertIn(
            (
                "ZPublisher.interfaces.IPubStart",
                ".basic_auth_guard.drop_foreign_basic_credentials",
            ),
            subscribers,
        )
        self.assertIn(
            (
                "ZPublisher.interfaces.IPubBeforeAbort",
                ".basic_auth_guard.refuse_without_challenge",
            ),
            subscribers,
        )


class PublishedTest(ztc.FunctionalTestCase):
    """Through the publisher, as the browser sends the request."""

    def afterSetUp(self):
        self.app.acl_users.userFolderAddUser("admin", "secret", ["Manager"], [])
        provideHandler(drop_foreign_basic_credentials, (IPubStart,))
        provideHandler(refuse_without_challenge, (IPubBeforeAbort,))

    def beforeTearDown(self):
        getGlobalSiteManager().unregisterHandler(
            drop_foreign_basic_credentials, (IPubStart,)
        )
        getGlobalSiteManager().unregisterHandler(
            refuse_without_challenge, (IPubBeforeAbort,)
        )

    def status(self, method="GET", **headers):
        env = {"HTTP_" + k.upper().replace("-", "_"): v for k, v in headers.items()}
        return self.publish(
            "/manage_main", basic="admin:secret", env=env, request_method=method
        ).getStatus()

    def test_a_service_is_the_user(self):
        self.assertEqual(self.status(), 200)

    def test_a_link_from_another_site_is_the_user(self):
        self.assertEqual(
            self.status(
                **{"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
            ),
            200,
        )

    def test_a_page_in_a_sandbox_is_anonymous(self):
        self.assertNotEqual(self.status("POST", Origin="null"), 200)

    def test_another_site_is_anonymous(self):
        self.assertNotEqual(
            self.status(
                **{"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}
            ),
            200,
        )

    def test_another_site_is_not_asked_for_credentials(self):
        env = {"HTTP_SEC_FETCH_SITE": "cross-site", "HTTP_SEC_FETCH_MODE": "no-cors"}
        response = self.publish("/manage_main", basic="admin:secret", env=env)
        self.assertEqual(response.getStatus(), 403)
        self.assertIsNone(response.getHeader("WWW-Authenticate"))
        # without the guard dropping them, a request is asked for them
        response = self.publish("/manage_main")
        self.assertEqual(response.getStatus(), 401)
        self.assertTrue(response.getHeader("WWW-Authenticate"))

    def test_a_frame_of_another_site_is_anonymous(self):
        self.assertNotEqual(
            self.status(
                **{
                    "Sec-Fetch-Site": "cross-site",
                    "Sec-Fetch-Mode": "navigate",
                    "Sec-Fetch-Dest": "iframe",
                }
            ),
            200,
        )
