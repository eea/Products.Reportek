"""The registry API acts on the collections of the organisations, with the permissions the same change needs through the web."""

import json
from unittest.mock import Mock, patch

from Products.Reportek.api import organisations
from Products.Reportek.api.org_collections import OrgCollections
from Products.Reportek.api.roles import RolesMGMTAPI

from .test_api_csrf import CSRFTestBase, add_collections
from .test_workflow_roles import (
    PublishedTestBase,
)


class OrganisationCollectionTest(PublishedTestBase):
    """The registry API acts on /<obligation>/<country>/<organisation>."""

    def test_only_report_collections_three_deep(self):
        col = self.app.collection  # a report collection at the root
        self.assertIsNone(
            organisations.organisation_collection(self.app, "collection", "x", "y")
        )
        self.assertIs(
            organisations.obligation_collection(self.app, "collection").aq_base,
            col.aq_base,
        )
        for bad in ("", "..", "a/b", "_private", None):
            self.assertIsNone(organisations.obligation_collection(self.app, bad))
        # a folder is not a report collection
        self.app.manage_addFolder("folder")
        self.assertIsNone(organisations.obligation_collection(self.app, "folder"))
        # not found by acquisition
        self.assertIsNone(
            organisations.country_collection(self.app, "collection", "collection")
        )


class RegistryAPIPermissionTest(CSRFTestBase):
    """The account calling the registry API needs the permissions the same
    change needs through the web."""

    FORM = {
        "country_code": "de",
        "obligation_folder_name": "obl",
        "account_uid": "company2",
        "organisation_name": "New",
    }

    def afterSetUp(self):
        super().afterSetUp()
        self.company = add_collections(self.app, "obl", "de", "company1")

    def as_user_without_permissions(self):
        security = Mock()
        security.checkPermission.return_value = False
        return patch.object(organisations, "getSecurityManager", return_value=security)

    def test_ownership(self):
        self.app.acl_users.userFolderAddUser("company_user", "x", [], [])
        body = {
            "uid": "company_user",
            "obl_folder": "obl",
            "country": "de",
            "c_folder": "company1",
            "action": "add",
        }
        request = self.request(
            "POST", body=json.dumps(body), CONTENT_TYPE="application/json"
        )
        view = RolesMGMTAPI(self.app, request)
        with self.as_user_without_permissions(), patch.object(
            RolesMGMTAPI, "add_owner"
        ) as add_owner:
            result = json.loads(view.manage_ownership())
        add_owner.assert_not_called()
        self.assertEqual(request.RESPONSE.getStatus(), 403)
        self.assertEqual(result["errors"][0]["description"], "Not allowed")

    def test_ownership_only_on_organisation_collections(self):
        self.login_as_registry()
        self.app.acl_users.userFolderAddUser("company_user", "x", [], [])
        self.app.manage_addFolder("folder")
        body = {
            "uid": "company_user",
            "obl_folder": "obl",
            "country": "de",
            "c_folder": "../../folder",
            "action": "add",
        }
        request = self.request(
            "POST", body=json.dumps(body), CONTENT_TYPE="application/json"
        )
        with patch.object(RolesMGMTAPI, "add_owner") as add_owner:
            result = json.loads(RolesMGMTAPI(self.app, request).manage_ownership())
        add_owner.assert_not_called()
        self.assertIn("Collection not found", result["errors"][0]["description"])

    def test_create(self):
        request = self.request("POST", form=self.FORM)
        with self.as_user_without_permissions():
            result = json.loads(
                OrgCollections(self.app, request).create_organisation_folder()
            )
        self.assertEqual(result, {"success": False, "error": "not allowed"})
        self.assertEqual(request.RESPONSE.getStatus(), 403)
        self.assertNotIn("company2", self.app.obl.de.objectIds())

    def test_rename(self):
        form = dict(self.FORM, account_uid="company1", oldcompany_account="")
        request = self.request("POST", form=form)
        with self.as_user_without_permissions():
            result = json.loads(
                OrgCollections(self.app, request).update_organisation_name()
            )
        self.assertEqual(result, {"updated": False})
        self.assertEqual(request.RESPONSE.getStatus(), 403)
        self.assertEqual(self.company.title, "company1")

    def test_bad_account_ids_are_refused(self):
        request = self.request("POST", form=dict(self.FORM, account_uid="../x"))
        result = json.loads(
            OrgCollections(self.app, request).create_organisation_folder()
        )
        self.assertEqual(result["error"], "bad account_uid")
        self.assertEqual(request.RESPONSE.getStatus(), 400)

    def test_create_with_the_permissions(self):
        self.login_as_registry()
        request = self.request("POST", form=self.FORM)
        result = json.loads(
            OrgCollections(self.app, request).create_organisation_folder()
        )
        self.assertTrue(result["created"])
        company = self.app.obl.de.company2
        self.assertIn("Owner", company.get_local_roles_for_userid("company2"))

    def test_an_existing_folder_is_not_revealed_without_the_permissions(self):
        form = dict(self.FORM, account_uid="company1")
        request = self.request("POST", form=form)
        with self.as_user_without_permissions():
            result = json.loads(
                OrgCollections(self.app, request).create_organisation_folder()
            )
        self.assertEqual(result, {"success": False, "error": "not allowed"})
        self.assertEqual(request.RESPONSE.getStatus(), 403)

    def test_rename_by_the_old_account(self):
        self.login_as_registry()
        add_collections(self.app, "obl", "de", "old_company", title="Old")
        form = dict(
            self.FORM,
            account_uid="new_company",
            oldcompany_account="old_company",
            organisation_name="Renamed",
        )
        request = self.request("POST", form=form)
        result = json.loads(
            OrgCollections(self.app, request).update_organisation_name()
        )
        self.assertEqual(result, {"updated": True})
        self.assertEqual(self.app.obl.de.old_company.title, "Renamed")
