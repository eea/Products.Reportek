"""The zodbupdate rules for the classes Zope 4 removed."""

import importlib
import unittest

from Products.Reportek import zodbupdate_renames as zr


class NameCaller:
    """Stands in for ZPublisher.BeforeTraverse.NameCaller."""

    def __init__(self, name):
        self.name = name


class RenamesTest(unittest.TestCase):
    def test_removed_classes_become_the_placeholder(self):
        module, name = zr._REMOVED.split(" ")
        self.assertIs(zr.RemovedObject, getattr(importlib.import_module(module), name))
        self.assertTrue(zr.RENAMES)
        self.assertEqual({zr._REMOVED}, set(zr.RENAMES.values()))

    def test_entry_points(self):
        self.assertIs(zr.RENAMES, zr.renames())
        self.assertIs(zr.DECODES, zr.decodes())
        self.assertEqual(
            [zr.decode_app_before_traverse],
            zr.DECODES[("OFS.Application", "Application")],
        )


class DecodeAppBeforeTraverseTest(unittest.TestCase):
    def decode(self, hooks):
        state = {"__before_traverse__": dict(hooks), "title": "Zope"}
        return zr.decode_app_before_traverse(state), state

    def test_not_a_dict(self):
        self.assertFalse(zr.decode_app_before_traverse(None))
        self.assertFalse(zr.decode_app_before_traverse(["state"]))

    def test_no_hooks(self):
        state = {"title": "Zope"}
        self.assertFalse(zr.decode_app_before_traverse(state))
        self.assertEqual({"title": "Zope"}, state)

    def test_hooks_not_a_dict(self):
        state = {"__before_traverse__": ["hook"]}
        self.assertFalse(zr.decode_app_before_traverse(state))
        self.assertEqual(["hook"], state["__before_traverse__"])

    def test_keeps_the_other_hooks(self):
        keep = NameCaller("VirtualHostMonster")
        modified, state = self.decode({(1, "vhm"): ("vhm", keep)})
        self.assertFalse(modified)
        self.assertEqual({(1, "vhm"): ("vhm", keep)}, state["__before_traverse__"])

    def test_removes_the_removed_hooks(self):
        class RemovedObject:  # a class of that name that is not loaded yet
            pass

        keep = NameCaller("VirtualHostMonster")
        hooks = {
            (1, "a"): ("a", zr.RemovedObject()),  # (name, hook)
            (2, "b"): zr.RemovedObject(),  # the hook itself
            (3, "c"): ("c", RemovedObject()),
            (4, "d"): ("d", NameCaller("SiteRoot")),
            (5, "e"): ("e", keep),
        }
        modified, state = self.decode(hooks)
        self.assertTrue(modified)
        self.assertEqual({(5, "e"): ("e", keep)}, state["__before_traverse__"])
        self.assertEqual("Zope", state["title"])

    def test_drops_the_hooks_when_none_is_left(self):
        modified, state = self.decode({(1, "a"): ("a", NameCaller("SiteRoot"))})
        self.assertTrue(modified)
        self.assertEqual({"title": "Zope"}, state)

    def test_a_name_caller_without_a_name_stays(self):
        hook = NameCaller("x")
        del hook.name
        modified, state = self.decode({(1, "a"): ("a", hook)})
        self.assertFalse(modified)
        self.assertIn((1, "a"), state["__before_traverse__"])
