import os
import unittest
from unittest.mock import patch

from AccessControl.ZopeGuards import guarded_getattr
from zExceptions import Unauthorized
from ZPublisher.pubevents import PubStart

from Products.Reportek.session import (
    ZopeBeakerSessionWrapper,
    beaker_session_filter_factory,
    extract_beaker_session,
)


class MockBeakerSession(dict):
    def __init__(self, *args, **kwargs):
        super(MockBeakerSession, self).__init__(*args, **kwargs)
        self.id = "mock_id_123"
        self.invalidated = False

    def invalidate(self):
        self.invalidated = True


class TestZopeBeakerSessionWrapper(unittest.TestCase):
    def setUp(self):
        self.beaker = MockBeakerSession({"a": 1, "b": 2})
        self.wrapper = ZopeBeakerSessionWrapper(self.beaker)

    def test_get(self):
        self.assertEqual(self.wrapper.get("a"), 1)
        self.assertIsNone(self.wrapper.get("nonexistent"))
        self.assertEqual(self.wrapper.get("nonexistent", "default"), "default")

    def test_set(self):
        self.wrapper.set("c", 3)
        self.assertEqual(self.beaker["c"], 3)
        self.assertEqual(self.wrapper["c"], 3)

    def test_delete(self):
        self.wrapper.delete("a")
        self.assertNotIn("a", self.beaker)
        self.assertNotIn("a", self.wrapper)

    def test_has_key(self):
        self.assertIn("a", self.wrapper)
        self.assertNotIn("nonexistent", self.wrapper)

    def test_getId(self):
        self.assertEqual(self.wrapper.getId(), "mock_id_123")

    def test_invalidate(self):
        self.wrapper.invalidate()
        self.assertTrue(self.beaker.invalidated)

    def test_dictionary_methods(self):
        self.assertEqual(list(self.wrapper.keys()), ["a", "b"])
        self.assertEqual(list(self.wrapper.values()), [1, 2])
        self.assertEqual(list(self.wrapper.items()), [("a", 1), ("b", 2)])

        self.wrapper.update({"d": 4})
        self.assertEqual(self.beaker["d"], 4)

        self.wrapper.clear()
        self.assertEqual(len(self.beaker), 0)

    def test_magic_methods(self):
        self.wrapper["e"] = 5
        self.assertEqual(self.beaker["e"], 5)

        self.assertEqual(self.wrapper["e"], 5)

        self.assertIn("e", self.wrapper)

        del self.wrapper["e"]
        self.assertNotIn("e", self.beaker)

    def test_security_access(self):
        # We simulate RestrictedPython's guarded getattr to ensure
        # methods are accessible
        self.assertTrue(guarded_getattr(self.wrapper, "set"))
        self.assertTrue(guarded_getattr(self.wrapper, "get"))
        self.assertTrue(guarded_getattr(self.wrapper, "delete"))
        self.assertTrue(guarded_getattr(self.wrapper, "keys"))
        self.assertTrue(guarded_getattr(self.wrapper, "invalidate"))

        # Ensure that private attributes are NOT accessible via guarded_getattr
        with self.assertRaises(Unauthorized) as context:
            guarded_getattr(self.wrapper, "_beaker_session")

        # In RestrictedPython, accessing _ attributes throws an
        # Unauthorized error
        self.assertEqual(type(context.exception).__name__, "Unauthorized")


class MockRequest:
    def __init__(self, environ):
        self.environ = environ


