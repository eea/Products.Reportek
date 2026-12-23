"""Behaviour of functions that were split into smaller steps: the query
string helper of collections, the export data of deliveries, cataloging,
UNS subscriptions and zipped QA feedback."""

import unittest
import zipfile
from io import BytesIO
from types import MethodType
from unittest.mock import MagicMock, Mock, call, patch

from Products.Reportek import BaseDelivery as delivery_module
from Products.Reportek import catalog as catalog_module
from Products.Reportek import constants
from Products.Reportek.BaseDelivery import BaseDelivery
from Products.Reportek.BaseRemoteApplication import BaseRemoteApplication
from Products.Reportek.catalog import ReportekCatalog
from Products.Reportek.Collection import Collection
from Products.Reportek.constants import FEEDBACKTEXT_LIMIT
from Products.Reportek.Converters import Converters
from Products.Reportek.EnvelopeCustomDataflows import EnvelopeCustomDataflows
from Products.Reportek.ReportekEngine import ReportekEngine
from Products.Reportek.zip_content import ZZipFile

from .common import BaseTest
from .utils import create_temp_reposit

LOCALITY = "http://rod.eionet.europa.eu/schema.rdf#locality"
OBLIGATION = "http://rod.eionet.europa.eu/schema.rdf#obligation"
EVENT_TYPE = "http://rod.eionet.europa.eu/schema.rdf#event_type"


class ChangeQueryStringTest(unittest.TestCase):
    def change(self, query, parameter=None, value=None):
        return Collection.changeQueryString2Dict(None, query, parameter, value)

    def items(self, *args):
        # the order matters: changeQueryString2 joins the items in it
        return list(self.change(*args).items())

    def test_the_query_string_is_read_into_a_dict(self):
        self.assertEqual(
            self.items("a=1&b=x=y&c"),
            [("a", "1"), ("b", "x=y"), ("c", "")],
        )

    def test_a_parameter_is_set(self):
        self.assertEqual(self.items("a=1&b=2", "a", "3"), [("a", "3"), ("b", "2")])
        self.assertEqual(self.items("a=1", "b", "2"), [("a", "1"), ("b", "2")])

    def test_a_parameter_without_a_value_is_removed(self):
        self.assertEqual(self.items("a=1&b=2", "a"), [("b", "2")])
        # removing one that is not there, or that cannot be a key, is no error
        self.assertEqual(self.items("a=1", "z"), [("a", "1")])
        self.assertEqual(self.items("a=1", ["a"]), [("a", "1")])

    def test_a_dict_sets_and_removes_several(self):
        self.assertEqual(
            self.items("a=1&b=2", {"a": None, "c": "3", "z": None}),
            [("b", "2"), ("c", "3")],
        )
        # the value is not used with a dict
        self.assertEqual(
            self.items("a=1", {"b": "2"}, "ignored"), [("a", "1"), ("b", "2")]
        )


