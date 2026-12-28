import json

from Products.Five import BrowserView

from AccessControl.Permissions import change_permissions
from Products.Reportek.permissions import add_collections, change_collections
from Products.Reportek.constants import CONTENT_TYPE_JSON

from .csrf import protect
from .organisations import (
    allowed,
    country_collection,
    is_id,
    obligation_collection,
    organisation_collection,
)


class OrgCollections(BrowserView):
    """Organisation colls management view, specific for BDR Registry colls"""

    def _refuse_unless_post(self, answer):
        """The answer to a request that is not a POST, or None for a POST."""
        if self.request.method == "POST":
            return None
        self.request.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        self.request.RESPONSE.setStatus(405)
        self.request.RESPONSE.setHeader("Allow", "POST")
        return json.dumps(answer)

    def create_organisation_folder(self):
        """Create an organisation folder"""
        refused = self._refuse_unless_post({"success": False, "error": "use POST"})
        if refused:
            return refused
        protect(self.request)
        self.request.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        country_code = self.request.form.get("country_code")
        obligation_folder_name = self.request.form.get("obligation_folder_name")
        account_uid = self.request.form.get("account_uid")
        organisation_name = self.request.form.get("organisation_name")

        dflow_coll = obligation_collection(self.context, obligation_folder_name)
        if not dflow_coll:
            return json.dumps({"success": False, "error": "obligation folder missing"})

        country = country_collection(self.context, obligation_folder_name, country_code)
        if country is None:
            return json.dumps({"success": False, "error": "country folder missing"})
        if not is_id(account_uid):
            self.request.RESPONSE.setStatus(400)
            return json.dumps({"success": False, "error": "bad account_uid"})
        if not (
            allowed(add_collections, country) and allowed(change_permissions, country)
        ):
            self.request.RESPONSE.setStatus(403)
            return json.dumps({"success": False, "error": "not allowed"})

        folder = dict(country.objectItems()).get(account_uid)
        if folder is None:
            country.manage_addCollection(
                dataflow_uris=list(dflow_coll.dataflow_uris),  # list of URIs
                country=country.country,  # URI
                id=account_uid,
                title=organisation_name,
                allow_collections=0,
                allow_envelopes=1,
                descr="",
                locality="",
                partofyear="",
                year="",
                endyear="",
                old_company_id=account_uid,
            )
            folder = dict(country.objectItems()).get(account_uid)
            folder.manage_setLocalRoles(account_uid, ["Owner"])
            created = True
        else:
            created = False

        path = "/".join(folder.getPhysicalPath())
        return json.dumps({"success": True, "created": created, "path": path})

    def update_organisation_name(self):
        """Update the title of the organisation folder"""
        refused = self._refuse_unless_post({"updated": False, "error": "use POST"})
        if refused:
            return refused
        protect(self.request)
        self.request.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        updated = False
        COUNTRY_TO_FOLDER = {
            "uk": "gb",
            "gb": "gb",
            "uk_gb": "gb",
            "el": "gr",
            "non_eu": "non-eu",
        }
        country_code = self.request.form.get("country_code")
        country_folder = COUNTRY_TO_FOLDER.get(country_code, country_code)
        obligation_code = self.request.form.get("obligation_folder_name")
        account = self.request.form.get("account_uid")
        org_name = self.request.form.get("organisation_name")
        if not country_folder or not obligation_code or not account or not org_name:
            self.request.response.setStatus(400)
            return json.dumps({"updated": False})

        oldcompany_account = self.request.form.get("oldcompany_account")
        if oldcompany_account:
            account = oldcompany_account

        collection = organisation_collection(
            self.context, obligation_code, country_folder, account
        )
        if collection is not None and not allowed(change_collections, collection):
            self.request.response.setStatus(403)
            return json.dumps({"updated": False})

        if collection:
            if collection.title != org_name:
                collection.manage_changeCollection(title=org_name)
                updated = True

        return json.dumps({"updated": updated})
