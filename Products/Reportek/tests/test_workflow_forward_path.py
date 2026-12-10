"""A workitem is forwarded only on a transition that leaves its step, and only
when the transition's condition holds, unless a manager forces the route."""

from unittest.mock import patch

from AccessControl.SecurityManagement import newSecurityManager
from zExceptions import BadRequest

from Products.Reportek.constants import WORKFLOW_ROLE_CHECK_ENFORCE

from .test_workflow_roles import (
    LOGGER,
    PASSWORD,
    USER,
    PublishedTestBase,
)


class ForwardPathTest(PublishedTestBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.process = self.env.unrestrictedTraverse(self.env.process_path)
        self.step = self.wi.activity_id
        # as in the processes of CDR and BDR: a step with more than one
        # transition leaving it takes the one whose condition holds
        self.env.getActivity(self.wi.id).split_mode = "xor"
        self.other = [
            a.id for a in self.process.objectValues("Activity") if a.id != self.step
        ][0]

    def act_as(self, roles):
        acl_users = self.app.acl_users
        acl_users.userFolderEditUser(USER, PASSWORD, roles, [])
        newSecurityManager(None, acl_users.getUser(USER).__of__(acl_users))

    def test_only_a_transition_from_the_step(self):
        # even a manager, who may force a route
        self.act_as(["Manager"])
        self.process.addTransition("t_leaving", self.step, self.other)
        self.process.addTransition("t_elsewhere", self.other, self.step)
        destinations = self.env.getDestinations(self.wi.id, "t_leaving")
        self.assertEqual(destinations[0]["activity_to_id"], self.other)
        for path in ("t_elsewhere", "no_such_transition", self.step, ".."):
            with self.assertRaises(BadRequest, msg=path):
                self.env.getDestinations(self.wi.id, path)

    def test_a_path_that_is_not_a_string(self):
        self.process.addTransition("t_leaving", self.step, self.other)
        with self.assertRaises(BadRequest):
            self.env.getDestinations(self.wi.id, ["t_leaving"])

    def test_the_condition_holds_for_users(self):
        self.process.addTransition(
            "t_closed", self.step, self.other, condition="python:False"
        )
        self.process.addTransition(
            "t_open", self.step, self.other, condition="python:True"
        )
        self.act_as(["Member", "Reporter"])
        with self.assertRaises(BadRequest):
            self.env.getDestinations(self.wi.id, "t_closed")
        destinations = self.env.getDestinations(self.wi.id, "t_open")
        self.assertEqual(destinations[0]["activity_to_id"], self.other)

    def test_a_manager_forces_the_route(self):
        self.process.addTransition(
            "t_closed", self.step, self.other, condition="python:False"
        )
        self.act_as(["Manager"])
        destinations = self.env.getDestinations(self.wi.id, "t_closed")
        self.assertEqual(destinations[0]["activity_to_id"], self.other)

    def test_a_transition_to_no_step_of_the_process(self):
        self.process.addTransition("t_nowhere", self.step, "collection")
        self.act_as(["Manager"])
        with self.assertRaises(BadRequest):
            self.env.getDestinations(self.wi.id, "t_nowhere")

    def test_published_forward_with_a_path(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.process.addTransition("t_leaving", self.step, self.other)
        self.env.activateWorkitem(self.wi.id, "openflow_engine")
        self.env.completeWorkitem(self.wi.id, actor="openflow_engine")
        self.set_user_roles(["Manager"])
        with patch(LOGGER):
            self.publish_action("forwardWorkitem", path="t_leaving")
        activities = [w.activity_id for w in self.env.objectValues("Workitem")]
        self.assertIn(self.other, activities)

    def test_users_do_not_pick_a_transition_the_workflow_never_takes(self):
        # on an xor split the workflow takes only a transition whose
        # condition holds: one without a condition is never taken
        self.process.addTransition(
            "t_open", self.step, self.other, condition="python:True"
        )
        self.process.addTransition("t_free", self.step, self.other)
        self.act_as(["Member", "Reporter"])
        with self.assertRaises(BadRequest):
            self.env.getDestinations(self.wi.id, "t_free")
        self.act_as(["Manager"])
        destinations = self.env.getDestinations(self.wi.id, "t_free")
        self.assertEqual(destinations[0]["activity_to_id"], self.other)

    def test_users_do_not_take_one_branch_of_an_and_split(self):
        activity = self.env.getActivity(self.wi.id)
        activity.split_mode = "and"
        self.process.addTransition("t_one", self.step, self.other)
        self.process.addTransition("t_two", self.step, self.other)
        self.act_as(["Member", "Reporter"])
        with self.assertRaises(BadRequest):
            self.env.getDestinations(self.wi.id, "t_one")
        self.act_as(["Manager"])
        self.assertEqual(len(self.env.getDestinations(self.wi.id, "t_one")), 1)
