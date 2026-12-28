"""A workitem assigned to a user is completed or deactivated by that user (or a
manager), whichever published action completes it."""

from unittest.mock import patch

from AccessControl.SecurityManagement import newSecurityManager
from Acquisition import aq_base
from zExceptions import Unauthorized

from Products.Reportek.constants import (
    WORKFLOW_ROLE_CHECK_ENFORCE,
    WORKFLOW_ROLE_CHECK_LOG,
    WORKFLOW_ROLE_CHECK_OFF,
)

from .test_workflow_roles import (
    LOGGER,
    USER,
    PublishedTestBase,
)


class WorkOfOthersTest(PublishedTestBase):
    def test_others_may_not_complete_a_step_assigned_to_someone(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        self.assertRefusedByTheCheck(
            "completeWorkitem", verdict="refused (assigned to another user)"
        )
        self.assertEqual(self.wi.status, "active")

    def test_others_may_not_deactivate_a_step_assigned_to_someone(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        self.assertRefusedByTheCheck(
            "inactivateWorkitem", verdict="refused (assigned to another user)"
        )
        self.assertEqual(self.wi.status, "active")

    def test_a_step_without_roles_assigned_to_someone_is_theirs(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_step_roles()
        self.env.activateWorkitem(self.wi.id, "someone_else")
        self.assertRefusedByTheCheck(
            "completeWorkitem", verdict="refused (assigned to another user)"
        )
        self.assertEqual(self.wi.status, "active")

    def test_the_assigned_user_completes(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id, USER)
        with patch(LOGGER) as logger:
            self.publish_action("completeWorkitem")
        self.assertEqual(self.wi.status, "complete")
        self.assertEqual(logger.log.call_args[0][3], "allowed")

    def test_log_mode_only_reports(self):
        self.mode(WORKFLOW_ROLE_CHECK_LOG)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER) as logger:
            self.publish_action("completeWorkitem")
        self.assertEqual(self.wi.status, "complete")
        self.assertEqual(
            logger.log.call_args[0][3], "refused (assigned to another user)"
        )

    # --- who else may ----------------------------------------------------

    def test_managers_may_complete_a_step_assigned_to_someone(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Manager"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER) as logger:
            self.publish_action("completeWorkitem")
        self.assertEqual(self.wi.status, "complete")
        self.assertEqual(logger.log.call_args[0][3], "allowed (manager)")

    def test_the_assigned_user_deactivates(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, USER)
        with patch(LOGGER):
            self.publish_action("inactivateWorkitem")
        self.assertEqual(self.wi.status, "inactive")

    def test_a_step_assigned_to_nobody_follows_the_roles(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id)  # no actor
        self.assertEqual(self.wi.actor, "")
        with patch(LOGGER):
            self.publish_action("completeWorkitem")
        self.assertEqual(self.wi.status, "complete")

    def test_another_user_takes_over_a_deactivated_step(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        self.env.inactivateWorkitem(self.wi.id)
        self.assertEqual(self.wi.actor, "")
        with patch(LOGGER):
            self.publish_action("activateWorkitem")
            self.assertEqual(self.wi.actor, USER)
            self.publish_action("completeWorkitem")
        self.assertEqual(self.wi.status, "complete")

    # --- the other published actions that complete a step ---------------

    def test_a_dummy_step_runner_does_not_complete_a_users_step(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER) as logger:
            with self.assertRaises(Unauthorized):
                self.publish_action("manageDummyActivity")
        self.assertIn(
            "refused (not a dummy step)",
            logger.warning.call_args[0][0] % logger.warning.call_args[0][1:],
        )
        self.assertEqual(self.wi.status, "active")

    def test_an_automatic_step_runner_does_not_complete_a_users_step(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER):
            with self.assertRaises(Unauthorized):
                self.publish_action("startAutomaticApplication")
        self.assertEqual(self.wi.status, "active")

    def complete_from_another_action(self):
        """As an application does when published: the request publishes
        something else, which completes the step with actor openflow_engine."""
        request = self.app.REQUEST
        request["PUBLISHED"] = object()
        user = self.app.acl_users.getUser(USER).__of__(self.app.acl_users)
        newSecurityManager(request, user)
        self.env.completeWorkitem(self.wi.id, actor="openflow_engine")

    def test_an_application_does_not_complete_a_users_step(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER) as logger:
            with self.assertRaises(Unauthorized):
                self.complete_from_another_action()
        self.assertEqual(
            logger.log.call_args[0][3], "refused (assigned to another user)"
        )
        self.assertEqual(self.wi.status, "active")

    def test_an_application_completes_an_automatic_step(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member"])
        self.env.activateWorkitem(self.wi.id, "openflow_engine")
        with patch.object(
            aq_base(self.env).__class__, "_is_manual_step", return_value=False
        ), patch(LOGGER) as logger:
            self.complete_from_another_action()
        self.assertEqual(self.wi.status, "complete")
        logger.log.assert_not_called()

    def test_code_outside_a_request_is_not_checked(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        self.app.REQUEST.other.pop("PUBLISHED", None)
        with patch(LOGGER) as logger:
            self.env.completeWorkitem(self.wi.id, actor="openflow_engine")
        self.assertEqual(self.wi.status, "complete")
        logger.log.assert_not_called()

    # --- the step-kind check and the request check ------------------------

    def test_managers_may_run_a_step_runner_on_any_step(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Manager"])
        with patch(LOGGER):
            self.publish_action("manageDummyActivity")
        self.assertEqual(self.wi.status, "complete")

    def test_off_checks_no_step_kind(self):
        self.mode(WORKFLOW_ROLE_CHECK_OFF)
        with patch(LOGGER) as logger:
            self.publish_action("manageDummyActivity")
        self.assertEqual(self.wi.status, "complete")
        logger.warning.assert_not_called()

    def test_a_dummy_step_runner_on_a_dummy_step(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member", "Reporter"])
        activity = self.env.getActivity(self.wi.id)
        with patch.object(
            aq_base(activity).__class__, "isDummy", return_value=True
        ), patch.object(
            aq_base(self.env).__class__, "_is_manual_step", return_value=False
        ), patch(LOGGER) as logger:
            self.publish_action("manageDummyActivity")
        self.assertEqual(self.wi.status, "complete")
        logger.warning.assert_not_called()

    def test_a_script_has_no_published_request(self):
        from Products.Reportek.EnvelopeInstance import EnvelopeInstance

        with patch("Products.Reportek.EnvelopeInstance.getRequest", return_value=None):
            for request in (None, {"PUBLISHED": object()}, "request"):
                holder = type("Holder", (), {"REQUEST": request})()
                self.assertFalse(EnvelopeInstance._in_published_request(holder))

    def test_the_qa_service_delivers_for_a_users_step(self):
        # an application attached to a step a user works on
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Member"])
        self.engine.qa_service_accounts = [USER]
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER) as logger:
            self.complete_from_another_action()
        self.assertEqual(self.wi.status, "complete")
        logger.log.assert_not_called()

    def test_the_request_is_found_without_acquisition(self):
        from Products.Reportek.EnvelopeInstance import EnvelopeInstance

        holder = type("Holder", (), {"REQUEST": None})()
        request = self.app.REQUEST
        request["PUBLISHED"] = object()
        with patch(
            "Products.Reportek.EnvelopeInstance.getRequest", return_value=request
        ):
            self.assertTrue(EnvelopeInstance._in_published_request(holder))
