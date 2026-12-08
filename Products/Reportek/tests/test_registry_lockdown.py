"""The changes made from the registry pages of BDR (locking down a company,
unverifying it, the notification emails, importing stocks...): only a form of
the site, posted with its token, makes them."""

import json
from unittest.mock import Mock

from zExceptions import Forbidden

from Products.Reportek.constants import CONTENT_TYPE_JSON
from Products.Reportek.views.satellite_registry_management import (
    SatelliteRegistryManagement,
)

from .test_api_csrf import CSRFTestBase

FORM = {
    "company_id": "1",
    "old_collection_id": "None",
    "country_code": "de",
    "domain": "FGAS",
    "user": "matcher",
    "came_from": "http://nohost/fgases_registry/organisation_matching_log",
}
ARGS = ("company_id", "old_collection_id", "country_code", "domain", "user")


class LockdownTest(CSRFTestBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.login_as_registry()
        self.api = Mock()

    def call(self, name, request):
        view = SatelliteRegistryManagement(self.app, request)
        view.get_api = lambda: self.api
        return getattr(view, name)(**{k: request.form[k] for k in FORM})

    def test_a_link_is_refused(self):
        for name in ("lockDownCompany", "unlockCompany"):
            with self.subTest(name=name):
                form = dict(FORM, _authenticator=self.token())
                request = self.request("GET", auth=None, form=form)
                with self.assertRaises(Forbidden):
                    self.call(name, request)
        # neither locked nor the registry told
        self.assertEqual(self.api.mock_calls, [])

    def test_a_post_needs_the_token(self):
        for form in (FORM, dict(FORM, _authenticator="forged")):
            for name in ("lockDownCompany", "unlockCompany"):
                with self.subTest(name=name, form=form):
                    request = self.request("POST", auth=None, form=form)
                    with self.assertRaises(Forbidden):
                        self.call(name, request)
        self.assertEqual(self.api.mock_calls, [])

    def test_the_form_of_the_site(self):
        for name in ("lockDownCompany", "unlockCompany"):
            with self.subTest(name=name):
                form = dict(FORM, _authenticator=self.token())
                request = self.request("POST", auth=None, form=form)
                self.call(name, request)
                getattr(self.api, name).assert_called_once_with(
                    "1", None, "de", "FGAS", "matcher"
                )
                self.assertEqual(request.RESPONSE.getStatus(), 302)
                self.assertEqual(
                    request.RESPONSE.getHeader("Location"), FORM["came_from"]
                )


class Page:
    """What the page class Zope makes from the ZCML adds to the view."""

    def __call__(self, *args, **kwargs):
        pass


class RegistryPage(SatelliteRegistryManagement, Page):
    pass


class RegistryFormsTest(CSRFTestBase):
    """The forms of the registry pages, and unverifying a company."""

    def afterSetUp(self):
        super().afterSetUp()
        self.login_as_registry()
        self.api = Mock()
        self.api.delEmail.return_value = {"success": True}

    def view(self, request):
        view = RegistryPage(self.app, request)
        view.get_api = lambda: self.api
        view.get_deployment = lambda: "BDR"
        view.index = Mock(return_value="page")
        view.is_permitted = lambda domain: True
        return view

    def test_a_form_post_needs_the_token(self):
        delete = {"email": "a@b.eu", "del.btn": "Delete"}
        for form in (delete, dict(delete, _authenticator="forged")):
            with self.subTest(form=form):
                request = self.request("POST", auth=None, form=form)
                with self.assertRaises(Forbidden):
                    self.view(request)()
        self.assertEqual(self.api.mock_calls, [])

    def test_a_form_of_the_site(self):
        form = {"email": "a@b.eu", "del.btn": "Delete"}
        form["_authenticator"] = self.token()
        request = self.request("POST", auth=None, form=form)
        self.view(request)()
        self.api.delEmail.assert_called_once_with("a@b.eu")
        self.assertEqual(request.RESPONSE.getStatus(), 302)

    def test_a_page_is_shown_without_the_token(self):
        request = self.request("GET", auth=None, form={"domain": "FGAS"})
        self.assertEqual(self.view(request)(), "page")

    def test_unverifying_needs_a_form_post(self):
        for method, form in (
            ("GET", {"id": "1", "_authenticator": self.token()}),
            ("POST", {"id": "1"}),
            ("POST", {"id": "1", "_authenticator": "forged"}),
        ):
            with self.subTest(method=method, form=form):
                request = self.request(method, auth=None, form=form)
                with self.assertRaises(Forbidden):
                    self.view(request).unverify()
        self.assertEqual(self.api.mock_calls, [])
        form = {"id": "1", "domain": "FGAS", "_authenticator": self.token()}
        request = self.request("POST", auth=None, form=form)
        request["AUTHENTICATED_USER"] = self.app.acl_users.getUser("registry")
        self.api.unverifyCompany.return_value = {"done": True}
        self.assertEqual(self.view(request).unverify(), '{\n  "done": true\n}')
        self.api.unverifyCompany.assert_called_once_with(
            "1", "registry", domain="FGAS"
        )

    def test_importing_stocks_needs_a_form_post(self):
        for method, extra in (
            ("GET", {"_authenticator": self.token()}),
            ("POST", {}),
            ("POST", {"_authenticator": "forged"}),
        ):
            with self.subTest(method=method, extra=extra):
                request = self.request(method, auth=None, form=extra)
                with self.assertRaises(Forbidden):
                    self.view(request).stock_export()
        self.assertEqual(self.api.mock_calls, [])
        request = self.request("POST", auth=None, form={"_authenticator": self.token()})
        request.file = Mock(filename="stocks.json", read=Mock(return_value=b"[]"))
        self.api.baseUrl = "http://registry"
        self.api.do_api_request.return_value.json.return_value = {"imported": 0}
        self.assertEqual(
            json.loads(self.view(request).stock_export()), {"imported": 0}
        )
        self.assertEqual(
            self.api.do_api_request.call_args[0][0], "http://registry/stocks/import"
        )
        self.assertEqual(request.RESPONSE.getHeader("Content-Type"), CONTENT_TYPE_JSON)
        self.assertEqual(request.RESPONSE.getStatus(), 200)

    def test_a_stocks_import_the_registry_refuses(self):
        not_json = Mock(**{"json.side_effect": ValueError("not JSON")})
        for answer in (None, not_json):
            with self.subTest(answer=answer):
                form = {"_authenticator": self.token()}
                request = self.request("POST", auth=None, form=form)
                request.file = Mock(filename="s.json", read=Mock(return_value=b"x"))
                self.api.baseUrl = "http://registry"
                self.api.do_api_request.return_value = answer
                result = json.loads(self.view(request).stock_export())
                self.assertEqual(
                    result, {"error": "The registry did not import the file."}
                )
                self.assertEqual(request.RESPONSE.getStatus(), 502)
                self.assertEqual(
                    request.RESPONSE.getHeader("Content-Type"), CONTENT_TYPE_JSON
                )