class TestBeakerSessionFilterFactory(unittest.TestCase):
    def test_cookie_security_options_are_read_from_environment(self):
        captured = {}

        def fake_middleware(app, opts):
            captured.update(opts)
            return app

        env = {
            "USE_BEAKER_SESSION": "1",
            "REDIS_URL": "redis://example/0",
            "SESSION_SECRET": "test-secret",
            "SESSION_COOKIE_SECURE": "false",
            "SESSION_COOKIE_HTTPONLY": "true",
            "SESSION_COOKIE_SAMESITE": "Lax",
        }
        with patch.dict(os.environ, env, clear=False):
            with patch("Products.Reportek.session.SessionMiddleware", fake_middleware):
                app = object()
                self.assertIs(beaker_session_filter_factory(app, {}), app)

        self.assertEqual(captured["session.url"], "redis://example/0")
        self.assertEqual(captured["session.secret"], "test-secret")
        self.assertFalse(captured["session.secure"])
        self.assertTrue(captured["session.httponly"])
        self.assertEqual(captured["session.samesite"], "Lax")

    def _session_url(self, env):
        captured = {}

        def fake_middleware(app, opts):
            captured.update(opts)
            return app

        base = {"USE_BEAKER_SESSION": "1", "SESSION_SECRET": "test-secret"}
        base.update(env)
        environ = patch.dict(os.environ, base, clear=False)
        middleware = patch(
            "Products.Reportek.session.SessionMiddleware", fake_middleware
        )
        # a mock logger, not assertLogs: the Zope test runner disables logging
        with environ, middleware, patch("Products.Reportek.session.logger") as logger:
            if "REDIS_PASSWORD" not in env:
                os.environ.pop("REDIS_PASSWORD", None)
            beaker_session_filter_factory(object(), {})
        log = "\n".join(str(c) for c in logger.mock_calls)
        return captured["session.url"], log

    def test_redis_without_password(self):
        url, log = self._session_url({"REDIS_URL": "redis://valkey:6379/0"})
        self.assertEqual(url, "redis://valkey:6379/0")
        self.assertIn("redis://valkey:6379/0", log)

    # test passwords start with "fixture-" (allowlisted in .gitleaks.toml)
    def test_redis_password_is_added_to_the_url(self):
        url, log = self._session_url(
            {"REDIS_URL": "redis://valkey:6379/0", "REDIS_PASSWORD": "fixture-p/w@x"}
        )
        self.assertEqual(url, "redis://:fixture-p%2Fw%40x@valkey:6379/0")
        self.assertNotIn("fixture-", log)
        self.assertIn("redis://:***@valkey:6379/0", log)

    def test_redis_password_replaces_credentials_in_the_url(self):
        url, log = self._session_url(
            {
                "REDIS_URL": "redis://:fixture-old@valkey:6379/0",
                "REDIS_PASSWORD": "fixture-new",
            }
        )
        self.assertEqual(url, "redis://:fixture-new@valkey:6379/0")
        self.assertNotIn("fixture-", log)

    def test_redis_password_keeps_the_user_name(self):
        url, log = self._session_url(
            {
                "REDIS_URL": "redis://zope:fixture-old@valkey:6379/0",
                "REDIS_PASSWORD": "fixture-new",
            }
        )
        self.assertEqual(url, "redis://zope:fixture-new@valkey:6379/0")
        self.assertIn("redis://zope:***@valkey:6379/0", log)

    def test_user_name_without_password_is_logged_as_is(self):
        url, log = self._session_url({"REDIS_URL": "redis://zope@valkey:6379/0"})
        self.assertEqual(url, "redis://zope@valkey:6379/0")
        self.assertIn("redis://zope@valkey:6379/0", log)

    def test_password_already_in_redis_url_is_not_logged(self):
        url, log = self._session_url(
            {"REDIS_URL": "redis://:fixture-inline@valkey:6379/0"}
        )
        self.assertEqual(url, "redis://:fixture-inline@valkey:6379/0")
        self.assertNotIn("fixture-", log)


class TestExtractBeakerSession(unittest.TestCase):
    def test_extract_beaker_session(self):
        # Create a mock request and event
        request = MockRequest(
            environ={"beaker.session": MockBeakerSession({"foo": "bar"})}
        )
        event = PubStart(request)

        # Call the handler
        extract_beaker_session(event)

        # Verify the session is set and wrapped
        self.assertTrue(hasattr(request, "SESSION"))
        self.assertIsInstance(request.SESSION, ZopeBeakerSessionWrapper)
        self.assertEqual(request.SESSION.get("foo"), "bar")

    def test_extract_no_beaker_session(self):
        request = MockRequest(environ={})
        event = PubStart(request)

        extract_beaker_session(event)

        self.assertFalse(hasattr(request, "SESSION"))


def test_suite():
    suite = unittest.TestSuite()
    suite.addTest(
        unittest.TestLoader().loadTestsFromTestCase(TestZopeBeakerSessionWrapper)
    )
    suite.addTest(
        unittest.TestLoader().loadTestsFromTestCase(TestBeakerSessionFilterFactory)
    )
    suite.addTest(unittest.TestLoader().loadTestsFromTestCase(TestExtractBeakerSession))
    return suite
