# -*- coding: utf-8 -*-
import hashlib
import json
import os.path
from functools import partial
from io import BytesIO, StringIO
from unittest.mock import Mock, patch

import lxml.etree
from AccessControl import getSecurityManager
from DateTime import DateTime
from OFS.Folder import Folder
from OFS.SimpleItem import SimpleItem
from Testing import ZopeTestCase
from zope.lifecycleevent import ObjectMovedEvent

from Products.Reportek import (
    ContentRegistryPingger,
    Converters,
    OpenFlowEngine,
    constants,
)
from Products.Reportek.OpenFlowEngine import OpenFlowEngineImportError

from .common import BaseTest, BaseUnitTest, ConfigureReportek, WorkflowTestCase
from .utils import (
    add_document,
    add_feedback,
    add_hyperlink,
    create_envelope,
    create_fake_root,
    create_upload_file,
    simple_addEnvelope,
)

ZopeTestCase.installProduct("Reportek")
ZopeTestCase.installProduct("PythonScripts")


TESTDIR = os.path.abspath(os.path.dirname(__file__))


class EnvelopeTestCase(BaseTest):
    def afterSetUp(self):
        super(EnvelopeTestCase, self).afterSetUp()
        self.createStandardDependencies()
        self.createStandardCollection()
        self.assertTrue(
            hasattr(self.app, "collection"), "Collection did not get created"
        )
        self.assertNotEqual(self.app.collection, None)

    def test_addEnvelope(self):
        """To create an envelope the following is needed:
        1) self.REQUEST.AUTHENTICATED_USER.getUserName() must return
           something
        2) There must exist a default workflow
        """
        col = self.app.collection
        self.login()  # Login as test_user_1_
        user = getSecurityManager().getUser()
        self.app.REQUEST.AUTHENTICATED_USER = user
        simple_addEnvelope(
            col.manage_addProduct["Reportek"],
            "",
            "",
            "2003",
            "2004",
            "",
            "http://rod.eionet.eu.int/localities/1",
            REQUEST=None,
            previous_delivery="",
        )
        self.envelope = None
        for env in col.objectValues("Report Envelope"):
            self.envelope = env
            break
        self.assertNotEqual(self.envelope, None)

    def helpCreateEnvelope(self, startYear, endYear, duration):
        """To create an envelope the following is needed:
        1) self.REQUEST.AUTHENTICATED_USER.getUserName() must return
           something
        2) There must exist a default workflow
        """
        col = self.app.collection
        self.login()  # Login as test_user_1_
        user = getSecurityManager().getUser()
        self.app.REQUEST.AUTHENTICATED_USER = user
        col.manage_addProduct["Reportek"].manage_addEnvelope(
            "",
            "",
            startYear,
            endYear,
            duration,
            "http://rod.eionet.eu.int/localities/1",
            REQUEST=None,
            previous_delivery="",
        )
        self.envelope = None
        for env in col.objectValues("Report Envelope"):
            self.envelope = env
            self.envelope.messageDialog = Mock()
            break
        self.assertNotEqual(self.envelope, None)

    def test_endDateMultipleYears(self):
        self.helpCreateEnvelope("2003", "2004", "WHOLE_YEAR")
        s = self.envelope.getStartDate()
        self.assertEqual(s.strftime("%Y-%m-%d"), "2003-01-01")
        r = self.envelope.getEndDate()
        self.assertEqual(r.strftime("%Y-%m-%d"), "2004-12-31")

    def test_endDateFirstHalf(self):
        self.helpCreateEnvelope("2003", "", "FIRST_HALF")
        s = self.envelope.getStartDate()
        self.assertEqual(s.strftime("%Y-%m-%d"), "2003-01-01")
        r = self.envelope.getEndDate()
        self.assertEqual(r.strftime("%Y-%m-%d"), "2003-06-30")

    def test_endDateFirstQuarter(self):
        self.helpCreateEnvelope("2009", "", "FIRST_QUARTER")
        s = self.envelope.getStartDate()
        self.assertEqual(s.strftime("%Y-%m-%d"), "2009-01-01")
        r = self.envelope.getEndDate()
        self.assertEqual(r.strftime("%Y-%m-%d"), "2009-03-31")

    def test_endDateThirdQuarter(self):
        self.helpCreateEnvelope("2009", "", "THIRD_QUARTER")
        s = self.envelope.getStartDate()
        self.assertEqual(s.strftime("%Y-%m-%d"), "2009-07-01")
        r = self.envelope.getEndDate()
        self.assertEqual(r.strftime("%Y-%m-%d"), "2009-09-30")

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_endDateMultipleYearsQuarter(self, mock_commit):
        self.helpCreateEnvelope("2004", "2009", "FIRST_QUARTER")
        s = self.envelope.getStartDate()
        self.assertEqual(s.strftime("%Y-%m-%d"), "2004-01-01")
        r = self.envelope.getEndDate()
        self.assertEqual(r.strftime("%Y-%m-%d"), "2009-12-31")
        self.envelope.release_envelope()
        rdf = self.envelope.rdf(self.app.REQUEST)
        assert rdf.find("startOfPeriod") > -1
        assert rdf.find("endOfPeriod") > -1

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_DateNoDates(self, mock_commit):
        self.helpCreateEnvelope("", "", "FIRST_QUARTER")
        s = self.envelope.getStartDate()
        self.assertEqual(s, None)
        r = self.envelope.getEndDate()
        self.assertEqual(r, None)
        self.envelope.release_envelope()
        rdf = self.envelope.rdf(self.app.REQUEST)
        self.assertEqual(-1, rdf.find("startOfPeriod"))

    def test_workitem(self):
        """Test the first workitem"""
        self.test_addEnvelope()
        # Check that exactly on workitem was created
        assert len(self.envelope.objectIds("Workitem")) == 1
        wi = self.envelope.objectValues("Workitem")[0]
        user = getSecurityManager().getUser().getUserName()
        # Activate envelope's workitem
        self.envelope.activateWorkitem(wi.id, actor=user)
        # Check that it did it correctly
        self.assertEqual(wi.actor, "test_user_1_")
        self.assertEqual(self.envelope.id, wi.instance_id)
        self.assertEqual("Begin", wi.activity_id)
        self.envelope.completeWorkitem(wi.id, actor=user)
        self.assertEqual("complete", wi.status)

    def test_invalid_period(self):
        col = self.app.collection
        self.login()  # Login as test_user_1_
        user = getSecurityManager().getUser()
        self.app.REQUEST.AUTHENTICATED_USER = user
        from Products.Reportek import exceptions

        with self.assertRaises(exceptions.InvalidPartOfYear):
            col.manage_addProduct["Reportek"].manage_addEnvelope(
                "",
                "",
                "2003",
                "2004",
                "invalid",
                "http://rod.eionet.eu.int/localities/1",
                REQUEST=None,
                previous_delivery="",
            )

    def add(self, year="2003", endyear="2004", REQUEST=None, **kwargs):
        col = self.app.collection
        self.login()
        self.app.REQUEST.AUTHENTICATED_USER = getSecurityManager().getUser()
        return col.manage_addProduct["Reportek"].manage_addEnvelope(
            "Title",
            "Description",
            year,
            endyear,
            "",
            "http://rod.eionet.eu.int/localities/1",
            REQUEST=REQUEST,
            **kwargs,
        )

    def envelopes(self):
        return self.app.collection.objectValues("Report Envelope")

    def test_without_a_workflow_process_no_envelope_is_added(self):
        from Products.Reportek.OpenFlowEngine import OpenFlowEngine

        no_process = Mock(
            return_value=(1, (LookupError, "No process for the obligation"))
        )
        with patch.object(OpenFlowEngine, "findProcess", no_process), self.assertRaises(
            LookupError
        ) as raised:
            self.add()
        self.assertEqual(str(raised.exception), "No process for the obligation")
        self.assertEqual(self.envelopes(), [])

    def test_an_envelope_for_a_future_year_is_refused(self):
        next_year = str(DateTime().year() + 1)
        with self.assertRaises(ValueError) as raised:
            self.add(next_year, "")
        self.assertIn("future year", str(raised.exception))
        # the end year alone counts too
        with self.assertRaises(ValueError):
            self.add("", next_year)
        self.assertEqual(self.envelopes(), [])

    def test_the_add_form_says_why_a_future_year_is_refused(self):
        request = self.app.REQUEST
        request.environ["HTTP_REFERER"] = "http://x/collection/manage_addEnvelopeForm"
        self.app.collection.manage_addEnvelopeForm = Mock(return_value="the form")
        body = self.add(str(DateTime().year() + 1), "", REQUEST=request)
        self.assertEqual(body, "the form")
        error = self.app.collection.manage_addEnvelopeForm.call_args[1]["error"]
        self.assertEqual(
            error,
            "You cannot submit a report which relates to a future"
            + " " * 25
            + "year. Please fill in the correct year!",
        )
        self.assertEqual(self.envelopes(), [])

    def test_a_preliminary_obligation_may_be_for_a_future_year(self):
        engine = self.app[constants.ENGINE_ID]
        engine.preliminary_obligations = list(self.app.collection.get_dataflow_uris())
        self.add(str(DateTime().year() + 1), "")
        [envelope] = self.envelopes()
        self.assertEqual(envelope.year, DateTime().year() + 1)

    def test_the_documents_of_a_previous_delivery_are_copied(self):
        from Products.Reportek import RepUtils
        from Products.Reportek.Envelope import Envelope

        ids = patch.object(RepUtils, "generate_id", side_effect=["env1", "env2"])
        ids.start()
        self.addCleanup(ids.stop)
        self.add()
        [previous] = self.envelopes()
        previous.objectIds = Mock(return_value=["data.txt"])
        previous.manage_copyObjects = Mock(return_value="clipboard")
        with patch.object(Envelope, "manage_pasteObjects") as paste:
            self.add(previous_delivery=previous.absolute_url(1))
        previous.objectIds.assert_called_with("Report Document")
        previous.manage_copyObjects.assert_called_once_with(["data.txt"])
        paste.assert_called_once_with("clipboard")
        self.assertEqual(len(self.envelopes()), 2)

    def test_a_request_is_sent_back_to_the_collection(self):
        request = self.app.REQUEST
        request.RESPONSE.redirect = Mock(return_value="redirected")
        self.assertEqual(self.add(REQUEST=request), "redirected")
        request.RESPONSE.redirect.assert_called_once_with(
            self.app.collection.absolute_url()
        )
        self.assertEqual(len(self.envelopes()), 1)

    def test_a_json_request_gets_the_envelope(self):
        request = self.app.REQUEST
        request.environ["HTTP_ACCEPT"] = constants.CONTENT_TYPE_JSON
        body = json.loads(self.add(REQUEST=request))
        [envelope] = self.envelopes()
        self.assertEqual(body["errors"], [])
        [data] = body["envelopes"]
        self.assertEqual(data["url"], envelope.absolute_url())
        self.assertEqual(data["title"], "Title")
        self.assertEqual(data["description"], "Description")
        self.assertEqual(data["periodStartYear"], 2003)
        self.assertEqual(data["periodEndYear"], 2004)
        self.assertNotIn("companyId", data)
        self.assertEqual(request.RESPONSE.getStatus(), 201)
        self.assertEqual(
            request.RESPONSE.getHeader("Content-Type"), constants.CONTENT_TYPE_JSON
        )

    def test_a_json_request_on_bdr_gets_the_company(self):
        from Products.Reportek import Envelope as module

        request = self.app.REQUEST
        request.environ["HTTP_ACCEPT"] = constants.CONTENT_TYPE_JSON
        export = {"company_id": "42", "company": "ACME"}
        with patch.object(
            module, "REPORTEK_DEPLOYMENT", module.DEPLOYMENT_BDR
        ), patch.object(module.Envelope, "get_export_data", Mock(return_value=export)):
            [data] = json.loads(self.add(REQUEST=request))["envelopes"]
        self.assertEqual((data["companyId"], data["companyName"]), ("42", "ACME"))

    def test_saveXML_on_released_envelope(self):
        from Products.Reportek import exceptions

        self.test_addEnvelope()
        self.envelope.released = True
        with self.assertRaises(exceptions.EnvelopeReleasedException):
            self.envelope.saveXML("file_id", Mock(), "")

    def test_openflow_exportToJson(self):
        self.createStandardCatalog()
        wfe = getattr(self.app, "WorkflowEngine")
        pr = getattr(wfe, "begin_end")
        tr = getattr(pr, "begin_end")
        tr.condition = "python: len([ i for i in range(1, 11)])"
        pr.addActivity("activity1", application="script1")
        pr.addActivity("activity2", application="script2")
        self.app.manage_addFolder("Applications")
        folder = getattr(self.app, "Applications")

        folder.manage_addProduct["PythonScripts"].manage_addPythonScript(
            id="an_application"
        )
        script1 = getattr(folder, "an_application")
        # test unicode
        script1.write("return 'blâ'")
        expected_type1 = script1.meta_type
        expected_checksum1 = hashlib.md5(script1.read().encode("utf-8")).hexdigest()

        folder.manage_addProduct["PythonScripts"].manage_addPythonScript(
            id="another_application"
        )
        script2 = getattr(folder, "another_application")
        # test string with non ascii chars
        script2.ZPythonScript_edit(params="", body="return 'blâ'")
        expected_type2 = script2.meta_type
        expected_checksum2 = hashlib.md5(script2.read().encode("utf-8")).hexdigest()

        wfe.addApplication("script1", script1.absolute_url(1))
        wfe.addApplication("script2", script2.absolute_url(1))
        # this application will not be exported as it is not referenced by any
        # process activity
        wfe.addApplication("script3", "/this/is/not/referenced/by/any/activity")

        expected_role = "Manager"
        wfe.editActivitiesPullableOnRole(
            expected_role, "begin_end", ["Begin", "Draft", "Release"]
        )

        r = wfe.exportToJson(proc="begin_end")
        o = json.loads(r)
        self.assertIn("applications", o)
        self.assertEqual(len(o["applications"]), 2)
        self.assertIn(
            {
                "checksum": expected_checksum1,
                "rid": "script1",
                "type": expected_type1,
                "url": script1.absolute_url(1),
            },
            o["applications"],
        )
        self.assertIn(
            {
                "checksum": expected_checksum2,
                "rid": "script2",
                "type": expected_type2,
                "url": script2.absolute_url(1),
            },
            o["applications"],
        )

        self.assertIn("processes", o)
        proc = o["processes"][0]
        expected_proc = {
            "activities": [
                {
                    "application": "",
                    "complete_automatically": 1,
                    "description": "",
                    "finish_mode": 0,
                    "join_mode": "and",
                    "kind": "standard",
                    "parameters": "",
                    "pullable_roles": [expected_role],
                    "push_application": "",
                    "pushable_roles": [],
                    "rid": "Begin",
                    "self_assignable": 1,
                    "split_mode": "and",
                    "start_mode": 0,
                    "subflow": "",
                    "title": "",
                },
                {
                    "application": "",
                    "complete_automatically": 1,
                    "description": "",
                    "finish_mode": 0,
                    "join_mode": "and",
                    "kind": "standard",
                    "parameters": "",
                    "pullable_roles": [],
                    "push_application": "",
                    "pushable_roles": [],
                    "rid": "End",
                    "self_assignable": 1,
                    "split_mode": "and",
                    "start_mode": 0,
                    "subflow": "",
                    "title": "",
                },
                {
                    "application": "script1",
                    "complete_automatically": 1,
                    "description": "",
                    "finish_mode": 0,
                    "join_mode": "and",
                    "kind": "standard",
                    "parameters": "",
                    "pullable_roles": [],
                    "push_application": "",
                    "pushable_roles": [],
                    "rid": "activity1",
                    "self_assignable": 1,
                    "split_mode": "and",
                    "start_mode": 0,
                    "subflow": "",
                    "title": "",
                },
                {
                    "application": "script2",
                    "complete_automatically": 1,
                    "description": "",
                    "finish_mode": 0,
                    "join_mode": "and",
                    "kind": "standard",
                    "parameters": "",
                    "pullable_roles": [],
                    "push_application": "",
                    "pushable_roles": [],
                    "rid": "activity2",
                    "self_assignable": 1,
                    "split_mode": "and",
                    "start_mode": 0,
                    "subflow": "",
                    "title": "",
                },
            ],
            "begin": "Begin",
            "description": "",
            "end": "End",
            "priority": 0,
            "rid": "begin_end",
            "title": "",
            "transitions": [
                {
                    "condition": tr.condition,
                    "description": "",
                    "from": "Begin",
                    "rid": "begin_end",
                    "to": "End",
                }
            ],
        }
        self.assertEqual(proc, expected_proc)

    def _make_openflow_json(
        self,
        pr_id="begin_end_new",
        act_id="Begin",
        transition_id="begin_end",
        app_name_url=("script1", "Applications/an_application"),
        roles=["Manager"],
    ):
        obj = {
            "applications": [
                {
                    "checksum": "48aaf9f159480ee25a3b56edab1c7f47",
                    "rid": app_name_url[0],
                    "type": "Script (Python)",
                    "url": app_name_url[1],
                },
                {
                    "checksum": "6d440bda5b6bc8f337e611ce7b6a172e",
                    "rid": "script2",
                    "type": "Script (Python)",
                    "url": "Applications/another_application",
                },
            ],
            "processes": [
                {
                    "activities": [
                        {
                            "application": app_name_url[0],
                            "complete_automatically": 1,
                            "description": "",
                            "finish_mode": 0,
                            "join_mode": "and",
                            "kind": "standard",
                            "parameters": "",
                            "pullable_roles": roles,
                            "push_application": "",
                            "pushable_roles": [],
                            "rid": act_id,
                            "self_assignable": 1,
                            "split_mode": "and",
                            "start_mode": 0,
                            "subflow": "",
                            "title": "",
                        },
                        {
                            "application": "script2",
                            "complete_automatically": 1,
                            "description": "",
                            "finish_mode": 0,
                            "join_mode": "and",
                            "kind": "standard",
                            "parameters": "",
                            "pullable_roles": [],
                            "push_application": "",
                            "pushable_roles": [],
                            "rid": "End",
                            "self_assignable": 1,
                            "split_mode": "and",
                            "start_mode": 0,
                            "subflow": "",
                            "title": "",
                        },
                    ],
                    "begin": "Begin",
                    "description": "Șșș",
                    "end": "End",
                    "priority": 0,
                    "rid": pr_id,
                    "title": "Ă title",
                    "transitions": [
                        {
                            "condition": "python: len([ i for i in range(1, 11)])",  # noqa
                            "description": "",
                            "from": "Begin",
                            "rid": transition_id,
                            "to": "End",
                        }
                    ],
                }
            ],
        }
        return StringIO(json.dumps(obj))

    def test_openflow_importFromJson(self):
        pr_id = "begin_end_new"
        make_json = partial(self._make_openflow_json, pr_id=pr_id)
        jsonControlObj = json.load(make_json())
        jsonStream = make_json()

        wfe = getattr(self.app, "WorkflowEngine")
        applications = wfe._importFromJson(jsonStream)
        proc = jsonControlObj["processes"][0]
        pr = getattr(wfe, pr_id)
        self.assertEqual(pr.title, proc["title"])
        self.assertEqual(pr.description, proc["description"])
        self.assertEqual(pr.priority, int(proc["priority"]))
        self.assertEqual(pr.begin, proc["begin"])
        self.assertEqual(pr.end, proc["end"])

        act1 = proc["activities"][0]
        self.assertTrue(hasattr(pr, act1["rid"]))
        a1 = getattr(pr, act1["rid"])
        act2 = proc["activities"][1]
        self.assertTrue(hasattr(pr, act2["rid"]))
        a2 = getattr(pr, act2["rid"])

        self.assertEqual(a1.title, act1["title"])
        self.assertEqual(a2.title, act2["title"])
        self.assertEqual(a1.description, act1["description"])
        self.assertEqual(a2.description, act2["description"])
        self.assertEqual(a1.split_mode, act1["split_mode"])
        self.assertEqual(a2.split_mode, act2["split_mode"])
        self.assertEqual(a1.join_mode, act1["join_mode"])
        self.assertEqual(a2.join_mode, act2["join_mode"])
        self.assertEqual(a1.self_assignable, int(act1["self_assignable"]))
        self.assertEqual(a2.self_assignable, int(act2["self_assignable"]))
        self.assertEqual(a1.start_mode, int(act1["start_mode"]))
        self.assertEqual(a2.start_mode, int(act2["start_mode"]))
        self.assertEqual(a1.finish_mode, int(act1["finish_mode"]))
        self.assertEqual(a2.finish_mode, int(act2["finish_mode"]))
        self.assertEqual(a1.complete_automatically, int(act1["complete_automatically"]))
        self.assertEqual(a2.complete_automatically, int(act2["complete_automatically"]))
        self.assertEqual(a1.subflow, str(act1["subflow"]))
        self.assertEqual(a2.subflow, str(act2["subflow"]))
        self.assertEqual(a1.push_application, str(act1["push_application"]))
        self.assertEqual(a2.push_application, str(act2["push_application"]))
        self.assertEqual(a1.application, str(act1["application"]))
        self.assertEqual(a2.application, str(act2["application"]))
        self.assertEqual(a1.parameters, str(act1["parameters"]))
        self.assertEqual(a2.parameters, str(act2["parameters"]))
        self.assertEqual(a1.kind, str(act1["kind"]))
        self.assertEqual(a2.kind, str(act2["kind"]))

        pushRoles = wfe.getActivitiesPushableOnRole()
        self.assertEqual(pushRoles, {})
        pullRoles = wfe.getActivitiesPullableOnRole()
        self.assertEqual(pullRoles, {"Manager": {"begin_end_new": ["Begin"]}})

        trans = proc["transitions"][0]
        tr = getattr(pr, trans["rid"])
        self.assertEqual(tr.description, trans["description"])
        self.assertEqual(tr.From, trans["from"])
        self.assertEqual(tr.To, trans["to"])
        self.assertEqual(tr.condition, trans["condition"])
        app1 = {
            "checksum": "48aaf9f159480ee25a3b56edab1c7f47",
            "rid": "script1",
            "type": "Script (Python)",
            "url": "Applications/an_application",
        }
        app2 = {
            "checksum": "6d440bda5b6bc8f337e611ce7b6a172e",
            "rid": "script2",
            "type": "Script (Python)",
            "url": "Applications/another_application",
        }
        self.assertIn(app1, applications)
        self.assertIn(app2, applications)

    def test_openflow_importFromJson_appWithDiffPaths(self):
        self.createStandardCatalog()

        wfe = getattr(self.app, "WorkflowEngine")
        self.app.manage_addFolder("NewApplications")
        folder = getattr(self.app, "NewApplications")
        folder.manage_addProduct["PythonScripts"].manage_addPythonScript(
            id="an_application"
        )
        script1 = getattr(folder, "an_application")
        script1.write("return 'blâ'")
        wfe.addApplication("script1", script1.absolute_url(1))
        folder.manage_addProduct["PythonScripts"].manage_addPythonScript(
            id="another_application"
        )
        script1 = getattr(folder, "another_application")
        script1.write("return 'something else'")
        wfe.addApplication("script2", script1.absolute_url(1))

        pr_id = "begin_end_new"
        make_json = partial(self._make_openflow_json, pr_id=pr_id)
        jsonControlObj = json.load(make_json())
        jsonStream = make_json()

        applications = wfe._importFromJson(jsonStream)
        proc = jsonControlObj["processes"][0]
        pr = getattr(wfe, pr_id)

        act1 = proc["activities"][0]
        self.assertTrue(hasattr(pr, act1["rid"]))

        self.assertEqual(act1["application"], "script1")
        app1 = applications[0]
        self.assertIn("targetPath", app1)
        self.assertEqual(app1["rid"], act1["application"])
        self.assertNotEqual(app1["targetPath"], app1["url"])
        existing_type, existing_checksum = wfe._applicationDetails(app1["targetPath"])
        # the content checking is still performed though
        self.assertEqual(app1["checksum"], existing_checksum)

        act2 = proc["activities"][1]
        self.assertTrue(hasattr(pr, act2["rid"]))

        self.assertEqual(act2["application"], "script2")
        app2 = applications[1]
        self.assertIn("targetPath", app2)
        self.assertEqual(app2["rid"], act2["application"])
        self.assertNotEqual(app2["targetPath"], app2["url"])
        existing_type, existing_checksum = wfe._applicationDetails(app2["targetPath"])
        # the content checking is still performed though
        self.assertNotEqual(app2["checksum"], existing_checksum)

    def test_openflow_importFromJson_wrongId(self):
        self.createStandardCatalog()
        wfe = getattr(self.app, "WorkflowEngine")

        pr_id = "begin_end_new_ă"
        make_json = partial(self._make_openflow_json, pr_id)
        jsonStream = make_json()
        expected_exception_args = ("Invalid rid", pr_id)
        exception_args = None
        try:
            wfe._importFromJson(jsonStream)
        except OpenFlowEngineImportError as e:
            exception_args = e.args
            self.assertEqual(exception_args[:2], expected_exception_args)

        pr_id = "begin_end_new"
        act_id = "B€gin"
        make_json = partial(self._make_openflow_json, pr_id, act_id)
        jsonStream = make_json()
        expected_exception_args = ("Invalid rid", act_id)
        exception_args = None
        try:
            wfe._importFromJson(jsonStream)
        except OpenFlowEngineImportError as e:
            exception_args = e.args
        self.assertEqual(exception_args, expected_exception_args)

        pr_id = "begin_end_new2"
        trans_id = "b€gin_end"
        make_json = partial(self._make_openflow_json, pr_id, transition_id=trans_id)
        jsonStream = make_json()
        expected_exception_args = ("Invalid rid", trans_id)
        exception_args = None
        try:
            wfe._importFromJson(jsonStream)
        except OpenFlowEngineImportError as e:
            exception_args = e.args
        self.assertEqual(exception_args, expected_exception_args)

        pr_id = "begin_end_new3"
        app_name = "Draft"
        app_url = "/Applications/Drâft"
        make_json = partial(
            self._make_openflow_json, pr_id, app_name_url=(app_name, app_url)
        )
        jsonStream = make_json()
        expected_exception_args = (
            "Error adding application",
            app_name,
            app_url,
        )
        exception_args = None
        try:
            wfe._importFromJson(jsonStream)
        except OpenFlowEngineImportError as e:
            exception_args = e.args
        self.assertEqual(exception_args, expected_exception_args)

    def test_openflow_importFromJson_generalException(self):
        self.createStandardCatalog()
        wfe = getattr(self.app, "WorkflowEngine")

        jsonStream = StringIO(json.dumps({}))
        exception_args = None
        try:
            wfe._importFromJson(jsonStream)
        except Exception as e:
            exception_args = e.args
        self.assertIsNotNone(exception_args)

    def test_openflow_importFromJson_badRole(self):
        self.createStandardCatalog()
        wfe = getattr(self.app, "WorkflowEngine")

        weird_roles = ["Manager", "destroyer"]
        make_json = partial(self._make_openflow_json, roles=weird_roles)
        jsonStream = make_json()
        wfe._importFromJson(jsonStream)

        pullRoles = wfe.getActivitiesPullableOnRole()
        self.assertNotIn("destroyer", pullRoles)


