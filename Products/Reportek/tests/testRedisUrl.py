import os
import unittest
from unittest.mock import patch

from Products.Reportek.redis_url import redacted, redis_url, with_password

# test passwords start with "fixture-" (allowlisted in .gitleaks.toml)


class TestWithPassword(unittest.TestCase):
    def test_no_password_leaves_the_url_as_is(self):
        url = "redis://zope:fixture-in@valkey:6379/0"
        self.assertEqual(with_password(url, ""), url)

    def test_the_password_is_quoted(self):
        self.assertEqual(
            with_password("redis://valkey:6379/0", "fixture-p/w@x:y"),
            "redis://:fixture-p%2Fw%40x%3Ay@valkey:6379/0",
        )

    def test_a_tls_url_keeps_its_scheme(self):
        self.assertEqual(
            with_password("rediss://valkey:6380/1", "fixture-pw"),
            "rediss://:fixture-pw@valkey:6380/1",
        )

    def test_an_ipv6_host(self):
        self.assertEqual(
            with_password("redis://[::1]:6379/0", "fixture-pw"),
            "redis://:fixture-pw@[::1]:6379/0",
        )

    def test_a_socket(self):
        self.assertEqual(
            with_password("unix:///run/valkey.sock?db=0", "fixture-pw"),
            "unix://:fixture-pw@/run/valkey.sock?db=0",
        )


class TestRedacted(unittest.TestCase):
    def test_without_credentials(self):
        self.assertEqual(redacted("redis://valkey:6379/0"), "redis://valkey:6379/0")

    def test_the_password_is_hidden_and_the_user_kept(self):
        self.assertEqual(
            redacted("redis://zope:fixture-pw@valkey:6379/0"),
            "redis://zope:***@valkey:6379/0",
        )

    def test_a_user_without_password(self):
        self.assertEqual(
            redacted("redis://zope@valkey:6379/0"), "redis://zope@valkey:6379/0"
        )


class TestRedisUrl(unittest.TestCase):
    def _env(self, **env):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("REDIS_")}
        clean.update(env)
        return patch.dict(os.environ, clean, clear=True)

    def test_not_set(self):
        with self._env():
            self.assertIsNone(redis_url())
            self.assertEqual(redis_url("redis://redis:6379/0"), "redis://redis:6379/0")

    def test_empty_redis_url_is_not_given_a_password(self):
        with self._env(REDIS_URL="", REDIS_PASSWORD="fixture-pw"):
            self.assertEqual(redis_url("redis://redis:6379/0"), "")

    def test_without_password(self):
        with self._env(REDIS_URL="redis://valkey:6379/0"):
            self.assertEqual(redis_url(), "redis://valkey:6379/0")

    def test_with_password(self):
        with self._env(REDIS_URL="redis://valkey:6379/0", REDIS_PASSWORD="fixture-pw"):
            self.assertEqual(redis_url(), "redis://:fixture-pw@valkey:6379/0")

    def test_the_default_gets_the_password_too(self):
        with self._env(REDIS_PASSWORD="fixture-pw"):
            self.assertEqual(
                redis_url("redis://redis:6379/0"), "redis://:fixture-pw@redis:6379/0"
            )


def test_suite():
    suite = unittest.TestSuite()
    for case in (TestWithPassword, TestRedacted, TestRedisUrl):
        suite.addTest(unittest.TestLoader().loadTestsFromTestCase(case))
    return suite
