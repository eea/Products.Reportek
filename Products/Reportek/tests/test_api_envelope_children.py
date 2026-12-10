"""The envelopes API lists only the files, feedbacks and attachments the user
may view."""

import unittest
from unittest.mock import MagicMock, Mock, patch

from Products.Reportek.api import envelopes
from Products.Reportek.api.envelopes import EnvelopesAPI


class APIChildrenTest(unittest.TestCase):
    def api(self, children):
        envelope = Mock()
        envelope.objectValues.return_value = children
        envelope.getZipInfo.return_value = []
        context = Mock()
        context.restrictedTraverse.return_value = envelope
        return EnvelopesAPI(context, None)

    def child(self, name, allowed):
        child = MagicMock()
        child.absolute_url.return_value = name
        child.allowed = allowed
        child.objectValues.return_value = []
        return child

    def viewable(self):
        security = Mock()
        security.checkPermission.side_effect = lambda perm, obj: obj.allowed
        return patch.object(envelopes, "getSecurityManager", return_value=security)

    def test_files_the_user_may_not_view_are_left_out(self):
        api = self.api([self.child("open", True), self.child("restricted", False)])
        with self.viewable():
            files = api.get_files("/env")["documents"]
        self.assertEqual([f["url"] for f in files], ["open"])

    def test_feedbacks_the_user_may_not_view_are_left_out(self):
        api = self.api([self.child("open", True), self.child("restricted", False)])
        with self.viewable():
            feedbacks = api.get_feedbacks("/env")["feedbacks"]
        self.assertEqual([f["url"] for f in feedbacks], ["open"])

    def test_attachments_the_user_may_not_view_are_left_out(self):
        feedback = self.child("feedback", True)
        feedback.objectValues.return_value = [
            self.child("open_file", True),
            self.child("restricted_file", False),
        ]
        api = self.api([feedback])
        with self.viewable():
            [fb] = api.get_feedbacks("/env")["feedbacks"]
        self.assertEqual([a["url"] for a in fb["attachments"]], ["open_file"])
