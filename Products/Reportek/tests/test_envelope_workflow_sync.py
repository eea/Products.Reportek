"""Moving an envelope to the workflow of its new obligations ends its current
step: only for those the properties form offers it to (management screens or
workflow managers), as ReportekEngine.workflow_role_check says."""

from unittest.mock import patch

from AccessControl.SecurityManagement import newSecurityManager
from zExceptions import Unauthorized

from Products.Reportek.constants import (
    WORKFLOW_ROLE_CHECK_ENFORCE,
    WORKFLOW_ROLE_CHECK_LOG,
    WORKFLOW_ROLE_CHECK_OFF,
)

from .test_workflow_roles import PASSWORD, USER, WorkflowTestBase

ENVELOPE_LOGGER = "Products.Reportek.Envelope.logger"


class WorkflowSyncTest(WorkflowTestBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.create_envelope()
        [self.wi] = self.env.objectValues("Workitem")
        wf = self.app.WorkflowEngine
        wf.manage_addProcess("other_process", BeginEnd=1)
        self.other = wf._getOb("other_process").absolute_url(1)
        self.old_process = self.env.process_path
        # someone else works on the current step
        self.env.activateWorkitem(self.wi.id, "someone_else")

    def act_as(self, roles):
        acl_users = self.app.acl_users
        if USER in acl_users.getUserNames():
            acl_users.userFolderEditUser(USER, PASSWORD, roles, [])
        else:
            acl_users.userFolderAddUser(USER, PASSWORD, roles, [])
        newSecurityManager(None, acl_users.getUser(USER).__of__(acl_users))

    def sync(self):
        env = self.env
        with patch.object(
            self.app.WorkflowEngine.__class__,
            "findProcess",
            return_value=(0, self.other),
        ):
            env.manage_editEnvelope(
                env.title,
                env.descr,
                env.year,
                env.endyear,
                env.partofyear,
                env.country,
                env.locality,
                dataflow_uris=["http://rod.eionet.eu.int/obligations/9"],
                sync_process="sync",
            )

    def test_refused_to_users_the_form_does_not_offer_it_to(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.act_as(["Member"])
        with patch(ENVELOPE_LOGGER) as logger:
            with self.assertRaises(Unauthorized):
                self.sync()
        self.assertIn("Workflow sync check", logger.warning.call_args[0][0])
        self.assertEqual(self.env.process_path, self.old_process)
        self.assertEqual(self.wi.status, "active")

    def test_managers_move_the_envelope(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.act_as(["Manager"])
        self.sync()
        self.assertEqual(self.env.process_path, self.other)

    def test_log_mode_only_reports(self):
        self.mode(WORKFLOW_ROLE_CHECK_LOG)
        self.act_as(["Member"])
        with patch(ENVELOPE_LOGGER) as logger:
            self.sync()
        self.assertEqual(self.env.process_path, self.other)
        logger.warning.assert_called_once()

    def test_off_checks_nothing(self):
        self.mode(WORKFLOW_ROLE_CHECK_OFF)
        self.act_as(["Member"])
        with patch(ENVELOPE_LOGGER) as logger:
            self.sync()
        self.assertEqual(self.env.process_path, self.other)
        logger.warning.assert_not_called()

    def test_editing_without_sync_is_not_checked(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.act_as(["Member"])
        env = self.env
        env.manage_editEnvelope(
            "new title",
            env.descr,
            env.year,
            env.endyear,
            env.partofyear,
            env.country,
            env.locality,
            dataflow_uris=["http://rod.eionet.eu.int/obligations/9"],
        )
        self.assertEqual(env.title, "new title")
        self.assertEqual(env.process_path, self.old_process)

    def test_users_who_see_the_management_screens_move_it(self):
        # as the properties form offers them the checkbox
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.act_as(["Member"])
        self.env.manage_permission(
            "View management screens", ["Member", "Manager"], acquire=0
        )
        self.sync()
        self.assertEqual(self.env.process_path, self.other)

    def test_workflow_managers_move_it(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.act_as(["Member"])
        self.env.manage_permission("Manage OpenFlow", ["Member", "Manager"], acquire=0)
        self.sync()
        self.assertEqual(self.env.process_path, self.other)
