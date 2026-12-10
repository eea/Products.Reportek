"""While the roles of the users acting on workflow steps are not enforced, the
engine's properties page and the log at startup say so."""

from unittest.mock import patch

from AccessControl import SpecialUsers
from AccessControl.SecurityManagement import newSecurityManager

from Products.Reportek import constants, warn_of_the_workflow_role_check
from Products.Reportek.ReportekEngine import ReportekEngine

from .common import BaseTest


class WorkflowRoleCheckWarningTest(BaseTest):
    def afterSetUp(self):
        super().afterSetUp()
        self.createStandardDependencies()
        self.engine = getattr(self.app, constants.ENGINE_ID)

    def test_none_when_enforced(self):
        self.assertEqual(
            self.engine.workflow_role_check, constants.WORKFLOW_ROLE_CHECK_ENFORCE
        )
        self.assertIsNone(self.engine.workflow_role_check_warning())

    def test_a_warning_when_relaxed(self):
        for mode in (
            constants.WORKFLOW_ROLE_CHECK_LOG,
            constants.WORKFLOW_ROLE_CHECK_OFF,
        ):
            with self.subTest(mode=mode):
                self.engine.workflow_role_check = mode
                warning = self.engine.workflow_role_check_warning()
                self.assertIn("not enforced", warning)
                self.assertIn("(workflow role check: %s)" % mode, warning)

    def page(self):
        self.app.REQUEST["REQUEST_METHOD"] = "GET"
        return self.engine.manage_properties()

    def test_the_properties_page(self):
        # a manager of the site
        newSecurityManager(None, SpecialUsers.system)
        page = self.page()
        self.assertNotIn('class="important-msg"', page)
        self.engine.workflow_role_check = constants.WORKFLOW_ROLE_CHECK_LOG
        page = self.page()
        self.assertIn('class="important-msg"', page)
        self.assertIn("(workflow role check: log)", page)

    def test_the_log_at_startup(self):
        with patch("Products.Reportek.logger") as logger:
            warn_of_the_workflow_role_check(self.app)
            logger.warning.assert_not_called()
            self.engine.workflow_role_check = constants.WORKFLOW_ROLE_CHECK_OFF
            warn_of_the_workflow_role_check(self.app)
            self.assertIn("(workflow role check: off)", logger.warning.call_args[0][0])

    def test_no_engine_no_warning(self):
        with patch("Products.Reportek.logger") as logger, patch.object(
            constants, "ENGINE_ID", "no_such_engine"
        ):
            warn_of_the_workflow_role_check(self.app)
        logger.warning.assert_not_called()

    def test_a_broken_engine_does_not_stop_the_start(self):
        with patch("Products.Reportek.logger") as logger, patch.object(
            ReportekEngine,
            "workflow_role_check_warning",
            side_effect=AttributeError("broken"),
        ):
            warn_of_the_workflow_role_check(self.app)
        logger.exception.assert_called_once()
        logger.warning.assert_not_called()

    def test_startup_warns(self):
        import Products.Reportek as package

        self.engine.workflow_role_check = constants.WORKFLOW_ROLE_CHECK_LOG
        with patch.object(package.Zope2, "app", return_value=self.app), patch.object(
            package, "create_reportek_objects"
        ), patch("transaction.commit"), patch("Products.Reportek.logger") as logger:
            package.startup(None)
        self.assertIn("(workflow role check: log)", logger.warning.call_args[0][0])