def get_xml_metadata(envelope, inline="false"):
    from Products.Reportek.XMLMetadata import XMLMetadata

    xml_data = XMLMetadata(envelope).envelopeMetadata(inline)
    # Use BytesIO with encoded bytes because lxml doesn't support
    # Unicode strings with encoding declaration
    return lxml.etree.parse(BytesIO(xml_data.encode("utf-8"))).getroot()


class EnvelopeMetadataTest(BaseUnitTest):
    def setUp(self):
        self.root = create_fake_root()
        self.envelope = create_envelope(self.root)

    def test_metadata_of_empty_envelope(self):
        envelope_el = get_xml_metadata(self.envelope)
        self.assertEqual(envelope_el.attrib["released"], "false")
        self.assertEqual(envelope_el.xpath("//file"), [])

    def test_metadata_of_envelope_with_document(self):
        add_document(self.envelope, create_upload_file("blah", "blah.txt"))
        envelope_el = get_xml_metadata(self.envelope)
        xml_file_list = envelope_el.xpath("//file")
        self.assertEqual(len(xml_file_list), 1)
        [xml_file] = xml_file_list
        self.assertEqual(xml_file.attrib["name"], "blah.txt")
        self.assertEqual(xml_file.attrib["type"], "text/plain")

    def test_inline_xml_document(self):
        upload_file = create_upload_file('<foo title="bar"/>', "baz.xml")
        add_document(self.envelope, upload_file)
        # a user who may view the file
        security = Mock()
        security.checkPermission.return_value = True

        with patch.object(self.envelope, "canViewContent"), patch(
            "Products.Reportek.XMLMetadata.getSecurityManager", return_value=security
        ):
            envelope_el = get_xml_metadata(self.envelope, inline="true")

        xml_instance_list = envelope_el.xpath("//instance")
        self.assertEqual(len(xml_instance_list), 1)

        [xml_instance] = xml_instance_list
        self.assertEqual(xml_instance.attrib["name"], "baz.xml")
        self.assertEqual(xml_instance.attrib["type"], "text/xml")

        self.assertEqual(xml_instance[0].tag, "foo")
        self.assertEqual(xml_instance[0].attrib["title"], "bar")

    def test_a_file_the_user_may_not_view_is_not_inlined(self):
        upload_file = create_upload_file('<secret value="42"/>', "restricted.xml")
        add_document(self.envelope, upload_file)
        security = Mock()
        security.checkPermission.return_value = False

        with patch.object(self.envelope, "canViewContent"), patch(
            "Products.Reportek.XMLMetadata.getSecurityManager", return_value=security
        ):
            envelope_el = get_xml_metadata(self.envelope, inline="true")

        self.assertEqual(envelope_el.xpath("//instance"), [])
        self.assertEqual(envelope_el.xpath("//secret"), [])
        [xml_file] = envelope_el.xpath("//file")
        self.assertEqual(xml_file.attrib["name"], "restricted.xml")


