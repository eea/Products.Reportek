"""Restricting the files of an envelope from the public, or making them
public: only its files (documents, feedback, hyperlinks)."""

from unittest.mock import Mock, patch

from Acquisition import aq_base
from Testing import ZopeTestCase
from zExceptions import BadRequest

from .common import BaseTest, ConfigureReportek
from .fileuploadmock import FileUploadMock
from .utils import create_temp_reposit

ZopeTestCase.installProduct("Reportek")


class RestrictionsTest(BaseTest, ConfigureReportek):
    def afterSetUp(self):
        super().afterSetUp()
        self._cleanup_temp_reposit = create_temp_reposit()
        self.createStandardDependencies()
        self.createStandardCollection()
        self.envelope = self.createStandardEnvelope()
        add = self.envelope.manage_addProduct["Reportek"].manage_addDocument
        add("data.txt", "Title", FileUploadMock("C:\\TEMP\\data.txt", "content"))
        self.document = self.envelope["data.txt"]

    def beforeTearDown(self):
        self._cleanup_temp_reposit()

    def public(self, ob):
        return ob.acquiredRolesAreUsedBy("View") == "CHECKED"

    def test_a_file_by_its_id(self):
        # one id, as a form with one value sends it
        self.envelope.manage_restrict("data.txt")
        self.assertFalse(self.public(self.document))
        self.envelope.manage_unrestrict("data.txt")
        self.assertTrue(self.public(self.document))
        self.envelope.manage_restrict(["data.txt"])
        self.assertFalse(self.public(self.document))

    def test_what_is_not_in_the_envelope_is_refused(self):
        deep = "[" * 5000 + "]" * 5000
        for ids in (
            ["../data.txt"],
            ["missing.txt"],
            [None],
            [""],
            "['a', 1]",
            "[x",
            deep,
        ):
            for method in (
                self.envelope.manage_restrict,
                self.envelope.manage_unrestrict,
            ):
                with self.subTest(ids=ids, method=method.__name__):
                    with self.assertRaises(BadRequest):
                        method(ids)
        # nothing changed
        self.assertTrue(self.public(self.document))

    def test_only_its_files_change(self):
        # as a workflow script: all the objects of the envelope
        workitem = self.envelope.getListOfWorkitems()[0]
        self.envelope.manage_restrict(self.envelope.objectIds())
        self.assertFalse(self.public(self.document))
        self.assertTrue(self.public(workitem))
        workitem.manage_permission("View", ["Manager"], acquire=0)
        self.envelope.manage_unrestrict(self.envelope.objectIds())
        self.assertTrue(self.public(self.document))
        self.assertFalse(self.public(workitem))

    def test_a_list_as_its_text(self):
        # a link of the envelope pages: ?ids=<dtml-var "objectIds(...)">
        self.envelope.manage_restrict(str(["data.txt"]))
        self.assertFalse(self.public(self.document))
        self.envelope.manage_unrestrict(" ['data.txt'] ")
        self.assertTrue(self.public(self.document))

    def test_nothing_named(self):
        with self.assertRaises(ValueError):
            self.envelope.manage_restrict()

    def test_the_messages(self):
        request = Mock()
        # (acquired from the collection)
        dialog = aq_base(self.envelope).messageDialog = Mock(return_value="page")
        self.envelope.manage_restrict(["data.txt"], REQUEST=request)
        self.assertEqual(
            dialog.call_args[1]["message"], "The files are now restricted!"
        )
        self.envelope.manage_unrestrict(["data.txt"], REQUEST=request)
        self.assertEqual(dialog.call_args[1]["message"], "The files are now public!")

    def test_in_a_restricted_workflow_only_managers_make_files_public(self):
        self.envelope.manage_restrict(["data.txt"])
        process = self.envelope.unrestrictedTraverse(self.envelope.process_path)
        process.restricted = True
        not_a_manager = Mock(checkPermission=Mock(return_value=False))
        with patch(
            "Products.Reportek.Envelope.getSecurityManager",
            return_value=not_a_manager,
        ), patch("Products.Reportek.Envelope.error_response") as error:
            self.envelope.manage_unrestrict(["data.txt"])
        self.assertIn("restricted workflow", error.call_args[0][1])
        self.assertFalse(self.public(self.document))
        # a manager does
        a_manager = Mock(checkPermission=Mock(return_value=True))
        with patch(
            "Products.Reportek.Envelope.getSecurityManager", return_value=a_manager
        ):
            self.envelope.manage_unrestrict(["data.txt"])
        self.assertTrue(self.public(self.document))