class ExportDataTest(unittest.TestCase):
    def delivery(self, feedback_titles=(), company_meta=("", ""), **parent):
        d = Mock()
        d.objectValues.return_value = [Mock(title=t) for t in feedback_titles]
        d.aq_parent = Mock(spec=["get_zope_company_meta", "title", "id"] + list(parent))
        d.aq_parent.get_zope_company_meta.return_value = company_meta
        d.aq_parent.title = "Parent title"
        d.aq_parent.id = "parent_id"
        for key, value in parent.items():
            setattr(d.aq_parent, key, value)
        d.getObligations.return_value = [("Obligation A", "uri-a"), ("B", "uri-b")]
        d.absolute_url_path.return_value = "/fgases/ro/1/env"
        d.getCountryName.return_value = "Romania"
        d.title = "Title"
        d.id = "env"
        d.year = 2020
        d.endyear = 2021
        d._export_company = MethodType(BaseDelivery._export_company, d)
        return d

    def export(self, d, format="xls", can_view=True, deployment="CDR"):
        self.sm = Mock()
        self.sm.checkPermission.return_value = can_view
        with patch.object(
            delivery_module, "getSecurityManager", return_value=self.sm
        ), patch.object(delivery_module, "REPORTEK_DEPLOYMENT", deployment):
            return BaseDelivery.get_export_data(d, format=format)

    def test_a_user_who_cannot_view_gets_nothing(self):
        d = self.delivery()
        self.assertEqual(self.export(d, can_view=False), {})
        self.sm.checkPermission.assert_called_once_with("View", d)

    def test_only_xls_has_data(self):
        self.assertEqual(self.export(self.delivery(), format="csv"), {})

    def test_the_data_of_a_cdr_delivery(self):
        d = self.delivery()
        self.assertEqual(
            self.export(d),
            {
                "company_id": "-",
                "path": "/fgases/ro/1/env",
                "country": "Romania",
                "company": "-",
                "userid": "-",
                "title": "Title",
                "id": "env",
                "years": "2020-2021",
                "end_year": 2021,
                "obligation": "Obligation A",
                "accepted": True,
            },
        )
        d.objectValues.assert_called_once_with("Report Feedback")

    def test_a_delivery_refused_by_feedback_is_not_accepted(self):
        for title in (
            "Data delivery was not acceptable",
            "Non-acceptance of F-gas report",
        ):
            d = self.delivery(feedback_titles=["Other", title, "More"])
            self.assertFalse(self.export(d)["accepted"])

    def test_other_feedback_leaves_the_delivery_accepted(self):
        d = self.delivery(feedback_titles=["Other", "Data delivery was acceptable"])
        self.assertTrue(self.export(d)["accepted"])

    def test_a_bdr_delivery_has_its_company(self):
        d = self.delivery(company_meta=("ACME", "acme_user"), company_id="42")
        data = self.export(d, deployment="BDR")
        self.assertEqual(
            (data["company_id"], data["company"], data["userid"]),
            ("42", "ACME", "acme_user"),
        )

    def test_a_bdr_delivery_without_company_meta_uses_its_parent(self):
        d = self.delivery(company_meta=(b"", None))
        data = self.export(d, deployment="BDR")
        self.assertEqual(
            (data["company"], data["userid"]), ("Parent title", "parent_id")
        )

    def test_bytes_are_decoded(self):
        d = self.delivery(company_meta=("ACMÉ".encode(), "u"))
        d.title = "Titlé".encode()
        data = self.export(d, deployment="BDR")
        self.assertEqual((data["company"], data["title"]), ("ACMÉ", "Titlé"))

    def test_without_obligations_the_obligation_is_unknown(self):
        d = self.delivery()
        d.getObligations.return_value = []
        self.assertEqual(self.export(d)["obligation"], "Unknown")