class EnvelopeCustomDataflowsXmlTest(BaseUnitTest):
    def setUp(self):
        self.root = create_fake_root()
        self.envelope = create_envelope(self.root)
        # a public site: anonymous users can view the files
        self.root.manage_permission("View", ["Anonymous"], acquire=1)

    def test_custom_dataflows_xml(self):
        upload_file = create_upload_file('<foo title="bar"/>', "baz.xml")
        add_document(self.envelope, upload_file)
        dom = self.envelope.getFormContentAsXML("baz.xml")
        self.assertEqual(dom.firstChild.nodeName, "foo")
        self.assertEqual(dom.firstChild.attributes["title"].value, "bar")

    def test_a_file_the_user_may_not_view_is_not_read(self):
        upload_file = create_upload_file('<foo title="bar"/>', "baz.xml")
        add_document(self.envelope, upload_file)
        self.envelope["baz.xml"].manage_permission("View", ["Manager"], acquire=0)
        # as a file that is not there
        with self.assertRaises(TypeError):
            self.envelope.getFormContentAsXML("baz.xml")
        with self.assertRaises(TypeError):
            self.envelope.getFormContentAsXML("missing.xml")

    def test_the_zones_of_a_region_from_files_the_user_may_not_view(self):
        form2 = (
            "<form2><form2-row><region-name>R1</region-name>"
            "<full-zone-name>Secret zone</full-zone-name>"
            "<zone-code>Z1</zone-code></form2-row></form2>"
        )
        add_document(self.envelope, create_upload_file(form2, "form2.xml"))
        add_document(
            self.envelope,
            create_upload_file(
                "<f><reporting-regions><region>R1</region></reporting-regions></f>",
                "form5.xml",
            ),
        )
        self.envelope.REQUEST = Mock()
        found = self.envelope.getZonesForRegion("form5.xml")
        self.assertIn("<code>Z1</code>", found)
        self.envelope["form2.xml"].manage_permission("View", ["Manager"], acquire=0)
        self.assertNotIn("Secret zone", self.envelope.getZonesForRegion("form5.xml"))

    def test_not_for_restricted_code(self):
        from Products.Reportek.Envelope import Envelope

        self.assertEqual(Envelope.getFormContentAsXML__roles__, ())


