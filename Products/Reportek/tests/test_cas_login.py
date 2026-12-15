"""EU Login from the site: the login URL asks EU Login for the minimum
authentication level of the eCas plugin; the scripts of /Login call the
plugin, which checks the page to go back to; a login weaker than the minimum
gets a page that says so, with a link to log in again."""

import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from Products.PythonScripts.PythonScript import manage_addPythonScript
from Products.Reportek.config import DEPLOYMENT_BDR
from Products.Reportek.constants import ECAS_ID, ENGINE_ID, MIGRATION_ID
from Products.Reportek.ReportekCASPlugin import (
    LEVEL_REQUIRED_PAGE,
    TICKET_REDIRECT,
    AuthenticationLevelTooLow,
    CASClient,
    ReportekCASAssertion,
    ReportekCASPlugin,
    ReportekCASPrincipal,
)
from Products.Reportek.updates import u20261215_ecas_plugin_login as migration

from .common import BaseTest

# python-cas is installed on BDR only (the bdr-cas extra)
needs_python_cas = unittest.skipIf(CASClient is None, "python-cas is not installed")

EU_LOGIN = "https://eulogin.example/cas"
SITE = "https://bdr.example"
# the scripts of /Login before the update
OLD_LOGIN = """request = container.REQUEST
plugin = container.acl_users.eCas
if plugin.casServerUrlPrefix:
    url = plugin.getLoginURL() + '?service=' + plugin.getService()
    request.RESPONSE.setCookie('came_from_cookie', came_from, path='/')
    request.RESPONSE.redirect(url, lock=1)
"""
OLD_LOGOUT = """request = container.REQUEST
request.RESPONSE.redirect(container.acl_users.eCas.getLogoutURL())
"""


def query(url):
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


class CASLoginBase(BaseTest):
    def afterSetUp(self):
        super().afterSetUp()
        # the test site's user folder holds no objects: the plugin as its
        # attribute, so that acl_users/eCas finds it
        setattr(self.app.acl_users, ECAS_ID, ReportekCASPlugin(ECAS_ID))
        self.plugin = getattr(self.app.acl_users, ECAS_ID)
        self.plugin.casServerUrlPrefix = EU_LOGIN
        self.plugin.serviceUrl = SITE
        self.request = self.app.REQUEST
        self.response = self.request.RESPONSE
        self.request.AUTHENTICATED_USER.getUserName.return_value = "Anonymous User"

    def location(self):
        return self.response.getHeader("Location")

    def cookie(self, name):
        return self.response.cookies.get(name)


