"""The runtime state of the EU Login plugin: the Redis cache with its
in-process fallback, single logout, the logout of the site, and the
ecas_id -> username/email mapping."""

import importlib
import time
import unittest
from unittest.mock import Mock, patch

from Products.Reportek.ReportekCASPlugin import (
    CAS_CACHE_PREFIX,
    EcasClient,
    ReportekCASAssertion,
    ReportekCASPlugin,
    ReportekCASPrincipal,
)

# the module (on BDR the package's own ReportekCASPlugin is the class)
module = importlib.import_module("Products.Reportek.ReportekCASPlugin")

LOGOUT_REQUEST = """<samlp:LogoutRequest
    xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" ID="1">
  <samlp:SessionIndex>{}</samlp:SessionIndex>
</samlp:LogoutRequest>"""


def plugin():
    p = ReportekCASPlugin("eCas")
    p.serviceUrl = "https://bdr.example/"
    p.casServerUrlPrefix = "https://webgate.example/cas"
    return p


class RedisClientTest(unittest.TestCase):
    def setUp(self):
        self.plugin = plugin()

    def test_no_redis_url(self):
        with patch.object(module, "redis_url", return_value=""):
            self.assertIsNone(self.plugin._redisClient())

    def test_client_is_made_once(self):
        redis = Mock()
        with patch.object(module, "redis_url", return_value="redis://r"):
            with patch.dict("sys.modules", {"redis": redis}):
                client = self.plugin._redisClient()
                self.assertIs(client, self.plugin._redisClient())
        redis.from_url.assert_called_once_with("redis://r")

    def test_unusable_redis_is_left_alone_for_a_minute(self):
        redis = Mock()
        redis.from_url.side_effect = ValueError("bad url")
        with patch.object(module, "redis_url", return_value="redis://r"):
            with patch.dict("sys.modules", {"redis": redis}):
                self.assertIsNone(self.plugin._redisClient())
                self.assertIsNone(self.plugin._redisClient())
        redis.from_url.assert_called_once_with("redis://r")
        self.assertGreater(self.plugin._v_redisDisabledUntil, time.time() + 50)


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.plugin = plugin()
        self.redis = Mock()
        self.plugin._redisClient = lambda: self.redis_or_none
        self.redis_or_none = self.redis

    def test_redis(self):
        key = CAS_CACHE_PREFIX + ":pgt:iou"
        self.plugin._cacheSet("pgt", "iou", "PGT-1", 0)
        self.redis.setex.assert_called_once_with(key, 1, "PGT-1")  # at least 1s
        self.redis.get.return_value = b"PGT-1"
        self.assertEqual("PGT-1", self.plugin._cacheGet("pgt", "iou"))
        self.redis.get.assert_called_once_with(key)
        self.plugin._cacheDelete("pgt", "iou")
        self.redis.delete.assert_called_once_with(key)

    def test_fallback_when_redis_fails(self):
        self.redis.setex.side_effect = ConnectionError()
        self.redis.get.side_effect = ConnectionError()
        self.redis.delete.side_effect = ConnectionError()
        self.plugin._cacheSet("pgt", "iou", "PGT-1", 60)
        self.assertEqual("PGT-1", self.plugin._cacheGet("pgt", "iou"))
        self.assertTrue(self.plugin._cacheExists("pgt", "iou"))
        self.plugin._cacheDelete("pgt", "iou")
        self.assertIsNone(self.plugin._cacheGet("pgt", "iou"))
        self.assertGreater(self.plugin._v_redisDisabledUntil, time.time())

    def test_fallback_entries_expire(self):
        self.redis_or_none = None
        self.plugin._cacheSet("pgt", "old", "PGT-0", 60)
        self.plugin._cacheSet("id_to_session", "st", "session-1", 60)
        storage = self.plugin._volatileStorage()
        storage["pgt"]["old"]["created"] -= self.plugin.pgtStorageTimeout + 1
        storage["id_to_session"]["st"]["created"] -= (
            self.plugin.sessionMappingTimeout + 1
        )
        self.assertIsNone(self.plugin._cacheGet("pgt", "old"))
        self.assertIsNone(self.plugin._cacheGet("id_to_session", "st"))

    def test_pgt_is_waited_for(self):
        self.redis_or_none = None
        self.plugin.pgtCallbackTimeout = 0
        with self.assertRaises(ValueError):
            self.plugin._retrievePgt("iou")
        self.plugin.proxyCallback(pgtId="PGT-1", pgtIou="iou")
        self.plugin.pgtCallbackTimeout = 5  # found at once, no waiting
        self.assertEqual("PGT-1", self.plugin._retrievePgt("iou"))

    def test_proxy_callback(self):
        self.redis_or_none = None
        self.assertEqual("success", self.plugin.proxyCallback())
        answer = self.plugin.proxyCallback(pgtId="PGT-1", pgtIou="iou")
        self.assertIn("proxySuccess", answer)


