"""Revoking a role from the role management pages or the registry API
reindexes what is inside the collection (BDR, see security_reindex)."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import transaction

from Products.Reportek.api.roles import RolesMGMTAPI
from Products.Reportek.constants import ENGINE_ID


class RevokeCascadeTest(unittest.TestCase):
    def test_removing_the_owner_reindexes_what_is_inside(self):
        obj = Mock()
        obj.get_local_roles_for_userid.return_value = ("Owner", "Reporter")
        user = Mock()
        user.getId.return_value = "u"
        with patch("Products.Reportek.api.roles.notify") as notify:
            RolesMGMTAPI(None, None).remove_owner(obj, user)
        [event] = [c.args[0] for c in notify.call_args_list]
        self.assertIs(event.object, obj)
        self.assertEqual(event.changed_roles, frozenset({"Owner"}))


class Request(dict):
    pass


class RoleViewsTest(unittest.TestCase):
    def tearDown(self):
        # nothing of a test is left for the next one to commit
        transaction.abort()

    def view(self, form, transfer=None):
        from Products.Reportek.views.manage_roles import ManageRoles

        # no RabbitMQ message: the engine does not sync the collections
        engine = SimpleNamespace(col_role_sync_rmq=False)

        def traverse(path, default=None):
            if path == ENGINE_ID:
                return engine
            if path.startswith("/transfers"):
                return transfer
            return default

        view = ManageRoles.__new__(ManageRoles)
        view.context = Mock(unrestrictedTraverse=Mock(side_effect=traverse))
        view.request = Request(form)
        return view

    def collection(self, roles):
        obj = Mock()
        obj.get_local_roles_for_userid.return_value = list(roles)
        return obj

    def test_revoking_reindexes_what_is_inside(self):
        obj = self.collection(["Reporter", "Auditor"])
        view = self.view(
            {
                "collections": ["fgases/de/c1,"],
                "search_type": "users",
                "username": "alice",
                "role": "Reporter",
                "fgases_de_c1": ["Reporter"],
            }
        )
        with patch.object(type(view), "_collection", return_value=obj), patch(
            "Products.Reportek.views.manage_roles.REPORTEK_DEPLOYMENT", "CDR"
        ), patch("Products.Reportek.views.manage_roles.notify") as notify:
            view.revoke_roles()
        [event] = [c.args[0] for c in notify.call_args_list]
        self.assertIs(event.object, obj)
        self.assertEqual(event.changed_roles, frozenset({"Reporter"}))
        obj.manage_setLocalRoles.assert_called_once_with("alice", ["Auditor"])

    def test_bulk_revoking_reindexes_what_is_inside(self):
        obj = self.collection(["Reporter"])
        view = self.view({"members": ["bob"], "bob": "fgases/de/c1"})
        with patch.object(type(view), "_collection", return_value=obj), patch(
            "Products.Reportek.views.manage_roles.notify"
        ) as notify:
            view.bulk_revoke_roles()
        [event] = [c.args[0] for c in notify.call_args_list]
        self.assertIs(event.object, obj)
        self.assertEqual(event.changed_roles, frozenset({"Reporter"}))

    def test_no_event_when_nothing_is_revoked(self):
        obj = self.collection(["Auditor"])
        view = self.view(
            {
                "collections": ["fgases/de/c1,"],
                "search_type": "users",
                "username": "alice",
                "role": "Auditor",
                "fgases_de_c1": [],
            }
        )
        with patch.object(type(view), "_collection", return_value=obj), patch(
            "Products.Reportek.views.manage_roles.REPORTEK_DEPLOYMENT", "CDR"
        ), patch("Products.Reportek.views.manage_roles.notify") as notify:
            view.revoke_roles()
        notify.assert_not_called()

    def test_bdr_transfer_folders(self):
        obj = self.collection(["ClientFG", "ClientODS", "Reporter"])
        transfer = self.collection(["ClientFG", "ClientODS", "ClientCARS"])
        view = self.view(
            {
                "collections": ["fgases/de/c1,"],
                "search_type": "users",
                "username": "alice",
                "role": "ClientFG",
                "fgases_de_c1": ["ClientFG", "ClientODS"],
            },
            transfer=transfer,
        )
        with patch.object(type(view), "_collection", return_value=obj), patch(
            "Products.Reportek.views.manage_roles.REPORTEK_DEPLOYMENT", "BDR"
        ), patch("Products.Reportek.views.manage_roles.notify") as notify:
            view.revoke_roles()
        events = {c.args[0].object: c.args[0] for c in notify.call_args_list}
        self.assertEqual(
            events[obj].changed_roles, frozenset({"ClientFG", "ClientODS"})
        )
        self.assertEqual(
            events[transfer].changed_roles, frozenset({"ClientFG", "ClientODS"})
        )
        transfer.manage_setLocalRoles.assert_called_once_with("alice", ["ClientCARS"])
        # the page shows the role asked for, not the last one of the
        # transfer folder
        rows = view.request["op_results"]
        self.assertEqual({row["role"] for row in rows}, {"ClientFG"})


class EngineRolesTest(unittest.TestCase):
    def test_a_new_owner_reindexes_what_is_inside(self):
        from Products.Reportek.ReportekEngine import ReportekEngine

        engine = ReportekEngine.__new__(ReportekEngine)
        old_owner = MagicMock()
        old_owner.__str__.return_value = "old"
        old_owner.getId.return_value = "old"
        obj = Mock()
        obj.getOwner.return_value = old_owner
        new_user = Mock()
        new_user.__of__ = Mock(return_value=new_user)
        new_user.getId.return_value = "new"
        engine.acl_users = Mock(getUser=Mock(return_value=new_user))
        with patch("Products.Reportek.ReportekEngine.notify") as notify:
            engine.change_ownership(obj, "new", "old")
        [event] = [c.args[0] for c in notify.call_args_list]
        self.assertIs(event.object, obj)
        self.assertEqual(event.changed_roles, frozenset({"Owner"}))

    def test_the_registry_sync_reindexes_when_roles_are_taken_away(self):
        from Products.Reportek.ReportekEngine import ReportekEngine

        roles = {
            "alice": ("Reporter", "Auditor"),
            "bob": ("Reporter",),
            "carol": ("Reporter", "Owner"),
        }
        local_c = Mock()
        local_c.get_local_roles_for_userid.side_effect = lambda e: roles.get(e, ())
        with patch("Products.Reportek.ReportekEngine.notify") as notify:
            changed = ReportekEngine._sync_local_roles(
                local_c,
                [
                    ["alice", ["Reporter"]],
                    ["bob", ["Reporter", "Auditor"]],
                    ["carol", ["Reporter"]],
                ],
            )
        self.assertEqual(
            changed,
            {
                "alice": ["Reporter"],
                "bob": ["Reporter", "Auditor"],
                "carol": ["Reporter"],
            },
        )
        # alice and carol lost a role, bob gained one: one reindex of the
        # collection for what was taken away
        [event] = [c.args[0] for c in notify.call_args_list]
        self.assertEqual(event.changed_roles, frozenset({"Auditor", "Owner"}))