@needs_python_cas
class LoginURLTest(CASLoginBase):
    def test_basic_asks_for_no_level(self):
        url = self.plugin.getLoginRedirectURL()
        self.assertTrue(url.startswith(EU_LOGIN + "/login?"))
        self.assertEqual(query(url), {"service": SITE})

    def test_medium_and_high_are_asked_for(self):
        for level in ("MEDIUM", "HIGH"):
            with self.subTest(level=level):
                self.plugin.minimumAuthenticationLevel = level
                url = self.plugin.getLoginRedirectURL()
                self.assertEqual(
                    query(url), {"service": SITE, "authenticationLevel": level}
                )

    def test_the_level_can_be_left_to_reportek(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        self.plugin.requestAuthenticationLevel = False
        self.assertEqual(query(self.plugin.getLoginRedirectURL()), {"service": SITE})
        self.assertEqual(
            query(self.plugin.getLoginRedirectURL(ask_level=True))[
                "authenticationLevel"
            ],
            "MEDIUM",
        )

    def test_renew_and_gateway(self):
        self.plugin.renew = True
        self.plugin.gateway = True
        params = query(self.plugin.getLoginRedirectURL())
        self.assertEqual(params["renew"], "true")
        self.assertEqual(params["gateway"], "true")

    def test_the_service_is_encoded(self):
        self.plugin.serviceUrl = SITE + "/page?a=1&b=2"
        self.assertEqual(
            query(self.plugin.getLoginRedirectURL())["service"],
            SITE + "/page?a=1&b=2",
        )

    def test_the_challenge_asks_for_the_level_too(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        with patch.object(ReportekCASPlugin, "_isBdrDeployment", return_value=True):
            self.assertEqual(self.plugin.challenge(self.request, self.response), 1)
        self.assertEqual(query(self.location())["authenticationLevel"], "MEDIUM")


@needs_python_cas
class LoginTest(CASLoginBase):
    def test_to_eu_login_with_the_cookies(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        self.plugin.login(came_from="/fgases/de")
        self.assertTrue(self.location().startswith(EU_LOGIN + "/login?"))
        self.assertEqual(query(self.location())["authenticationLevel"], "MEDIUM")
        self.assertEqual(self.cookie("sso")["value"], "ecas")
        self.assertEqual(self.cookie("came_from_cookie")["value"], "/fgases/de")
        self.assertIn("1970", str(self.cookie("__ginger_snap")))

    def test_the_login_again_asks_for_the_level(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        self.plugin.requestAuthenticationLevel = False
        for ask_level, asked in (("1", True), ("0", False), ("", False)):
            with self.subTest(ask_level=ask_level):
                self.response._locked_status = 0
                self.plugin.login(came_from="/", ask_level=ask_level)
                self.assertEqual("authenticationLevel" in query(self.location()), asked)

    def test_back_only_to_a_page_of_the_site(self):
        for came_from in (
            "https://attacker.example/x",
            "//attacker.example/x",
            "javascript:alert(1)",
            "",
        ):
            with self.subTest(came_from=came_from):
                self.response.cookies.clear()
                self.response._locked_status = 0
                self.plugin.login(came_from=came_from)
                self.assertEqual(self.cookie("came_from_cookie")["value"], "/")

    def test_logged_in_goes_back(self):
        self.request.AUTHENTICATED_USER.getUserName.return_value = "user.one"
        self.plugin.login(came_from="/fgases/de")
        self.assertEqual(self.location(), "/fgases/de")
        self.assertIsNone(self.cookie("sso"))

    def test_without_eu_login_goes_back(self):
        self.plugin.casServerUrlPrefix = ""
        self.plugin.login(came_from="https://attacker.example/")
        self.assertEqual(self.location(), "/")

    def test_logout(self):
        self.plugin.logout()
        self.assertTrue(self.location().startswith(EU_LOGIN + "/logout"))
        self.assertIn("1970", str(self.cookie("sso")))
        self.assertIn("1970", str(self.cookie("__ginger_snap")))


class LevelRequiredTest(CASLoginBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.plugin.minimumAuthenticationLevel = "MEDIUM"

    def test_a_weaker_level_is_refused_as_such(self):
        with self.assertRaises(AuthenticationLevelTooLow):
            self.plugin._validateAuthenticationLevel({"authenticationLevel": "BASIC"})
        with self.assertRaises(AuthenticationLevelTooLow):
            self.plugin._validateAuthenticationLevel({})
        self.assertTrue(issubclass(AuthenticationLevelTooLow, ValueError))

    def extract(self, ticket="ST-1", method="GET", mode="navigate"):
        self.request.form["ticket"] = ticket
        self.request.environ["REQUEST_METHOD"] = method
        self.request.environ["HTTP_SEC_FETCH_MODE"] = mode
        self.request.other.pop(TICKET_REDIRECT, None)
        with patch.object(
            ReportekCASPlugin, "_isBdrDeployment", return_value=True
        ), patch.object(
            ReportekCASPlugin,
            "validateServiceTicket",
            side_effect=AuthenticationLevelTooLow("level BASIC below MEDIUM"),
        ):
            credentials = self.plugin.extractCredentials(self.request)
        return credentials, self.request.other.get(TICKET_REDIRECT)

    def test_the_browser_is_sent_to_the_page(self):
        credentials, url = self.extract()
        self.assertIsNone(credentials)
        self.assertEqual(
            url, "%s/%s" % (self.plugin.absolute_url(), LEVEL_REQUIRED_PAGE)
        )

    def test_not_for_services(self):
        self.assertIsNone(self.extract(ticket="PT-1")[1])
        self.assertIsNone(self.extract(method="POST")[1])
        self.assertIsNone(self.extract(mode="cors")[1])

    def test_the_page(self):
        page = self.plugin.authentication_level_required()
        self.assertIn("Two-step verification required", page)
        self.assertIn("MEDIUM", page)
        self.assertIn("national eID", page)
        # the login again asks EU Login for the level
        self.assertIn('href="%s/login?ask_level=1"' % self.plugin.absolute_url(), page)

    def test_no_eid_for_high(self):
        # an eID login (STRONG) does not meet HIGH
        self.plugin.minimumAuthenticationLevel = "HIGH"
        self.assertNotIn("national eID", self.plugin.authentication_level_required())

    def test_the_page_logs_in_for_the_first_page(self):
        self.request.cookies["came_from_cookie"] = "/fgases/de"
        page = self.plugin.authentication_level_required()
        self.assertIn(
            'href="%s/login?ask_level=1&amp;came_from=%%2Ffgases%%2Fde"'
            % self.plugin.absolute_url(),
            page,
        )


class SessionLevelTest(CASLoginBase):
    """A session kept from a login weaker than the minimum (raised since)
    no longer logs in."""

    def session_with(self, level):
        from .testReportekCASPlugin import DummySession

        session = DummySession()
        meta = {"authenticationLevel": level} if level else {}
        principal = ReportekCASPrincipal("user.one", ecas_id="user.one", meta=meta)
        session.set(self.plugin.CAS_ASSERTION, ReportekCASAssertion(principal))
        self.plugin._isBdrDeployment = lambda: True
        self.plugin._getRequestSession = lambda request=None, create=False: session
        self.plugin._isSessionRevoked = lambda session: False
        self.request.form.pop("ticket", None)
        # a page a browser navigates to
        self.request.environ["HTTP_SEC_FETCH_MODE"] = "navigate"
        return session

    def test_basic_keeps_every_session(self):
        for level in ("BASIC", None):
            with self.subTest(level=level):
                self.session_with(level)
                self.assertTrue(self.plugin.extractCredentials(self.request))

    def test_a_weaker_session_login_ends(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        for level in ("BASIC", None, "NEW"):
            with self.subTest(level=level):
                session = self.session_with(level)
                self.assertIsNone(self.plugin.extractCredentials(self.request))
                self.assertIsNone(session.get(self.plugin.CAS_ASSERTION))

    def test_a_page_goes_to_the_page_that_says_why(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        self.session_with("BASIC")
        self.request.environ["REQUEST_METHOD"] = "GET"
        self.request.other["ACTUAL_URL"] = SITE + "/fgases/de"
        self.request.environ["QUERY_STRING"] = "a=1&ticket=ST-old"
        self.request.other.pop(TICKET_REDIRECT, None)
        self.plugin.extractCredentials(self.request)
        self.assertEqual(
            self.request.get(TICKET_REDIRECT),
            "%s/%s?came_from=%%2Ffgases%%2Fde%%3Fa%%3D1"
            % (self.plugin.absolute_url(), LEVEL_REQUIRED_PAGE),
        )

    def test_back_to_a_page_of_the_site_only(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        for path in ("//evil.example/x", "/\\evil.example"):
            with self.subTest(path=path):
                self.session_with("BASIC")
                self.request.environ["REQUEST_METHOD"] = "GET"
                self.request.other["ACTUAL_URL"] = SITE + path
                self.request.environ["QUERY_STRING"] = ""
                self.request.other.pop(TICKET_REDIRECT, None)
                self.plugin.extractCredentials(self.request)
                self.assertTrue(
                    self.request.get(TICKET_REDIRECT).endswith("?came_from=%2F")
                )

    def test_logging_in_or_out_goes_on(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        for name in (
            "Login/ecas_logout",
            "Login/ecas_login",
            "acl_users/eCas/login",
            LEVEL_REQUIRED_PAGE,
        ):
            with self.subTest(name=name):
                self.session_with("BASIC")
                self.request.environ["REQUEST_METHOD"] = "GET"
                self.request.other["ACTUAL_URL"] = "%s/%s" % (SITE, name)
                self.request.environ["QUERY_STRING"] = ""
                self.request.other.pop(TICKET_REDIRECT, None)
                self.plugin.extractCredentials(self.request)
                self.assertIsNone(self.request.get(TICKET_REDIRECT))

    def test_the_page_logs_in_for_this_page(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        page = self.plugin.authentication_level_required(came_from="/fgases/de")
        self.assertIn("came_from=%2Ffgases%2Fde", page)

    def test_a_session_login_as_strong_stays(self):
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        for level in ("MEDIUM", "HIGH", "STRONG"):
            with self.subTest(level=level):
                self.session_with(level)
                creds = self.plugin.extractCredentials(self.request)
                self.assertEqual(creds["login"], "user.one")


class ScriptsUpdateTest(CASLoginBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.app.manage_addFolder("Login")
        self.folder = self.app._getOb("Login")
        for script_id, params, body in (
            ("ecas_login", "came_from='/'", OLD_LOGIN),
            ("ecas_logout", "", OLD_LOGOUT),
        ):
            manage_addPythonScript(self.folder, script_id)
            self.folder._getOb(script_id).ZPythonScript_edit(params, body)

    def update(self, **kwargs):
        # the test's site is not committed
        kwargs.setdefault("skipMigrationCheck", True)
        with patch("transaction.commit"):
            return migration.update(self.app, **kwargs)

    def test_the_scripts_call_the_plugin(self):
        self.assertTrue(self.update())
        self.assertEqual(
            self.folder.ecas_login.body(),
            "return container.acl_users.eCas.login(came_from)\n",
        )
        self.assertEqual(self.folder.ecas_login.params(), "came_from='/'")
        self.assertEqual(
            self.folder.ecas_logout.body(),
            "return container.acl_users.eCas.logout()\n",
        )
        # again: nothing to change
        self.assertTrue(self.update())

    def test_a_missing_script_changes_nothing(self):
        self.folder.manage_delObjects(["ecas_logout"])
        self.assertFalse(self.update())
        self.assertEqual(self.folder.ecas_login.body(), OLD_LOGIN)

    def test_on_bdr_only(self):
        self.assertEqual(migration.APPLIES_TO, [DEPLOYMENT_BDR])

    def test_recorded_as_applied(self):
        self.createStandardDependencies()
        engine = getattr(self.app, ENGINE_ID)
        # what the first update (u20150209_MigrationTracking) adds
        setattr(engine, MIGRATION_ID, {})
        self.assertTrue(self.update(skipMigrationCheck=False))
        recorded = getattr(engine, MIGRATION_ID)[migration.__name__.split(".")[-1]]
        self.assertEqual(recorded.version, migration.VERSION)

    def as_anonymous(self):
        # the scripts run as the anonymous user who clicks Login
        from AccessControl.SecurityManagement import (
            newSecurityManager,
            noSecurityManager,
        )
        from AccessControl.SpecialUsers import nobody

        newSecurityManager(None, nobody.__of__(self.app.acl_users))
        self.addCleanup(noSecurityManager)

    @needs_python_cas
    def test_the_login_script_logs_in(self):
        self.update()
        self.plugin.minimumAuthenticationLevel = "MEDIUM"
        self.as_anonymous()
        self.folder.ecas_login(came_from="https://attacker.example/")
        self.assertEqual(query(self.location())["authenticationLevel"], "MEDIUM")
        self.assertEqual(self.cookie("came_from_cookie")["value"], "/")

    @needs_python_cas
    def test_the_logout_script_logs_out(self):
        self.update()
        self.as_anonymous()
        self.folder.ecas_logout()
        self.assertTrue(self.location().startswith(EU_LOGIN + "/logout"))