class LogoutTest(unittest.TestCase):
    def setUp(self):
        self.plugin = plugin()
        self.plugin._redisClient = lambda: None

    def test_single_logout(self):
        session = Mock()
        self.plugin.session_data_manager = Mock()
        self.plugin.session_data_manager.getSessionDataByKey.return_value = session
        self.plugin._addSession("ST-1", "session-1")
        with patch("transaction.commit") as commit:
            answer = self.plugin.logoutCallback(LOGOUT_REQUEST.format("ST-1"))
        self.assertEqual("Logout success.", answer)
        self.assertIsNone(self.plugin._getSessionId("ST-1"))
        self.assertTrue(self.plugin._cacheExists("revoked_sessions", "session-1"))
        self.plugin.session_data_manager.getSessionDataByKey.assert_called_once_with(
            "session-1"
        )
        session.clear.assert_called_once_with()
        commit.assert_called_once_with()

    def test_single_logout_of_an_unknown_session(self):
        answer = self.plugin.logoutCallback(LOGOUT_REQUEST.format("ST-9").encode())
        self.assertEqual("Logout success.", answer)

    def test_bad_logout_requests(self):
        self.assertEqual(
            "Invalid logout request.", self.plugin.logoutCallback("<not xml")
        )
        self.assertEqual(
            "No session id found.", self.plugin.logoutCallback("<LogoutRequest/>")
        )
        self.plugin.REQUEST = Mock(form={"logoutRequest": "<LogoutRequest/>"})
        self.assertEqual("No session id found.", self.plugin.logoutCallback())

    def test_reset_credentials_on_cdr_does_nothing(self):
        with patch.object(module, "REPORTEK_DEPLOYMENT", "CDR"):
            self.assertEqual(0, self.plugin.resetCredentials(Mock(), Mock()))

    def test_reset_credentials_logs_out_of_eu_login(self):
        session = Mock(spec=["clear", "invalidate"])
        request = Mock(SESSION=session)
        response = Mock()
        client = Mock()
        client.get_logout_url.return_value = "https://webgate.example/cas/logout"
        with patch.object(module, "REPORTEK_DEPLOYMENT", module.DEPLOYMENT_BDR):
            with patch.object(self.plugin, "_cas_client", return_value=client):
                self.assertEqual(1, self.plugin.resetCredentials(request, response))
        session.clear.assert_called_once_with()
        session.invalidate.assert_called_once_with()
        client.get_logout_url.assert_called_once_with(
            redirect_url="https://bdr.example/"
        )
        response.redirect.assert_called_once_with(
            "https://webgate.example/cas/logout", lock=1
        )

    def test_reset_credentials_without_eu_login(self):
        self.plugin.casServerUrlPrefix = ""
        request = Mock(SESSION=None)
        self.plugin.session_data_manager = None
        with patch.object(module, "REPORTEK_DEPLOYMENT", module.DEPLOYMENT_BDR):
            self.assertEqual(0, self.plugin.resetCredentials(request, Mock()))


class MappingTest(unittest.TestCase):
    def setUp(self):
        self.plugin = plugin()
        self.plugin.internalMapping = True
        self.plugin.getAssertionFromSession = Mock(return_value=None)

    def test_mapping(self):
        p = self.plugin
        p.mapUser(p, "id-1", "user.one")
        p.mapUser(p, "id-1", "One@Example.org")
        self.assertEqual("id-1", p.getEcasUserId("user.one"))
        self.assertEqual("id-1", p.getEcasUserId("one@example.org"))
        self.assertEqual("nobody", p.getEcasUserId("nobody"))
        self.assertEqual("One@Example.org", p.getEcasIDEmail("id-1"))
        self.assertEqual("user.one", p.getEcasIDUsername("id-1"))
        self.assertIsNone(p.getEcasIDUsername("id-9"))

    def test_a_new_id_takes_the_name_over(self):
        p = self.plugin
        p.mapUser(p, "id-1", "user.one")
        p._ecas_id["id-1"]._email = "one@example.org"
        p.mapUser(p, "id-2", "user.one")
        p.mapUser(p, "id-3", "ONE@example.org")
        self.assertIsNone(p.getEcasIDUsername("id-1"))
        self.assertIsNone(p.getEcasIDEmail("id-1"))
        self.assertEqual("id-2", p.getEcasUserId("user.one"))
        self.assertEqual([], p.invalidateOlderMapping("id-2", "user.two"))

    def test_without_the_internal_mapping(self):
        p = self.plugin
        p.internalMapping = False
        p._ecas_id["id-1"] = EcasClient("id-1", "user.one")
        self.assertEqual("user.one", p.getEcasUserId("user.one"))
        self.assertEqual("Internal ECAS mapping disabled", p.getEcasIDEmail("id-1"))

    def test_the_user_of_the_session(self):
        principal = ReportekCASPrincipal(
            id="user.one", ecas_id="id-1", meta={"email": "one@example.org"}
        )
        self.plugin.getAssertionFromSession.return_value = ReportekCASAssertion(
            principal
        )
        self.plugin.internalMapping = False
        self.assertEqual("id-1", self.plugin.getEcasUserId("user.one"))
        self.assertEqual(
            {"email": "one@example.org", "ecas_id": "id-1"},
            self.plugin.getEcasUser("user.one"),
        )
        self.plugin.getAssertionFromSession.return_value = None
        self.assertEqual({}, self.plugin.getEcasUser("user.one"))
