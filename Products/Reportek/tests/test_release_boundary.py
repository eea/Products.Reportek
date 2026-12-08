"""Releasing an envelope: by the workflow (release_envelope, not published),
or by hand by a manager (release_envelope_manual)."""

import unittest

from AccessControl.Permissions import view_management_screens

from Products.Reportek.Envelope import Envelope
from Products.Reportek.permissions import release_envelopes

from .test_security_fixes import permission_of


class ReleaseBoundaryTest(unittest.TestCase):
    def test_the_methods_of_the_workflow_are_not_published(self):
        # the publisher publishes nothing without a docstring
        for name in ("release_envelope", "unrelease_envelope"):
            self.assertFalse(getattr(Envelope, name).__doc__, name)
            self.assertEqual(permission_of(Envelope, name), release_envelopes)

    def test_by_hand_only_for_managers(self):
        for name in ("release_envelope_manual", "unrelease_envelope_manual"):
            self.assertTrue(getattr(Envelope, name).__doc__, name)
            self.assertEqual(permission_of(Envelope, name), view_management_screens)
