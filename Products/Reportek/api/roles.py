import json

from Products.Five import BrowserView
from Products.Reportek.events import LocalRolesChangedEvent
from zope.event import notify

from AccessControl.Permissions import change_permissions

from .csrf import protect
from .organisations import allowed, organisation_collection


class RolesMGMTAPI(BrowserView):
    """Roles management view, specific for BDR Registry colls"""

    def add_owner(self, obj, user):
        """Add the owner role for user on obj"""
        roles = set(obj.get_local_roles_for_userid(user.getId()))
        roles.add("Owner")
        obj.manage_setLocalRoles(user.getId(), list(roles))
        obj.reindexObject()

    def remove_owner(self, obj, user):
        """Remove the role owner for user on obj"""
        roles = set(obj.get_local_roles_for_userid(user.getId()))
        if "Owner" in roles:
            roles.remove("Owner")
            obj.manage_delLocalRoles([user.getId()])
            if roles:
                obj.manage_setLocalRoles(user.getId(), list(roles))
            obj.reindexObject()
            # what is inside no longer lists the user as allowed
            notify(LocalRolesChangedEvent(obj, {"Owner"}))

    def manage_ownership(self):
        """Manage the Owner role for a user on a collection"""
        protect(self.request)
        self.request.RESPONSE.setHeader("Content-Type", "application/json")
        if self.request.method == "POST":
            content_type = self.request.getHeader("Content-Type") or ""
            if content_type.split(";")[0].strip().lower() != "application/json":
                self.request.RESPONSE.setStatus(415)
                error = {"title": "Error", "description": "Send JSON"}
                return json.dumps({"message": "", "errors": [error]})
            data = json.loads(self.request.get("BODY") or "{}")
            uid = data.get("uid", "")
            obl_folder = data.get("obl_folder", "")
            country = data.get("country", "")
            c_folder = data.get("c_folder", "")
            action = data.get("action", "")
            user = None
            wrapped_user = None
            res = {"message": "", "errors": []}
            has_action = action and action in ["add", "remove"]
            if uid and obl_folder and country and c_folder and has_action:
                c_path = "/".join([obl_folder, country, c_folder])
                obj = organisation_collection(
                    self.context, obl_folder, country, c_folder
                )
                if obj is not None and not allowed(change_permissions, obj):
                    self.request.RESPONSE.setStatus(403)
                    error = {"title": "Error", "description": "Not allowed"}
                    res["errors"].append(error)
                    return json.dumps(res)
                try:
                    user = self.context.acl_users.getUser(uid)
                    wrapped_user = user.__of__(self.context.acl_users)
                except Exception:
                    error = {"title": "Error", "description": "User not found"}
                    res["errors"].append(error)
                if wrapped_user:
                    if obj:
                        try:
                            if action == "add":
                                self.add_owner(obj, wrapped_user)
                            elif action == "remove":
                                self.remove_owner(obj, wrapped_user)
                            res["message"] = "Operation completed"
                        except Exception as e:
                            error = {"title": "Error", "description": str(e)}
                            res["errors"].append(error)
                    else:
                        error = {
                            "title": "Error",
                            "description": "Collection not found: {}".format(c_path),
                        }
                        res["errors"].append(error)
            else:
                self.request.RESPONSE.setStatus(400)
                error = {"title": "Error", "description": "Bad request"}
                res["errors"].append(error)
            return json.dumps(res)