class CatalogObjectTest(unittest.TestCase):
    def catalog(self, indexes=("a", "b")):
        cat = Mock()
        cat._catalog.indexes = dict.fromkeys(indexes)
        for helper in ("_indexable", "_log_index_values"):
            setattr(cat, helper, MethodType(getattr(ReportekCatalog, helper), cat))
        return cat

    def test_an_indexable_object_is_cataloged_as_it_is(self):
        cat = self.catalog()
        obj = Mock()
        with patch.object(
            catalog_module.IIndexableObject, "providedBy", return_value=True
        ), patch.object(catalog_module.ZCatalog, "catalog_object") as zcatalog:
            ReportekCatalog.catalog_object(cat, obj, "uid", ["a"], 0, "pg")
        zcatalog.assert_called_once_with(cat, obj, "uid", ["a"], 0, "pg")

    def test_an_object_is_wrapped_by_its_adapter(self):
        cat = self.catalog()
        obj = object()
        with patch.object(
            catalog_module, "queryMultiAdapter", return_value="adapted"
        ) as adapter, patch.object(
            catalog_module.ZCatalog, "catalog_object"
        ) as zcatalog:
            ReportekCatalog.catalog_object(cat, obj, "uid")
        adapter.assert_called_once_with((obj, cat), catalog_module.IIndexableObject)
        self.assertEqual(zcatalog.call_args[0][1], "adapted")

    def test_without_an_adapter_the_default_wrapper_is_used(self):
        cat = self.catalog()
        obj = object()
        with patch.object(
            catalog_module, "queryMultiAdapter", return_value=None
        ), patch.object(
            catalog_module, "IndexableObjectWrapper", return_value="wrapped"
        ) as wrapper, patch.object(
            catalog_module.ZCatalog, "catalog_object"
        ) as zcatalog:
            ReportekCatalog.catalog_object(cat, obj, "uid")
        wrapper.assert_called_once_with(obj, cat)
        self.assertEqual(zcatalog.call_args[0][1], "wrapped")

    def failing(self, error, idxs=None):
        cat = self.catalog()
        wrapped = Mock(spec=["a", "b"])
        wrapped.a = Mock(return_value=1)
        wrapped.b = "text"
        with patch.object(
            catalog_module.IIndexableObject, "providedBy", return_value=True
        ), patch.object(
            catalog_module.ZCatalog, "catalog_object", side_effect=error
        ), patch.object(catalog_module, "log") as log, self.assertRaises(
            type(error)
        ) as raised:
            ReportekCatalog.catalog_object(cat, wrapped, "uid", idxs)
        self.assertIs(raised.exception, error)
        return log

    def test_an_unorderable_value_is_logged_index_by_index(self):
        log = self.failing(TypeError("'<' not supported between str and int"))
        log.exception.assert_called_once_with(
            "catalog_object TypeError for uid=%s", "uid"
        )
        self.assertEqual(
            log.error.call_args_list,
            [
                call("  %s: %r (%s)", "a", 1, "int"),
                call("  %s: %r (%s)", "b", "text", "str"),
            ],
        )

    def test_only_the_indexes_asked_for_are_logged(self):
        log = self.failing(TypeError("'<' not supported between"), idxs=["b", "c"])
        self.assertEqual(
            log.error.call_args_list,
            [
                call("  %s: %r (%s)", "b", "text", "str"),
                call("  %s: %r (%s)", "c", None, "NoneType"),
            ],
        )

    def test_an_index_whose_value_fails_is_logged_as_an_error(self):
        cat = self.catalog(("a",))
        wrapped = Mock(spec=["a"])
        wrapped.a = Mock(side_effect=RuntimeError("no value"))
        with patch.object(
            catalog_module.IIndexableObject, "providedBy", return_value=True
        ), patch.object(
            catalog_module.ZCatalog,
            "catalog_object",
            side_effect=TypeError("not supported between"),
        ), patch.object(catalog_module, "log") as log, self.assertRaises(TypeError):
            ReportekCatalog.catalog_object(cat, wrapped, "uid")
        self.assertEqual(log.exception.call_args_list[1], call("  %s: ERROR", "a"))

    def test_other_type_errors_are_not_logged(self):
        log = self.failing(TypeError("something else"))
        log.exception.assert_not_called()
        log.error.assert_not_called()

    def test_other_errors_pass_through(self):
        log = self.failing(ValueError("not supported between"))
        log.exception.assert_not_called()


class SubscribeAllActorsUnitTest(unittest.TestCase):
    def envelope(self, uns_server="http://uns"):
        env = Mock()
        env.REQUEST = None
        engine = Mock(UNS_server=uns_server)
        engine.localities_dict.return_value = {"ro": {"name": "Romania"}}
        engine.getDataflowTitle.side_effect = lambda df: "Title of " + df
        setattr(env, constants.ENGINE_ID, engine)
        env.getListOfWorkitems.return_value = [
            Mock(actor="ana"),
            Mock(actor="openflow_engine"),
            Mock(actor="bob"),
            Mock(actor="ana"),
        ]
        env.country = "ro"
        env.dataflow_uris = ["df1", "df2"]
        return env, engine

    def test_without_an_uns_server_nothing_is_sent(self):
        env, engine = self.envelope(uns_server="")
        EnvelopeCustomDataflows.subscribe_all_actors(env)
        engine.uns_subscribe_actors.assert_not_called()

    def test_the_actors_are_subscribed_to_each_obligation(self):
        env, engine = self.envelope()
        EnvelopeCustomDataflows.subscribe_all_actors(env)
        engine.uns_subscribe_actors.assert_called_once_with(
            ["ana", "bob"],
            [
                {LOCALITY: "Romania", OBLIGATION: "Title of df1"},
                {LOCALITY: "Romania", OBLIGATION: "Title of df2"},
            ],
        )

    def test_an_event_type_is_in_each_filter(self):
        env, engine = self.envelope()
        EnvelopeCustomDataflows.subscribe_all_actors(env, "Envelope release")
        _actors, filters = engine.uns_subscribe_actors.call_args[0]
        self.assertEqual(
            filters,
            [
                {
                    LOCALITY: "Romania",
                    OBLIGATION: "Title of " + df,
                    EVENT_TYPE: "Envelope release",
                }
                for df in ("df1", "df2")
            ],
        )

    def test_an_unknown_country_is_named_so(self):
        env, engine = self.envelope()
        env.country = "xx"
        EnvelopeCustomDataflows.subscribe_all_actors(env)
        _actors, filters = engine.uns_subscribe_actors.call_args[0]
        self.assertEqual(filters[0][LOCALITY], "Unknown")