class ActivityFindsApplicationTestCase(WorkflowTestCase):
    def setUp(self):
        super(ActivityFindsApplicationTestCase, self).setUp()
        self.app._setOb("Applications", Folder("Applications"))

    def test_getApplicationUrl(self):
        """
        Test if EnvelopeInstance.getApplicationUrl checks first
        <root>/<Applications Folder>/<process_id>/<activity_id> for an
        application
        NOTE: The id of the application should be the same as the id of the
        activity
        """
        test_set_id = 1
        self.create_cepaa_set(test_set_id)
        expected_path = "col{}/env{}".format(test_set_id, test_set_id)
        env = self.app.unrestrictedTraverse(expected_path)
        current_workitem = env.objectValues("Workitem")[-1]
        current_application = env.getApplicationUrl(current_workitem.id)
        self.assertEqual(current_application, "Applications/proc1/act1")

    def test_getApplicationUrl_finds_in_Common_folder(self):
        """
        Test if EnvelopeInstance.getApplicationUrl checks next
        in <root>/<Applications Folder>/Common/<activity_id> for an application
        NOTE: The id of the application should be the same as the id of the
        activity
        """
        test_set_id = 1
        self.create_cepaa_set(test_set_id)
        expected_path = "col{}/env{}".format(test_set_id, test_set_id)
        env = self.app.unrestrictedTraverse(expected_path)
        current_workitem = env.objectValues("Workitem")[-1]
        self.app.Applications.proc1._delOb("act1")
        app = SimpleItem("act1").__of__(self.app.Applications.proc1)
        app.id = "act1"
        self.app.Applications._setOb("Common", Folder("Common"))
        self.app.Applications.Common._setOb("act1", app)
        current_application = env.getApplicationUrl(current_workitem.id)
        self.assertEqual(current_application, "Applications/Common/act1")

    def test_getApplicationUrl_proc_folder_has_priority(self):
        """
        Test if EnvelopeInstance.getApplicationUrl checks next
        in <root>/<Applications Folder>/Common/<activity_id> for an application
        NOTE: The id of the application should be the same as the id of the
        activity
        """
        test_set_id = 1
        self.create_cepaa_set(test_set_id)
        expected_path = "col{}/env{}".format(test_set_id, test_set_id)
        env = self.app.unrestrictedTraverse(expected_path)
        current_workitem = env.objectValues("Workitem")[-1]
        app = SimpleItem("act1").__of__(self.app.Applications.proc1)
        app.id = "act1"
        self.app.Applications._setOb("Common", Folder("Common"))
        self.app.Applications.Common._setOb("act1", app)
        current_application = env.getApplicationUrl(current_workitem.id)
        self.assertEqual(current_application, "Applications/proc1/act1")

    def test_getApplicationUrl_finds_application_attribute(self):
        """
        Test if EnvelopeInstance.getApplicationUrl checks next
        in <root>/<Applications Folder>/Common/<activity_id> for an application
        NOTE: This is for backward compatibility
        """
        test_set_id = 1
        self.create_cepaa_set(test_set_id)
        expected_path = "col{}/env{}".format(test_set_id, test_set_id)
        env = self.app.unrestrictedTraverse(expected_path)
        current_workitem = env.objectValues("Workitem")[-1]
        # no matching app in Applications or Applications/Common
        self.app.Applications.proc1._delOb("act1")
        self.wf.proc1.get("act1").application = "act1"
        current_application = env.getApplicationUrl(current_workitem.id)
        # WARNING:
        # app path (from the attribute) doesn't have a leading '/' in this case
        # and if we call the application from the envelope context
        # it will start the traversing from the envelope and it
        # will find the application by acquisition.
        # e.g.:
        # ../col/env/Applications/CDDA/EnvelopeDecideStartActivity.py
        # and context.getMySelf() will work in this case
        self.assertEqual("SomeFolder/act1", current_application)

    def test_application_invalid_to_valid_rename(self):
        """
        Reportek has a folder to store all the applications for the activities.

        An application path has this pattern:
         ``/<apps_folder>/<proc_id>/<app_id>``

        Let's say we have an application with this path:
         ``/Applications/wise_soe/Draft``

        In order to be able to map activities to applications, when renaming
        an application, the new name must pass a validation mechanism.

        - First, the process id is identified by looking at the application
          path ``(wise_soe)``
        - A list with all the ids of activities for that process is pulled
          from WorkflowEngine
        - In order to be valid, the new name of the application must match
          one of the ids in the list
        """
        self.create_cepaa_set(1)
        app = SimpleItem("act1").__of__(self.app.Applications.proc1)
        app.id = "act1"
        self.app.Applications.proc1._setOb("act1", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "bad_name",
            self.app.Applications.proc1,
            "act1",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        message = (
            "Id bad_name was not mapped by path to any activity. "
            "Application act1 mapped by path to activity "
            "/WorkflowEngine/proc1/act1."
        )
        self.assertEqual(message, self.app.REQUEST["manage_tabs_message"])

    def test_application_invalid_to_invalid_rename(self):
        self.create_cepaa_set(1)
        app = SimpleItem("still_bad_name").__of__(self.app.Applications.proc1)
        app.id = "still_bad_name"
        self.app.Applications.proc1._setOb("still_bad_name", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "bad_name",
            self.app.Applications.proc1,
            "still_bad_name",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        message = (
            "Id bad_name was not mapped by path to any activity. "
            "Id still_bad_name does not match any activity "
            "name in process /WorkflowEngine/proc1. "
            "Choose a valid name from this list: Begin, End, act1"
        )
        self.assertEqual(message, self.app.REQUEST["manage_tabs_message"])

    def test_application_valid_to_valid_rename(self):
        self.create_cepaa_set(1)
        self.wf.proc1.addActivity("act2")
        app = SimpleItem("act2").__of__(self.app.Applications.proc1)
        app.id = "act2"
        self.app.Applications.proc1._setOb("act2", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "act1",
            self.app.Applications.proc1,
            "act2",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        message = (
            "Activity /WorkflowEngine/proc1/act1 has no application "
            "mapped by path now. "
            "Application act2 mapped by path to activity"
            " /WorkflowEngine/proc1/act2."
        )
        self.assertEqual(message, self.app.REQUEST["manage_tabs_message"])

    def test_application_valid_to_invalid_rename(self):
        self.create_cepaa_set(1)
        app = SimpleItem("bad_name").__of__(self.app.Applications.proc1)
        app.id = "bad_name"
        self.app.Applications.proc1._setOb("bad_name", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "act1",
            self.app.Applications.proc1,
            "bad_name",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        message = (
            "Activity /WorkflowEngine/proc1/act1 has no application "
            "mapped by path now. "
            "Id bad_name does not match any activity name in process"
            " /WorkflowEngine/proc1. "
            "Choose a valid name from this list: Begin, End, act1"
        )
        self.assertEqual(message, self.app.REQUEST["manage_tabs_message"])

    def test_application_valid_delete(self):
        self.create_cepaa_set(1)
        app = SimpleItem("Renamed_Draft").__of__(self.app.Applications.proc1)
        app.id = "act1"
        self.app.Applications.proc1._setOb("act1", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "act1",
            None,  # empty newParent & empty newName means deletion
            "",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        self.assertEqual(
            "Application act1 deleted! "
            "Activity /WorkflowEngine/proc1/act1 has no "
            "application mapped by path now.",
            self.app.REQUEST["manage_tabs_message"],
        )

    def test_application_invalid_delete(self):
        self.create_cepaa_set(1)
        app = SimpleItem("Renamed_Draft").__of__(self.app.Applications.proc1)
        app.id = "bad_name"
        self.app.Applications.proc1._setOb("bad_name", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "bad_name",
            None,  # empty newParent & empty newName means deletion
            "",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        self.assertEqual(
            "Application bad_name deleted! "
            "Id bad_name was not mapped by path to any activity.",
            self.app.REQUEST["manage_tabs_message"],
        )

    def test_application_valid_create(self):
        self.create_cepaa_set(1)
        app = SimpleItem("Renamed_Draft").__of__(self.app.Applications.proc1)
        app.id = "act1"
        self.app.Applications.proc1._setOb("act1", app)
        event = ObjectMovedEvent(app, None, "", self.app.Applications.proc1, "act1")
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        self.assertEqual(
            "Application act1 mapped by path to activity /WorkflowEngine/proc1/act1.",
            self.app.REQUEST["manage_tabs_message"],
        )

    def test_application_invalid_create(self):
        self.create_cepaa_set(1)
        app = SimpleItem("invalid_id").__of__(self.app.Applications.proc1)
        app.id = "invalid_id"
        self.app.Applications.proc1._setOb("invalid_id", app)
        event = ObjectMovedEvent(
            app, None, "", self.app.Applications.proc1, "invalid_id"
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        message = (
            "Id invalid_id does not match any activity name "
            "in process /WorkflowEngine/proc1. "
            "Choose a valid name from this list: Begin, End, act1"
        )
        self.assertEqual(message, self.app.REQUEST["manage_tabs_message"])

    def test_application_valid_move_from_one_proc_to_another(self):
        self.create_cepaa_set(1)
        self.create_cepaa_set(2)
        # a valid movement is when proc1 and proc2 have a common activity id
        # so we add act1 to proc2 too
        self.wf.proc2.addActivity("act1")
        app = SimpleItem("act1").__of__(self.app.Applications.proc1)
        app.id = "act1"
        self.app.Applications.proc1._setOb("act1", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "act1",
            self.app.Applications.proc2,
            "act1",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        self.assertEqual(
            "Application act1 moved! "
            "Activity /WorkflowEngine/proc1/act1 has no application "
            "mapped by path now. "
            "Application act1 mapped by path to activity "
            "/WorkflowEngine/proc2/act1.",
            self.app.REQUEST["manage_tabs_message"],
        )

    def test_application_invalid_move_from_one_proc_to_another(self):
        self.create_cepaa_set(1)
        self.create_cepaa_set(2)
        # this happens when proc1 and proc2 do not have a common activity id
        app = SimpleItem("act1").__of__(self.app.Applications.proc1)
        app.id = "act1"
        self.app.Applications.proc1._setOb("act1", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "act1",
            self.app.Applications.proc2,
            "act1",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        message = (
            "Application act1 moved! "
            "Activity /WorkflowEngine/proc1/act1 has no "
            "application mapped by path now. "
            "Id act1 does not match any activity name in "
            "process /WorkflowEngine/proc2. "
            "Choose a valid name from this list: Begin, End, act2"
        )
        self.assertEqual(message, self.app.REQUEST["manage_tabs_message"])

    def test_application_valid_move_from_exterior_to_process_folder(self):
        self.create_cepaa_set(1)
        app = SimpleItem("act1").__of__(self.app.Applications.proc1)
        app.id = "act1"
        self.app.Applications.proc1._setOb("act1", app)
        event = ObjectMovedEvent(
            app, self.app, "act1", self.app.Applications.proc1, "act1"
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        self.assertEqual(
            "Application act1 mapped by path to activity /WorkflowEngine/proc1/act1.",
            self.app.REQUEST["manage_tabs_message"],
        )

    def test_application_invalid_move_from_exterior_to_process_folder(self):
        self.create_cepaa_set(1)
        app = SimpleItem("act2").__of__(self.app.Applications.proc1)
        app.id = "act2"
        self.app.Applications.proc1._setOb("act2", app)
        event = ObjectMovedEvent(
            app, self.app, "act2", self.app.Applications.proc1, "act2"
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        message = (
            "Id act2 does not match any activity name in process "
            "/WorkflowEngine/proc1. "
            "Choose a valid name from this list: Begin, End, act1"
        )
        self.assertEqual(message, self.app.REQUEST["manage_tabs_message"])

    def test_application_valid_move_from_process_folder_to_exterior(self):
        self.create_cepaa_set(1)
        app = SimpleItem("act1").__of__(self.app)
        app.id = "act1"
        self.app._setOb("act1", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "act1",
            self.app,
            "act1",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        self.assertEqual(
            "Application act1 moved! "
            "Activity /WorkflowEngine/proc1/act1 has no "
            "application mapped by path now.",
            self.app.REQUEST["manage_tabs_message"],
        )

    def test_application_invalid_move_from_process_folder_to_exterior(self):
        self.create_cepaa_set(1)
        app = SimpleItem("act2").__of__(self.app)
        app.id = "act2"
        self.app._setOb("act2", app)
        event = ObjectMovedEvent(
            app,
            self.app.Applications.proc1,
            "act2",
            self.app,
            "act2",
        )
        # simulate a ObjectMovedEvent catch
        OpenFlowEngine.handle_application_move_events(event)
        self.assertEqual(
            "Application act2 moved! Id act2 was not mapped by path to any activity.",
            self.app.REQUEST["manage_tabs_message"],
        )


class EnvelopeRdfTestCase(BaseTest, ConfigureReportek):
    def afterSetUp(self):
        super(EnvelopeRdfTestCase, self).afterSetUp()
        self.createStandardDependencies()
        self.createStandardCollection()
        self.assertTrue(
            hasattr(self.app, "collection"), "Collection did not get created"
        )
        self.assertNotEqual(self.app.collection, None)
        col = self.app.collection
        self.login()  # Login as test_user_1_
        user = getSecurityManager().getUser()
        self.app.REQUEST.AUTHENTICATED_USER = user
        simple_addEnvelope(
            col.manage_addProduct["Reportek"],
            "",
            "",
            "2003",
            "2004",
            "",
            "http://rod.eionet.eu.int/localities/1",
            REQUEST=None,
            previous_delivery="",
        )
        self.envelope = None
        for env in col.objectValues("Report Envelope"):
            self.envelope = env
            break
        self.envelope.id = "envu2nsuq"
        self.envelope.reportingdate = DateTime("2014/05/02 09:58:41 UTC")
        self.engine.content_registry_ping = Mock()
        # add subobjects of type document, feedback, hyperlink
        content = "test content for our document"
        self.doc = add_document(self.envelope, create_upload_file(content, "foo.txt"))
        self.doc2 = add_document(
            self.envelope,
            create_upload_file(content, "foo.txt"),
            id="file2",
            restricted=True,
        )
        # self.doc = add_document(self.envelope,
        # create_upload_file(content,
        #                   'foo space foo.xml'))
        self.doc.upload_time = Mock(return_value=DateTime("2014/05/02 09:58:41 UTC"))
        self.doc2.upload_time = Mock(return_value=DateTime("2014/05/02 09:58:42 UTC"))

        feedbacktext = "feedback text"
        setattr(
            self.root.getPhysicalRoot(),
            constants.CONVERTERS_ID,
            Converters.Converters(),
        )
        safe_html = Mock(convert=Mock(return_value=Mock(text=feedbacktext)))
        getattr(
            self.root.getPhysicalRoot(), constants.CONVERTERS_ID
        ).__getitem__ = Mock(return_value=safe_html)
        self.feed = add_feedback(
            self.envelope, feedbacktext, feedbackId="feedback1399024721"
        )
        self.feed2 = add_feedback(
            self.envelope,
            feedbacktext,
            feedbackId="feedback1399024722",
            restricted=True,
            idx=1,
        )
        postingdate = DateTime("2014/05/02 09:58:41 UTC")
        self.feed.postingdate = postingdate
        self.feed2.postingdate = postingdate
        self.link = add_hyperlink(self.envelope, "hyper/link")
        self.link.upload_time = Mock(return_value=DateTime("2014/05/02 09:58:43 UTC"))
        self.envelope._content_registry_ping = Mock()

    def test_subobjectsForContentRegistry(self):
        objsByType = self.envelope._getObjectsForContentRegistry()
        expectedObjsByType = {
            "Report Hyperlink": [self.link],
            "Report Feedback": [self.feed, self.feed2],
            "Report Document": [self.doc, self.doc2],
        }
        self.assertDictEqual(objsByType, expectedObjsByType)

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_rdf(self, mock_commit):
        self.envelope.release_envelope()
        self.envelope.reportingdate = DateTime("2014/05/02 09:58:41 UTC")
        rdf = self.envelope.rdf(self.app.REQUEST)
        f = open(os.path.join(TESTDIR, "rdf.xml"), "r")
        expected = f.read()
        f.close()
        self.assertEqual(str(rdf), expected)

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_space_in_name(self, mock_commit):
        self.doc.id = "another document id with space.txt"
        self.envelope.release_envelope()
        self.envelope.reportingdate = DateTime("2014/05/02 09:58:41 UTC")
        rdf = self.envelope.rdf(self.app.REQUEST)
        f = open(os.path.join(TESTDIR, "rdf_space.xml"), "r")
        expected = f.read()
        f.close()
        self.assertEqual(str(rdf), expected)


class EnvelopeCRTestCase(BaseTest, ConfigureReportek):
    def afterSetUp(self):
        super(EnvelopeCRTestCase, self).afterSetUp()
        self.createStandardDependencies()
        self.createStandardCollection()
        self.assertTrue(
            hasattr(self.app, "collection"), "Collection did not get created"
        )
        self.assertNotEqual(self.app.collection, None)
        col = self.app.collection
        self.login()  # Login as test_user_1_
        user = getSecurityManager().getUser()
        self.app.REQUEST.AUTHENTICATED_USER = user
        self.envelope = simple_addEnvelope(
            col.manage_addProduct["Reportek"],
            "",
            "",
            "2003",
            "2004",
            "",
            "http://rod.eionet.eu.int/localities/1",
            REQUEST=None,
            previous_delivery="",
        )
        self.engine.cr_api_url = "http://none"
        self.pingger = self.engine.contentRegistryPingger
        self.assertTrue(bool(self.pingger))
        ContentRegistryPingger.ContentRegistryPingger.content_registry_ping_async = (
            Mock()
        )  # noqa
        ContentRegistryPingger.ContentRegistryPingger.content_registry_ping = Mock(  # noqa
            return_value=(True, "Pinged")
        )
        # add subobjects of type document, feedback, hyperlink
        content = "test content for our document"
        self.doc = add_document(self.envelope, create_upload_file(content, "foo.txt"))

        feedbacktext = "feedback text"
        setattr(
            self.root.getPhysicalRoot(),
            constants.CONVERTERS_ID,
            Converters.Converters(),
        )
        safe_html = Mock(convert=Mock(return_value=Mock(text=feedbacktext)))
        getattr(
            self.root.getPhysicalRoot(), constants.CONVERTERS_ID
        ).__getitem__ = Mock(return_value=safe_html)
        self.feed = add_feedback(self.envelope, feedbacktext)
        self.link = add_hyperlink(self.envelope, "hyper/link")

    def test_subobjectsForContentRegistry(self):
        objsByType = self.envelope._getObjectsForContentRegistry()
        expectedObjsByType = {
            "Report Hyperlink": [self.link],
            "Report Feedback": [self.feed],
            "Report Document": [self.doc],
        }
        self.assertDictEqual(objsByType, expectedObjsByType)

    def test_ping_create(self):
        expectedUris = set(
            [
                self.envelope.absolute_url() + "/rdf",
                self.doc.absolute_url(),
                self.feed.absolute_url(),
                self.link.absolute_url(),
            ]
        )
        self.envelope.content_registry_ping()

        self.assertTrue(
            ContentRegistryPingger.ContentRegistryPingger.content_registry_ping.called  # noqa
        )
        call_args = ContentRegistryPingger.ContentRegistryPingger.content_registry_ping.call_args  # noqa
        args = call_args[0]
        kwargs = call_args[1]
        self.assertEqual(len(args), 1)
        uris = args[0]
        self.assertEqual(len(uris), 4)
        self.assertEqual(set(uris), expectedUris)
        self.assertEqual(len(kwargs), 2)
        ping_argument = kwargs.get("ping_argument")
        self.assertEqual(ping_argument, "create")

    def test_ping_delete(self):
        expectedUris = set(
            [
                self.envelope.absolute_url() + "/rdf",
                self.doc.absolute_url(),
                self.feed.absolute_url(),
                self.link.absolute_url(),
            ]
        )
        self.envelope.content_registry_ping(delete=True)

        self.assertTrue(
            ContentRegistryPingger.ContentRegistryPingger.content_registry_ping.called  # noqa
        )
        call_args = ContentRegistryPingger.ContentRegistryPingger.content_registry_ping.call_args  # noqa
        args = call_args[0]
        kwargs = call_args[1]
        self.assertEqual(len(args), 1)
        uris = args[0]
        self.assertEqual(len(uris), 4)
        self.assertEqual(set(uris), expectedUris)
        self.assertEqual(len(kwargs), 2)
        ping_argument = kwargs.get("ping_argument")
        self.assertEqual(ping_argument, "delete")

    def test_ping_sync(self):
        expectedUris = set(
            [
                self.envelope.absolute_url() + "/rdf",
                self.doc.absolute_url(),
                self.feed.absolute_url(),
                self.link.absolute_url(),
            ]
        )
        self.envelope.content_registry_ping(_async=False)

        self.assertTrue(
            ContentRegistryPingger.ContentRegistryPingger.content_registry_ping.called  # noqa
        )
        call_args = ContentRegistryPingger.ContentRegistryPingger.content_registry_ping.call_args  # noqa
        args = call_args[0]
        kwargs = call_args[1]
        self.assertEqual(len(args), 1)
        uris = args[0]
        self.assertEqual(len(uris), 4)
        self.assertEqual(set(uris), expectedUris)
        self.assertEqual(len(kwargs), 2)
        ping_argument = kwargs.get("ping_argument")
        self.assertEqual(ping_argument, "create")
