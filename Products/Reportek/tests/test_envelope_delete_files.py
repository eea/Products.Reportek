"""The files of an envelope are added, changed, deleted, moved or renamed by the
user working on it (or a manager), not once it is released; the workflow
itself is for managers."""

from unittest.mock import Mock, patch

from AccessControl import Unauthorized
from AccessControl.SecurityManagement import newSecurityManager
from zExceptions import BadRequest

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


class DeleteFilesTest(PublishedTestBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.env.manage_permission("Delete objects", ["Member", "Manager"], acquire=1)
        self.env.manage_addProduct["Reportek"].manage_addHyperlink(
            id="link", hyperlinkurl="http://example.com"
        )

    def delete(self):
        return self.publish_action("manage_delObjects", ids=["link"])

    def test_refused_when_no_step_is_active_for_the_user(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER):
            with self.assertRaises(Unauthorized):
                self.delete()
        self.assertIn("link", self.env.objectIds())

    def test_the_user_working_on_the_envelope_deletes(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, USER)
        with patch(LOGGER):
            self.delete()
        self.assertNotIn("link", self.env.objectIds())

    def test_log_mode_only_reports(self):
        self.mode(WORKFLOW_ROLE_CHECK_LOG)
        with patch(LOGGER) as logger:
            self.delete()
        self.assertNotIn("link", self.env.objectIds())
        self.assertEqual(
            logger.log.call_args[0][3], "refused (no workitem active for them)"
        )

    def test_code_deletes_without_the_check(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        with patch(LOGGER) as logger:
            self.env.manage_delObjects(["link"])
        self.assertNotIn("link", self.env.objectIds())
        logger.log.assert_not_called()

    def test_managers_delete(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Manager"])
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER) as logger:
            self.delete()
        self.assertNotIn("link", self.env.objectIds())
        self.assertEqual(logger.log.call_args[0][3], "allowed (manager)")

    def test_off_checks_nothing(self):
        self.mode(WORKFLOW_ROLE_CHECK_OFF)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER) as logger:
            self.delete()
        self.assertNotIn("link", self.env.objectIds())
        logger.log.assert_not_called()

    # --- the other ways a user removes a file -----------------------------

    def test_webdav_delete_is_checked(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER):
            with self.assertRaises(Unauthorized):
                self.publish_action("link/DELETE")
        self.assertIn("link", self.env.objectIds())

    def test_webdav_delete_by_the_user_working_on_it(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, USER)
        with patch(LOGGER):
            self.publish_action("link/DELETE")
        self.assertNotIn("link", self.env.objectIds())

    def test_moving_a_file_away_is_checked(self):
        # cut and paste elsewhere, WebDAV MOVE, rename, WebDAV COPY over an
        # existing file: the request publishes these, each ends in _delObject
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        user = self.app.acl_users.getUser(USER).__of__(self.app.acl_users)
        newSecurityManager(self.app.REQUEST, user)
        for name in (
            "manage_pasteObjects",
            "MOVE",
            "manage_renameObject",
            "manage_renameObjects",
            "COPY",
        ):

            def published():
                pass

            published.__name__ = name
            self.app.REQUEST["PUBLISHED"] = published
            with patch(LOGGER):
                with self.assertRaises(Unauthorized, msg=name):
                    self.env._delObject("link")
        self.assertIn("link", self.env.objectIds())

    def test_not_in_a_released_envelope(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, USER)
        self.env.released = 1
        with patch(LOGGER) as logger:
            with self.assertRaises(Unauthorized):
                self.delete()
        self.assertEqual(logger.log.call_args[0][3], "refused (released)")
        self.assertIn("link", self.env.objectIds())

    def test_a_step_assigned_to_nobody(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id)
        self.assertEqual(self.wi.actor, "")
        with patch(LOGGER):
            self.delete()
        self.assertNotIn("link", self.env.objectIds())

    # --- the workflow is not a file ----------------------------------------

    def test_users_do_not_remove_the_workflow(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, USER)
        with patch(LOGGER):
            with self.assertRaises(Unauthorized):
                self.publish_action("manage_delObjects", ids=[self.wi.id])
        self.assertIn(self.wi.id, self.env.objectIds())

    def test_managers_remove_a_workitem(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.set_user_roles(["Manager"])
        with patch(LOGGER):
            self.publish_action("manage_delObjects", ids=[self.wi.id])
        self.assertNotIn(self.wi.id, self.env.objectIds())

    # --- manage_deleteFeedback deletes feedback only -----------------------

    def test_delete_feedback_deletes_only_feedback(self):
        for file_id in ("link", self.wi.id, "no_such_id", ["link"]):
            with self.assertRaises(BadRequest, msg=repr(file_id)):
                self.env.manage_deleteFeedback(file_id=file_id)
        self.assertIn("link", self.env.objectIds())

    def test_delete_feedback(self):
        from DateTime import DateTime
        from Products.Reportek.Feedback import ReportFeedback

        self.env._setObject("fb", ReportFeedback("fb", DateTime(), "a feedback"))
        request = Mock()
        self.env.manage_deleteFeedback(file_id="fb", REQUEST=request)
        self.assertNotIn("fb", self.env.objectIds())


class AddFilesTest(PublishedTestBase):
    """Uploads, conversions and edits of the files: by the user working on
    the envelope (or a manager), not once it is released."""

    def afterSetUp(self):
        super().afterSetUp()
        for permission in ("Add Envelopes", "Change Envelopes"):
            self.env.manage_permission(permission, ["Member", "Manager"], acquire=1)
        self.env.manage_addProduct["Reportek"].manage_addDocument(
            "doc.txt", "", "content"
        )

    def add_link(self):
        return self.publish_action(
            "manage_addHyperlink", id="new_link", hyperlinkurl="http://example.com"
        )

    def test_others_do_not_add_files(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER):
            with self.assertRaises(Unauthorized):
                self.add_link()
        self.assertNotIn("new_link", self.env.objectIds())

    def test_the_user_working_on_it_adds_files(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, USER)
        with patch(LOGGER):
            self.add_link()
        self.assertIn("new_link", self.env.objectIds())

    def test_not_in_a_released_envelope(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, USER)
        self.env.released = 1
        with patch(LOGGER):
            with self.assertRaises(Unauthorized):
                self.add_link()

    def test_others_do_not_replace_the_content_of_a_file(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER):
            with self.assertRaises(Unauthorized):
                self.publish_action("doc.txt/manage_file_upload", file="replaced")
            with self.assertRaises(Unauthorized):
                self.publish_action("doc.txt/manage_editDocument", title="renamed")

    def test_workflow_actions_adding_files_are_not_checked(self):
        # a conversion run by the workflow in the request of a user who
        # completes their step
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        self.app.REQUEST["PUBLISHED"] = self.env.completeWorkitem
        with patch(LOGGER) as logger:
            self.env.manage_addProduct["Reportek"].manage_addHyperlink(
                id="converted", hyperlinkurl="http://example.com"
            )
        self.assertIn("converted", self.env.objectIds())
        logger.log.assert_not_called()

    def test_others_do_not_change_a_hyperlink(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.manage_addProduct["Reportek"].manage_addHyperlink(
            id="a_link", hyperlinkurl="http://example.com"
        )
        self.env.activateWorkitem(self.wi.id, "someone_else")
        with patch(LOGGER):
            with self.assertRaises(Unauthorized):
                self.publish_action(
                    "a_link/manage_editHyperlink", hyperlinkurl="http://other.example"
                )
        self.assertEqual(self.env.a_link.hyperlinkurl, "http://example.com")

    def test_an_action_on_something_else_is_not_an_edit_of_this_envelope(self):
        self.app.REQUEST["PUBLISHED"] = self.app.collection.manage_addEnvelope
        self.assertFalse(self.env._user_edits_files())
        self.app.REQUEST["PUBLISHED"] = self.env.manage_addHyperlink
        self.assertTrue(self.env._user_edits_files())

    def test_files_brought_in_from_elsewhere_are_checked(self):
        # WebDAV COPY or MOVE, paste: the request publishes a method of the
        # source, in another envelope
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        user = self.app.acl_users.getUser(USER).__of__(self.app.acl_users)
        newSecurityManager(self.app.REQUEST, user)
        for name in ("COPY", "MOVE", "manage_pasteObjects"):

            def published():
                pass

            published.__name__ = name
            self.app.REQUEST["PUBLISHED"] = published
            with patch(LOGGER):
                with self.assertRaises(Unauthorized, msg=name):
                    self.env.manage_addHyperlink(
                        id="copied", hyperlinkurl="http://example.com"
                    )
        self.assertNotIn("copied", self.env.objectIds())

    def test_code_acting_as_the_owner_is_not_checked(self):
        self.mode(WORKFLOW_ROLE_CHECK_ENFORCE)
        self.env.activateWorkitem(self.wi.id, "someone_else")
        request = self.app.REQUEST
        request["PUBLISHED"] = self.env.manage_addHyperlink
        request._reportek_as_owner = True
        try:
            with patch(LOGGER) as logger:
                self.env.manage_addHyperlink(
                    id="by_owner", hyperlinkurl="http://example.com"
                )
        finally:
            request._reportek_as_owner = False
        self.assertIn("by_owner", self.env.objectIds())
        logger.log.assert_not_called()