class AddZipFeedbackTest(unittest.TestCase):
    def setUp(self):
        self.app = Mock(app_name="QA")
        self.app._html_feedback_text = MethodType(
            BaseRemoteApplication._html_feedback_text, self.app
        )
        self.envelope = MagicMock()
        self.app.aq_parent = self.envelope
        self.feedback = Mock()
        self.envelope.__getitem__.return_value = self.feedback
        # the files of the archive whose name is not a valid id are skipped
        self.envelope.cook_file_id.side_effect = lambda f: "" if f == "bad" else f
        self.app.store_feedback_content.return_value = "preview"
        self.app.extract_metadata.return_value = ("OK", "All fine")
        self.archive = Mock()
        self.archive.read.return_value = b"<html/>"
        self.wk = Mock(activity_id="AutomaticQA", blocker=False, failure=False)

    def add(self, files, file_id="data.xml", restricted=False):
        BaseRemoteApplication.add_zip_feedback(
            self.app,
            self.archive,
            "fb",
            files,
            self.wk,
            file_id,
            {"SCRIPT_TITLE": "Script"},
            "job1",
            restricted=restricted,
        )

    def test_the_feedback_is_added_for_the_file(self):
        self.add([], restricted=True)
        self.envelope.manage_addFeedback.assert_called_once_with(
            id="QA_fb_job1",
            title="QA result for file data.xml: Script",
            activity_id="AutomaticQA",
            automatic=1,
            document_id="data.xml",
            restricted=True,
        )
        self.envelope.__getitem__.assert_called_once_with("QA_fb_job1")

    def test_the_feedback_for_the_envelope_is_titled_so(self):
        self.add([], file_id="xml")
        self.assertEqual(
            self.envelope.manage_addFeedback.call_args[1]["title"],
            "QA result for: Script",
        )

    def test_the_html_file_is_the_feedback_text(self):
        self.add(["result.html"])
        self.archive.setcurrentfile.assert_called_once_with("result.html")
        self.app.store_feedback_content.assert_called_once_with(
            self.feedback,
            b"<html/>",
            constants.CONTENT_TYPE_HTML,
            limit=FEEDBACKTEXT_LIMIT,
        )
        self.app.extract_metadata.assert_called_once_with(string_content="preview")
        self.assertEqual(self.feedback.feedback_status, "OK")
        self.assertEqual(self.feedback.message, "All fine")
        self.assertFalse(self.wk.blocker)
        self.assertFalse(self.wk.failure)
        self.feedback.manage_uploadFeedback.assert_not_called()

    def test_a_blocker_or_a_failure_marks_the_workitem(self):
        self.app.extract_metadata.return_value = ("BLOCKER", "Stop")
        self.add(["result.html"])
        self.assertTrue(self.wk.blocker)
        self.assertFalse(self.wk.failure)
        self.app.extract_metadata.return_value = ("FAILED", "Broken")
        self.add(["result.html"])
        self.assertTrue(self.wk.failure)

    def test_other_files_are_attached_and_bad_names_skipped(self):
        self.add(["bad", "chart.png", "data.csv"])
        self.assertEqual(
            self.archive.setcurrentfile.call_args_list,
            [call("bad"), call("chart.png"), call("data.csv")],
        )
        self.assertEqual(
            self.feedback.manage_uploadFeedback.call_args_list,
            [
                call(self.archive, filename="chart.png"),
                call(self.archive, filename="data.csv"),
            ],
        )
        self.app.store_feedback_content.assert_not_called()


