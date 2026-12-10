"""A user is sent back to the page they came from only if it is on this site
(RepUtils.safe_redirect_url), never straight to the Referer or to a URL the
request names."""

import os
import re
import unittest
from types import SimpleNamespace

import Products.Reportek
from Products.Reportek.RepUtils import safe_redirect_url

SITE = "https://cdr.example.eu"
HOME = SITE + "/collection/envelope"

# a Referer value or a redirect target taken from the request must go
# through safe_redirect_url; messageDialog makes its action safe itself
CHECKED_CALLS = ("safe_redirect_url(", "messageDialog(")
# sent elsewhere than a redirect: the login form's came_from (auth.py), and a
# test of where a form was posted from (Envelope.py)
ALLOWED = {
    "auth.py": 1,
    "Envelope.py": 1,
}
REFERER = re.compile(r"HTTP_REFERER|[\"']Referer[\"']")
CAME_FROM_REDIRECT = re.compile(r"redirect\(\s*came_from\s*\)")


class Context:
    REQUEST = {"SERVER_URL": SITE}

    def absolute_url(self):
        return HOME


def safe(url):
    return safe_redirect_url(url, Context())


class SafeRedirectURLTest(unittest.TestCase):
    def test_pages_of_the_site(self):
        for url in (
            "relative/page",
            "/collection/envelope/statuses",
            "?sort=id",
            SITE + "/collection",
            "HTTPS://CDR.EXAMPLE.EU/collection",
        ):
            self.assertEqual(safe(url), url.strip(), url)

    def test_other_sites(self):
        for url in (
            "//evil.example",
            "///evil.example",
            "////evil.example/x",
            "/////evil.example",
            " //evil.example",
            "/\\evil.example",
            "\\\\evil.example",
            "/\t/evil.example",
            "/\n/evil.example",
            "https://evil.example/",
            "https://cdr.example.eu.evil.example/",
            "https://cdr.example.eu@evil.example/",
            "https:evil.example",
            "http:/evil.example",
            "http:///evil.example",
            "javascript:alert(1)",
            "data:text/html,x",
            "",
            None,
            ["/x"],
        ):
            self.assertEqual(safe(url), HOME, repr(url))


class NoUncheckedRedirectTest(unittest.TestCase):
    def sources(self):
        package = os.path.dirname(Products.Reportek.__file__)
        for folder, dirs, files in os.walk(package):
            dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
            for name in files:
                if name.endswith(".py"):
                    path = os.path.join(folder, name)
                    with open(path, encoding="utf-8") as f:
                        # code only, not what is commented out
                        source = "".join(
                            line for line in f if not line.lstrip().startswith("#")
                        )
                    yield path[len(package) + 1 :], source

    @staticmethod
    def unchecked_referers(source):
        """How many Referer uses are not inside the parentheses of one of
        CHECKED_CALLS."""
        count = 0
        for match in REFERER.finditer(source):
            before = source[max(0, match.start() - 300) : match.start()]
            inside = False
            for call in CHECKED_CALLS:
                at = before.rfind(call)
                if at == -1:
                    continue
                # still within the call's parentheses: they do not close
                # before the Referer
                depth = 1
                for char in before[at + len(call) :]:
                    depth += {"(": 1, ")": -1}.get(char, 0)
                    if depth == 0:
                        break
                if depth > 0:
                    inside = True
            if not inside:
                count += 1
        return count

    def test_the_heuristic(self):
        self.assertEqual(
            self.unchecked_referers(
                'x = safe_redirect_url(\n    REQUEST.get("HTTP_REFERER", ""), self\n)'
            ),
            0,
        )
        self.assertEqual(
            self.unchecked_referers(
                "x = safe_redirect_url(url, self)\n"
                'REQUEST.RESPONSE.redirect(REQUEST["HTTP_REFERER"])'
            ),
            1,
        )
        self.assertEqual(
            self.unchecked_referers(
                'self.messageDialog(message="m", action=REQUEST["HTTP_REFERER"])'
            ),
            0,
        )

    def test_the_referer_goes_through_a_check(self):
        unchecked = {}
        for name, source in self.sources():
            count = self.unchecked_referers(source)
            if count:
                unchecked[name] = count
        self.assertEqual(unchecked, ALLOWED)

    def test_no_redirect_to_came_from_unchecked(self):
        found = [
            name for name, source in self.sources() if CAME_FROM_REDIRECT.search(source)
        ]
        self.assertEqual(found, [])

    def test_the_registry_views_check_came_from(self):
        from Products.Reportek.views.satellite_registry_management import (
            SatelliteRegistryManagement,
        )

        response = SimpleNamespace(redirect=lambda url: url)
        view = SatelliteRegistryManagement.__new__(SatelliteRegistryManagement)
        view.context = Context()
        view.request = SimpleNamespace(response=response, method="POST")
        # (the form token: tests/test_registry_lockdown.py)
        view._check_form_post = lambda: None
        api = SimpleNamespace(
            lockDownCompany=lambda *args: None, unlockCompany=lambda *args: None
        )
        view.get_api = lambda: api
        for method in (view.lockDownCompany, view.unlockCompany):
            self.assertEqual(
                method("1", "None", "de", "FGAS", "u", "////evil.example"), HOME
            )
            self.assertEqual(
                method("1", "None", "de", "FGAS", "u", "/registry"), "/registry"
            )