class OnRealObjectsTest(BaseTest):
    """The same functions on a real collection and envelope."""

    def afterSetUp(self):
        super().afterSetUp()
        self.createStandardDependencies()
        self.createStandardCollection()
        self._cleanup_temp_reposit = create_temp_reposit()
        self.envelope = self.createStandardEnvelope()
        self.engine = self.app[constants.ENGINE_ID]
        self.engine._AVService = Mock()
        # feedback text goes through the converters' safe_html: as it is
        root = self.envelope.getPhysicalRoot()
        setattr(root, constants.CONVERTERS_ID, Converters())
        safe_html = Mock(id="safe_html")
        safe_html.convert.side_effect = lambda f, _id: Mock(text=f.getvalue())
        getattr(root, constants.CONVERTERS_ID).__getitem__ = Mock(
            return_value=safe_html
        )

    def beforeTearDown(self):
        self._cleanup_temp_reposit()

    def test_the_query_string_of_a_collection_is_changed(self):
        collection = self.app.collection
        self.assertEqual(collection.changeQueryString2("a=1&b=2", "a", "3"), "a=3&b=2")
        self.assertEqual(collection.changeQueryString2("a=1&b=2", "a"), "b=2")

    def test_the_export_data_of_an_envelope(self):
        for deployment in ("CDR", "BDR"):
            with patch.object(delivery_module, "REPORTEK_DEPLOYMENT", deployment):
                data = self.envelope.get_export_data()
            self.assertEqual(data["id"], self.envelope.getId())
            self.assertEqual(data["path"], self.envelope.absolute_url_path())
            self.assertIs(data["accepted"], True)
            self.assertEqual(data["years"], "2003-2004")
            self.assertIn("released", data)
        # BDR: the collection stands for the company it has no data of
        self.assertEqual(data["company"], self.app.collection.title)
        self.assertEqual(data["userid"], self.app.collection.getId())

    def test_a_refusal_makes_the_export_not_accepted(self):
        self.envelope.manage_addFeedback(
            id="refusal", title="Data delivery was not acceptable"
        )
        self.assertIs(self.envelope.get_export_data()["accepted"], False)

    def test_the_actors_of_an_envelope_are_subscribed(self):
        self.engine.UNS_server = "http://uns"
        with patch.object(ReportekEngine, "uns_subscribe_actors") as subscribe:
            self.envelope.subscribe_all_actors("Envelope release")
        actors, filters = subscribe.call_args[0]
        self.assertNotIn("openflow_engine", actors)
        self.assertEqual(len(filters), len(self.envelope.dataflow_uris))
        self.assertEqual(filters[0][EVENT_TYPE], "Envelope release")

    def test_a_zipped_result_becomes_a_feedback(self):
        payload = BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("result.html", "<div class='feedbacktext'>Fine</div>")
            archive.writestr("chart.png", b"png")
        app = BaseRemoteApplication()
        app.id = "qa_app"
        app.app_name = "QA"
        app = app.__of__(self.envelope)
        [wk] = self.envelope.objectValues("Workitem")[:1]
        with ZZipFile(BytesIO(payload.getvalue())) as archive:
            app.add_zip_feedback(
                archive,
                "fb",
                archive.namelist(),
                wk,
                "xml",
                {"SCRIPT_TITLE": "Script"},
                "job1",
            )
        feedback = self.envelope["QA_fb_job1"]
        self.assertEqual(feedback.title, "QA result for: Script")
        self.assertIn("Fine", feedback.feedbacktext)
        self.assertEqual(feedback.objectIds(), ["chart.png"])
