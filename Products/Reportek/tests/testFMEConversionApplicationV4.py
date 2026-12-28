# -*- coding: utf-8 -*-
"""Tests for the FME Flow API v4 support of RemoteFMEConversionApplication"""

import json
from io import BytesIO
from unittest.mock import Mock, patch

from AccessControl import Unauthorized
from AccessControl.SecurityManagement import newSecurityManager, noSecurityManager
from AccessControl.users import SimpleUser
from AccessControl.ZopeGuards import guarded_getattr
from DateTime import DateTime
from OFS.Folder import Folder

from Products.Reportek.RemoteFMEConversionApplication import (
    RemoteFMEConversionApplication,
)

from .common import BaseUnitTest

WKS_PARAMS_V4 = "{{'publishedParameters': {{'inputfile': '{GET_FILE}'}}}}"
WKS_PARAMS_V3 = (
    "{{'publishedParameters': [{{'name': 'inputfile', 'value': '{GET_FILE}'}}]}}"
)


class FakeWorkitem(object):
    """Minimal workitem: the application stores its state on it"""

    def __init__(self, app_name, storage, env):
        setattr(self, app_name, storage)
        self.env = env
        self.events = []
        self.activity_id = "FMEConversion"
        self.id = "workitem"
        self.failure = False
        self._p_changed = 0

    def addEvent(self, message):
        self.events.append(message)

    def getMySelf(self):
        return self.env


class FMEConversionApplicationV4Test(BaseUnitTest):
    def _make_app(self, api_version="v4", wks_params=WKS_PARAMS_V4):
        app = RemoteFMEConversionApplication(
            "fme",
            "",
            "https://fme.example",
            "",
            "a-token",
            "",
            "",
            "",
            "minute",
            "fmerest/v3/resources/connections/FME_SHAREDRESOURCE_TEMP",
            "convdir",
            "fmerest/v3/transformations/submit",
            None,
            "gml",
            False,
            "conversions/convert.fmw",
            wks_params,
            True,
            300,
            "fme_app",
            nRetries=5,
            FMEApiVersion=api_version,
            FMEApiEndpoint="fmeapiv4",
            FMEResourceConnection="FME_SHAREDRESOURCE_TEMP",
            FMERepository="conversions",
        )
        env = Mock()
        env.getPhysicalPath.return_value = ("", "cdr", "env")
        env.objectIds.return_value = []
        env.dataflow_uris = ["http://rod.eionet.europa.eu/obligations/780"]
        workitem = FakeWorkitem(
            "fme_app",
            {
                "upload": {
                    "retries_left": 5,
                    "last_error": None,
                    "next_run": DateTime(),
                    "status": "pending",
                    "paths": ["file.gml"],
                },
                "fmw_exec": {
                    "retries_left": 5,
                    "last_error": None,
                    "next_run": DateTime(),
                    "status": "pending",
                },
                "results": {},
                "cleanup": {
                    "retries_left": 5,
                    "last_error": None,
                    "next_run": DateTime(),
                    "status": "pending",
                },
            },
            env,
        )
        setattr(app, "workitem", workitem)
        return app, workitem, env

    # ------------------------------------------------------- uploaded files
    def _uploaded(self, paths, file_types="", gml_ids=(), **kwargs):
        app, workitem, env = self._make_app()
        app.FMEFileTypes = file_types
        workitem.fme_app["upload"]["paths"] = list(paths)
        env.objectIds.return_value = list(gml_ids)
        return app.get_uploaded_files("workitem", **kwargs)

    def test_the_single_file_is_the_last_one_of_the_first_type_found(self):
        paths = ["a.gml", "b.xml", "c.gml", "d.xml"]
        self.assertEqual(self._uploaded(paths, "xml\ngml", single_file=True), "d.xml")
        self.assertEqual(self._uploaded(paths, "GML", single_file=True), "c.gml")

    def test_without_a_file_of_the_types_the_single_file_is_a_zip(self):
        paths = ["a.gml", "b.zip", "c.ZIP", "d.txt"]
        self.assertEqual(self._uploaded(paths, "xml", single_file=True), "b.zip")
        self.assertEqual(self._uploaded(paths, single_file=True), "b.zip")

    def test_without_a_zip_the_single_file_is_the_last_one(self):
        self.assertEqual(self._uploaded(["a.gml", "b.txt"], single_file=True), "b.txt")

    def test_the_shapefile_is_the_last_one_not_converted_yet(self):
        paths = ["a.shp", "b.zip", "c.gml"]
        self.assertEqual(self._uploaded(paths, shapefile=True), "b.zip")
        # b was converted already: b.gml is in the envelope
        self.assertEqual(
            self._uploaded(paths, gml_ids=["b.gml", "x.txt"], shapefile=True),
            "a.shp",
        )
        self.assertEqual(
            self._uploaded(paths, gml_ids=["a.gml", "b.gml"], shapefile=True),
            paths,
        )

    def test_all_the_files_without_a_choice_or_any_file(self):
        self.assertEqual(self._uploaded(["a.gml", "b.zip"]), ["a.gml", "b.zip"])
        self.assertEqual(self._uploaded([], single_file=True), [])
        self.assertEqual(self._uploaded([], shapefile=True), [])

    # ------------------------------------------------------------- upload
    def _upload(self, app):
        doc = Mock()
        doc.title_or_id.return_value = "file.gml"
        doc.data_file.open.return_value = BytesIO(b"gml")
        app.get_files = Mock(return_value=[doc])
        response = Mock(status_code=200, content=b"")
        response.json.side_effect = ValueError("no body")
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=response,
        ) as post:
            app.upload_to_fme("workitem")
        return post

    def test_v4_upload_targets_the_resource_connection(self):
        app, workitem, _env = self._make_app()

        post = self._upload(app)

        url = post.call_args[0][0]
        self.assertEqual(
            url,
            "https://fme.example/fmeapiv4/resources/connections/"
            "FME_SHAREDRESOURCE_TEMP/upload",
        )
        self.assertEqual(
            post.call_args[1]["params"],
            {"path": "/convdir/cdr_env", "overwrite": "true"},
        )
        upload = getattr(workitem, "fme_app")["upload"]
        self.assertEqual(upload["status"], "completed")
        # v4 doesn't guarantee a response body, fall back on what we sent
        self.assertEqual(upload["paths"], ["file.gml"])

    def test_v3_upload_keeps_the_legacy_path(self):
        app, _workitem, _env = self._make_app(api_version="v3")

        post = self._upload(app)

        self.assertEqual(
            post.call_args[0][0],
            "https://fme.example/fmerest/v3/resources/connections/"
            "FME_SHAREDRESOURCE_TEMP/filesys/convdir/cdr_env",
        )

    def test_v4_upload_reports_partial_upload_as_error(self):
        app, workitem, _env = self._make_app()
        doc = Mock()
        doc.title_or_id.return_value = "file.gml"
        doc.data_file.open.return_value = BytesIO(b"gml")
        app.get_files = Mock(return_value=[doc])
        response = Mock(status_code=207, content=b"partial failure")
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=response,
        ):
            app.upload_to_fme("workitem")

        upload = getattr(workitem, "fme_app")["upload"]
        self.assertEqual(upload["status"], "pending")
        self.assertEqual(upload["retries_left"], 4)
        self.assertIn("207", upload["last_error"])

    def test_missing_resource_connection_is_reported(self):
        app, workitem, _env = self._make_app()
        app.FMEResourceConnection = ""
        doc = Mock()
        doc.title_or_id.return_value = "file.gml"
        doc.data_file.open.return_value = BytesIO(b"gml")
        app.get_files = Mock(return_value=[doc])

        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post"
        ) as post:
            app.upload_to_fme("workitem")

        post.assert_not_called()
        upload = getattr(workitem, "fme_app")["upload"]
        self.assertIn("resource connection", upload["last_error"])

    # ------------------------------------------------------- job submission
    def test_v4_job_is_submitted_with_repository_and_workspace(self):
        app, workitem, _env = self._make_app()
        response = Mock(status_code=202)
        response.json.return_value = {"id": 42}
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=response,
        ) as post:
            app.execute_workspace("workitem")

        self.assertEqual(post.call_args[0][0], "https://fme.example/fmeapiv4/jobs")
        payload = json.loads(post.call_args[1]["data"])
        self.assertEqual(
            payload,
            {
                "repository": "conversions",
                "workspace": "convert.fmw",
                "publishedParameters": {"inputfile": "file.gml"},
            },
        )
        results = getattr(workitem, "fme_app")["results"]
        self.assertEqual(results[42]["inputfile"], "file.gml")

    def test_v3_job_keeps_the_transformation_url(self):
        app, _workitem, _env = self._make_app(
            api_version="v3", wks_params=WKS_PARAMS_V3
        )
        response = Mock(status_code=202)
        response.json.return_value = {"id": 42}
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=response,
        ) as post:
            app.execute_workspace("workitem")

        self.assertEqual(
            post.call_args[0][0],
            "https://fme.example/fmerest/v3/transformations/submit/"
            "conversions/convert.fmw",
        )

    def test_a_broken_template_names_the_usual_cause(self):
        app, workitem, _env = self._make_app(
            wks_params="{{'publishedParameters': {{'inputfile': '{GET_FILE}',}}}}"
        )

        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post"
        ) as post:
            app.execute_workspace("workitem")

        post.assert_not_called()
        last_error = getattr(workitem, "fme_app")["fmw_exec"]["last_error"]
        self.assertIn("not valid JSON", last_error)
        self.assertIn("trailing comma", last_error)

    def test_v4_rejects_v3_shaped_published_parameters(self):
        app, workitem, _env = self._make_app(wks_params=WKS_PARAMS_V3)

        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post"
        ) as post:
            app.execute_workspace("workitem")

        post.assert_not_called()
        fmw_exec = getattr(workitem, "fme_app")["fmw_exec"]
        # a configuration error, retrying won't fix it
        self.assertEqual(fmw_exec["status"], "failed")
        self.assertEqual(fmw_exec["retries_left"], 0)
        self.assertIn("publishedParameters", fmw_exec["last_error"])

    # ------------------------------------------------------------- polling
    def _job_state(self, app, payload, status_code=200):
        response = Mock(status_code=status_code)
        response.json.return_value = payload
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.get",
            return_value=response,
        ) as get:
            state = app.get_job_state("workitem", 42)
        return state, get

    def test_v4_job_statuses_are_mapped(self):
        app, _workitem, _env = self._make_app()

        (state, _status), get = self._job_state(app, {"status": "success"})
        self.assertEqual(state, "success")
        self.assertEqual(get.call_args[0][0], "https://fme.example/fmeapiv4/jobs/42")

        for running in ("queued", "running"):
            (state, _status), _get = self._job_state(app, {"status": running})
            self.assertEqual(state, "retry")

        (state, status), _get = self._job_state(
            app, {"status": "failure", "statusMessage": "boom"}
        )
        self.assertEqual(state, "abort")
        self.assertIn("boom", status)

        (state, _status), _get = self._job_state(app, {"status": "cancelled"})
        self.assertEqual(state, "abort")

    def test_job_state_retries_on_http_error(self):
        app, _workitem, _env = self._make_app()

        (state, status), _get = self._job_state(app, {}, status_code=503)

        self.assertEqual(state, "retry")
        self.assertIn("503", status)

    def test_job_state_retries_on_unexpected_status_code(self):
        app, _workitem, _env = self._make_app()

        (state, status), _get = self._job_state(app, {"id": 42}, status_code=202)

        self.assertEqual(state, "retry")
        self.assertIn("202", status)

    def test_v3_job_statuses_are_mapped(self):
        app, _workitem, _env = self._make_app(api_version="v3")

        (state, _status), get = self._job_state(
            app, {"status": "SUCCESS", "result": {"status": "SUCCESS"}}
        )
        self.assertEqual(state, "success")
        self.assertEqual(
            get.call_args[0][0],
            "https://fme.example/fmerest/v3/transformations/jobs/id/42",
        )

        (state, _status), _get = self._job_state(app, {"status": "FME_FAILURE"})
        self.assertEqual(state, "abort")

    def test_v3_statuses_that_are_waited_for_or_left_alone(self):
        app, _workitem, _env = self._make_app(api_version="v3")
        for status in (
            "SUBMITTED",
            "QUEUED",
            "DELAYED",
            "PAUSED",
            "IN_PROCESS",
            "PULLED",
        ):
            (state, _status), _get = self._job_state(app, {"status": status})
            self.assertEqual(state, "retry", status)
        # a job that ran but whose translation did not succeed is left alone
        for result in ({"status": "FME_FAILURE"}, None):
            (state, status), _get = self._job_state(
                app, {"status": "SUCCESS", "result": result}
            )
            self.assertEqual((state, status), (None, "SUCCESS"))
        (state, status), _get = self._job_state(app, {"status": "SOMETHING_NEW"})
        self.assertEqual((state, status), (None, "SOMETHING_NEW"))

    # ------------------------------------------------------------ download
    def test_v4_downloadzip_lists_the_output_folder(self):
        app, _workitem, env = self._make_app()
        env.manage_addDDzipfile.side_effect = lambda file, verbose: (
            1,
            "zip added",
        )
        info = Mock(status_code=200)
        info.json.return_value = {
            "contents": [
                {"name": "result.gml", "type": "file"},
                {"name": "conversion_log.html", "type": "file"},
            ]
        }
        download = Mock(status_code=200, content=b"zip-bytes")
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.get",
            return_value=info,
        ) as get, patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=download,
        ) as post:
            result = app.handle_res_zip_download("workitem")

        self.assertEqual(result, (1, "zip added"))
        self.assertEqual(
            get.call_args[0][0],
            "https://fme.example/fmeapiv4/resources/connections/"
            "FME_SHAREDRESOURCE_TEMP/info",
        )
        self.assertEqual(
            get.call_args[1]["params"], {"path": "/convdir/cdr_env/output"}
        )
        self.assertEqual(
            post.call_args[0][0],
            "https://fme.example/fmeapiv4/resources/connections/"
            "FME_SHAREDRESOURCE_TEMP/downloadzip",
        )
        self.assertEqual(
            json.loads(post.call_args[1]["data"]),
            {
                "path": "/convdir/cdr_env/output",
                "items": ["result.gml", "conversion_log.html"],
                "zipFileName": "resources.zip",
            },
        )

    def test_v4_downloadzip_without_results(self):
        app, _workitem, _env = self._make_app()
        info = Mock(status_code=200)
        info.json.return_value = {"contents": []}
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.get",
            return_value=info,
        ), patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post"
        ) as post:
            result = app.handle_res_zip_download("workitem")

        post.assert_not_called()
        self.assertEqual(result[0], 404)
        self.assertIn("/convdir/cdr_env/output", result[1])

    def test_v4_downloadzip_reports_a_failed_listing(self):
        app, _workitem, _env = self._make_app()
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.get",
            return_value=Mock(status_code=403),
        ), patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post"
        ) as post:
            result = app.handle_res_zip_download("workitem")

        post.assert_not_called()
        self.assertEqual(result[0], 403)
        self.assertIn("Unable to list", result[1])

    # ------------------------------------------------------------- cleanup
    def test_v4_cleanup_deletes_the_envelope_folder(self):
        app, workitem, _env = self._make_app()
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.delete",
            return_value=Mock(status_code=204),
        ) as delete:
            app.handle_cleanup("workitem")

        self.assertEqual(
            delete.call_args[0][0],
            "https://fme.example/fmeapiv4/resources/connections/"
            "FME_SHAREDRESOURCE_TEMP/item",
        )
        self.assertEqual(delete.call_args[1]["params"], {"path": "/convdir/cdr_env"})
        self.assertEqual(getattr(workitem, "fme_app")["cleanup"]["status"], "completed")

    # -------------------------------------------------------- cancellation
    def test_v4_cancel_job(self):
        app, _workitem, _env = self._make_app()
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=Mock(status_code=204),
        ) as post:
            res = app.cancel_job(42, "workitem")

        self.assertEqual(res.status_code, 204)
        self.assertEqual(
            post.call_args[0][0], "https://fme.example/fmeapiv4/jobs/42/cancel"
        )

    def test_v3_cancel_job_falls_back_to_running_jobs(self):
        app, _workitem, _env = self._make_app(api_version="v3")
        responses = [Mock(status_code=404), Mock(status_code=204)]
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.delete",
            side_effect=responses,
        ) as delete:
            res = app.cancel_job(42, "workitem")

        self.assertEqual(res.status_code, 204)
        self.assertEqual(
            [call[0][0] for call in delete.call_args_list],
            [
                "https://fme.example/fmerest/v3/transformations/jobs/queued/42",
                "https://fme.example/fmerest/v3/transformations/jobs/running/42",
            ],
        )

    # ----------------------------------------------------------- token/auth
    def test_token_is_parsed_from_the_service_response(self):
        app, _workitem, _env = self._make_app()
        app.FMEToken = None
        app.FMEUser = "user"
        app.FMEPassword = "pass"  # betterleaks:allow (test fixture)
        app.FMETokenExpiration = "60"
        response = Mock(ok=True, content=b'{"serviceResponse": {"token": "tok"}}')
        response.json.return_value = {"serviceResponse": {"token": "tok"}}
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=response,
        ) as post:
            token = app.get_fme_token()

        self.assertEqual(token["token"], "tok")
        self.assertEqual(
            post.call_args[0][0], "https://fme.example/fmetoken/generate.json"
        )

    def test_plain_text_token_is_decoded(self):
        app, _workitem, _env = self._make_app()
        app.FMEToken = None
        app.FMETokenExpiration = "60"
        response = Mock(ok=True, content=b"plain-token\n")
        response.json.side_effect = ValueError("not json")
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=response,
        ):
            token = app.get_fme_token()

        self.assertEqual(token["token"], "plain-token")

    def test_auth_header_carries_a_text_token(self):
        app, _workitem, _env = self._make_app()
        app.FMEToken = b"bytes-token"

        self.assertEqual(
            app.get_auth_header("workitem"),
            {"Authorization": "fmetoken token=bytes-token"},
        )


class FMEConversionApplicationSecurityTest(BaseUnitTest):
    """The application drives conversions; none of that may be published."""

    PRIVATE = [
        "get_fme_token",
        "get_token",
        "get_auth_header",
        "get_headers",
        "get_request_timeout",
        "get_api_root",
        "get_resource_url",
        "get_resource_items",
        "upload_to_fme",
        "execute_workspace",
        "get_job_state",
        "poll_results",
        "handle_cleanup",
        "handle_res_zip_download",
        "cancel_job",
        "delete_job",
    ]

    def test_internals_are_not_web_accessible(self):
        for name in self.PRIVATE:
            roles = getattr(
                RemoteFMEConversionApplication, name + "__roles__", "ABSENT"
            )
            self.assertEqual(
                roles, (), "%s is reachable through the publisher (%r)" % (name, roles)
            )

    def test_management_screens_need_a_permission(self):
        for name, permission in (
            ("manage_settings", "_View_management_screens_Permission"),
            ("manage_settings_html", "_View_management_screens_Permission"),
            ("has_secret", "_View_management_screens_Permission"),
            ("index_html", "_View_configuration_Permission"),
            ("is_v4", "_View_configuration_Permission"),
        ):
            roles = getattr(RemoteFMEConversionApplication, name + "__roles__", None)
            self.assertEqual(getattr(roles, "_p", None), permission, name)

    def test_the_object_stays_reachable(self):
        """The envelope traverses to the application as the reporter.

        A reporter holds its role locally on its own collection, never on
        /Applications, so protecting the object itself locks the workflow out
        with "You are not allowed to access FMEConversionApplication".
        """
        self.assertEqual(
            getattr(RemoteFMEConversionApplication, "__roles__", "ABSENT"), "ABSENT"
        )

    def test_a_plain_authenticated_user_can_traverse_to_it(self):
        folder = Folder("f")
        app = self._make_app()
        folder._setObject("fme", app)
        newSecurityManager(None, SimpleUser("rep", "", ["Authenticated"], []))
        try:
            guarded_getattr(folder, "fme")
        finally:
            noSecurityManager()

    def test_configuration_attributes_carry_no_permission(self):
        """Protecting a plain value denies everybody, Managers included.

        AccessControl validates the acquisition context of the value, and a
        string has none, so `declareProtected` on a data attribute locks out
        every user whose account lives in a user folder.
        """
        for name in RemoteFMEConversionApplication.PROTECTED_ATTRIBUTES:
            self.assertEqual(
                getattr(RemoteFMEConversionApplication, name + "__roles__", "ABSENT"),
                "ABSENT",
                "%s is permission protected, which denies every real user" % name,
            )

    def test_the_configuration_is_denied_to_restricted_code(self):
        app = self._make_app()
        for name in RemoteFMEConversionApplication.PROTECTED_ATTRIBUTES:
            self.assertFalse(
                app.__allow_access_to_unprotected_subobjects__(name),
                "%s is readable through the publisher" % name,
            )
        for name in ("title", "id", "meta_type"):
            self.assertTrue(app.__allow_access_to_unprotected_subobjects__(name))

    def test_nobody_reads_the_configuration_off_the_object(self):
        folder = Folder("f")
        app = self._make_app()
        folder._setObject("fme", app)
        for user in (
            SimpleUser("anon", "", ["Anonymous"], []),
            SimpleUser("rep", "", ["Authenticated"], []),
            SimpleUser("boss", "", ["Manager"], []),
        ):
            newSecurityManager(None, user)
            try:
                for name in (
                    "FMEPassword",
                    "FMEToken",
                    "FMEServer",
                    "FMEWorkspaceParams",
                ) + tuple(self.PRIVATE):
                    with self.assertRaises(
                        Unauthorized,
                        msg="%s is readable by %s" % (name, user.getUserName()),
                    ):
                        guarded_getattr(folder.fme, name)
            finally:
                noSecurityManager()

    def test_a_manager_reads_the_configuration_through_the_accessor(self):
        folder = Folder("f")
        app = self._make_app()
        folder._setObject("fme", app)
        newSecurityManager(None, SimpleUser("boss", "", ["Manager"], []))
        try:
            for name in ("get_settings", "has_secret", "is_v4"):
                guarded_getattr(folder.fme, name)
            settings = folder.fme.get_settings()
        finally:
            noSecurityManager()

        self.assertEqual(settings["FMEServer"], "https://fme.example")
        for name in RemoteFMEConversionApplication.SENSITIVE_ATTRIBUTES:
            self.assertNotIn(name, settings)

    def test_a_reporter_cannot_use_the_accessor(self):
        folder = Folder("f")
        app = self._make_app()
        folder._setObject("fme", app)
        newSecurityManager(None, SimpleUser("rep", "", ["Authenticated"], []))
        try:
            with self.assertRaises(Unauthorized):
                guarded_getattr(folder.fme, "get_settings")
        finally:
            noSecurityManager()

    def _make_app(self):
        return RemoteFMEConversionApplication(
            "fme",
            "",
            "https://fme.example",
            "",
            "a-token",
            "user",
            "secret",
            "",
            "minute",
            "up",
            "dir",
            "tr",
            None,
            "gml",
            False,
            "w.fmw",
            None,
            True,
            300,
            "fme_app",
        )


class FMEConversionApplicationTimeoutTest(BaseUnitTest):
    def _app(self, connect=10, read=300):
        app = RemoteFMEConversionApplication(
            "fme",
            "",
            "https://fme.example",
            "",
            "a-token",
            "",
            "",
            "",
            "minute",
            "up",
            "convdir",
            "tr",
            None,
            "gml",
            False,
            "conversions/convert.fmw",
            None,
            True,
            300,
            "fme_app",
            nRetries=5,
            FMEApiVersion="v4",
            FMEApiEndpoint="fmeapiv4",
            FMEResourceConnection="CONN",
            FMERepository="conversions",
            FMEConnectTimeout=connect,
            FMEReadTimeout=read,
        )
        env = Mock()
        env.getPhysicalPath.return_value = ("", "cdr", "env")
        workitem = Mock()
        workitem.getMySelf.return_value = env
        setattr(app, "workitem", workitem)
        return app

    def test_timeout_defaults_to_connect_and_read(self):
        self.assertEqual(self._app().get_request_timeout(), (10.0, 300.0))

    def test_timeout_accepts_strings_from_the_settings_form(self):
        self.assertEqual(self._app("5", "120").get_request_timeout(), (5.0, 120.0))

    def test_empty_or_zero_timeout_disables_it(self):
        self.assertEqual(self._app("", "60").get_request_timeout(), (None, 60.0))
        self.assertIsNone(self._app("", "").get_request_timeout())
        self.assertIsNone(self._app(0, 0).get_request_timeout())

    def test_requests_carry_the_timeout(self):
        app = self._app("5", "120")
        response = Mock(status_code=200)
        response.json.return_value = {"status": "success"}
        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.get",
            return_value=response,
        ) as get:
            app.get_job_state("workitem", 42)

        self.assertEqual(get.call_args[1]["timeout"], (5.0, 120.0))


class FMEConversionApplicationSettingsFormTest(BaseUnitTest):
    """The settings form must survive a reload or a partial submit."""

    def _app(self):
        app = RemoteFMEConversionApplication(
            "fme",
            "t",
            "https://fme.example",
            "",
            "tok",
            "user",
            "secret",
            "60",
            "minute",
            "up",
            "dir",
            "tr",
            None,
            "gml",
            True,
            "w.fmw",
            None,
            True,
            300,
            "act",
            nRetries=7,
            FMEApiVersion="v4",
            FMEResourceConnection="CONN",
            FMERepository="repo",
            FMEConnectTimeout=10,
            FMEReadTimeout=300,
        )
        app.manage_settings_html = Mock(return_value="<html/>")
        return app

    def _request(self, form):
        request = Mock()
        request.form = form
        return request

    def test_a_reload_does_not_wipe_the_configuration(self):
        app = self._app()

        app.manage_settings(self._request({}))

        self.assertEqual(app.FMEServer, "https://fme.example")
        self.assertEqual(app.FMEPassword, "secret")
        self.assertEqual(app.nRetries, 7)
        self.assertTrue(app.FMEUploadAll)
        self.assertEqual(
            app.manage_settings_html.call_args[1]["manage_tabs_message"],
            "Nothing submitted, settings unchanged.",
        )

    def test_a_partial_submit_keeps_the_fields_it_omits(self):
        app = self._app()

        app.manage_settings(
            self._request({"title": "new", "FMEServer": "https://new.example"})
        )

        self.assertEqual(app.title, "new")
        self.assertEqual(app.FMEServer, "https://new.example")
        self.assertEqual(app.FMEPassword, "secret")
        self.assertEqual(app.FMEResourceConnection, "CONN")
        self.assertEqual(app.nRetries, 7)

    def test_numbers_fall_back_when_they_are_not_numbers(self):
        app = self._app()

        app.manage_settings(
            self._request(
                {
                    "nRetries": "not-a-number",
                    "FMEReadTimeout": "",
                    "retryFrequency": "60",
                }
            )
        )

        self.assertEqual(app.nRetries, 7)
        self.assertEqual(app.FMEReadTimeout, 300)
        self.assertEqual(app.retryFrequency, 60)
        self.assertEqual(app.get_request_timeout(), (10.0, 300.0))

    def test_unticked_checkboxes_are_cleared_on_a_real_submit(self):
        app = self._app()

        app.manage_settings(self._request({"title": "t"}))

        self.assertFalse(app.FMEUploadAll)
        self.assertFalse(app.FMEConvCleanup)


class FMEConversionApplicationCredentialsTest(BaseUnitTest):
    def _app(self):
        app = RemoteFMEConversionApplication(
            "fme",
            "t",
            "https://fme.example",
            "",
            "stored-token",
            "user",
            "stored-password",
            "60",
            "minute",
            "up",
            "dir",
            "tr",
            None,
            "gml",
            False,
            "w.fmw",
            None,
            True,
            300,
            "act",
        )
        app.manage_settings_html = Mock(return_value="<html/>")
        return app

    def _request(self, form):
        request = Mock()
        request.form = form
        return request

    def test_an_empty_field_keeps_the_stored_credential(self):
        app = self._app()

        app.manage_settings(
            self._request({"title": "t", "FMEPassword": "", "FMEToken": ""})
        )

        self.assertEqual(app.FMEPassword, "stored-password")
        self.assertEqual(app.FMEToken, "stored-token")

    def test_a_new_value_replaces_the_credential(self):
        app = self._app()

        app.manage_settings(self._request({"title": "t", "FMEPassword": "new-pw"}))

        self.assertEqual(app.FMEPassword, "new-pw")
        self.assertEqual(app.FMEToken, "stored-token")

    def test_the_clear_checkbox_removes_the_credential(self):
        app = self._app()

        app.manage_settings(self._request({"title": "t", "FMETokenClear": "1"}))

        self.assertEqual(app.FMEToken, "")
        self.assertEqual(app.FMEPassword, "stored-password")

    def test_has_secret_reports_without_disclosing(self):
        app = self._app()

        self.assertTrue(app.has_secret("FMEPassword"))
        self.assertTrue(app.has_secret("FMEToken"))
        app.FMEToken = ""
        self.assertFalse(app.has_secret("FMEToken"))
        with self.assertRaises(ValueError):
            app.has_secret("FMEServer")


class FMEConversionApplicationValidationTest(BaseUnitTest):
    """The settings page reports what would break at conversion time."""

    def _app(self, **kwargs):
        settings = dict(
            FMEApiVersion="v4",
            FMEResourceConnection="CONN",
            FMERepository="repo",
            FMEWorkspaceParams=WKS_PARAMS_V4,
            FMEUploadParams=None,
            FMEWorkspace="convert.fmw",
        )
        settings.update(kwargs)
        return RemoteFMEConversionApplication(
            "fme",
            "",
            "https://fme.example",
            "",
            "a-token",
            "",
            "",
            "",
            "minute",
            "up",
            "dir",
            "tr",
            settings["FMEUploadParams"],
            "gml",
            False,
            settings["FMEWorkspace"],
            settings["FMEWorkspaceParams"],
            True,
            300,
            "fme_app",
            nRetries=5,
            FMEApiVersion=settings["FMEApiVersion"],
            FMEApiEndpoint="fmeapiv4",
            FMEResourceConnection=settings["FMEResourceConnection"],
            FMERepository=settings["FMERepository"],
        )

    def _messages(self, app, level=None):
        return [
            p["message"]
            for p in app.validate_settings()
            if level is None or p["level"] == level
        ]

    def test_a_sound_v4_configuration_has_nothing_to_report(self):
        self.assertEqual(self._app().validate_settings(), [])

    def test_missing_v4_settings_are_errors(self):
        messages = " ".join(
            self._messages(
                self._app(FMEResourceConnection="", FMERepository=""), "error"
            )
        )

        self.assertIn("FME Resource connection is empty", messages)
        self.assertIn("FME Repository is empty", messages)

    def test_a_trailing_comma_is_named(self):
        app = self._app(
            FMEWorkspaceParams="{{'publishedParameters': {{'inputfile': '{GET_FILE}',}}}}"
        )

        messages = " ".join(self._messages(app, "error"))

        self.assertIn("not valid JSON", messages)
        self.assertIn("trailing comma", messages)

    def test_a_v3_shaped_template_on_v4_is_an_error(self):
        app = self._app(FMEWorkspaceParams=WKS_PARAMS_V3)

        self.assertIn("v4 expects an object", " ".join(self._messages(app, "error")))

    def test_a_v4_shaped_template_on_v3_is_an_error(self):
        app = self._app(FMEApiVersion="v3", FMEWorkspaceParams=WKS_PARAMS_V4)

        self.assertIn("v3 expects a list", " ".join(self._messages(app, "error")))

    def test_tmdirectives_on_v4_is_a_warning(self):
        app = self._app(
            FMEWorkspaceParams=(
                "{{'publishedParameters': {{'inputfile': '{GET_FILE}'}},"
                " 'TMDirectives': {{'rtc': false}}}}"
            )
        )

        self.assertIn("TMDirectives", " ".join(self._messages(app, "warning")))

    def test_an_unknown_variable_is_named(self):
        app = self._app(
            FMEWorkspaceParams="{{'publishedParameters': {{'f': '{GET_TYPO}'}}}}"
        )

        messages = " ".join(self._messages(app, "error"))

        self.assertIn("GET_TYPO", messages)
        self.assertIn("GET_SHAPEFILE", messages)

    def test_undoubled_braces_are_explained(self):
        app = self._app(FMEWorkspaceParams='{"publishedParameters": {}}')

        self.assertIn("braces must be doubled", " ".join(self._messages(app, "error")))

    def test_v3_upload_params_are_flagged_on_v4(self):
        app = self._app(FMEUploadParams="createDirectories: true")

        self.assertIn("createDirectories", " ".join(self._messages(app, "warning")))

    def test_credentials_are_checked(self):
        app = self._app()
        app.FMEToken = ""

        self.assertIn("No FME token", " ".join(self._messages(app, "error")))

    def test_the_server_must_be_a_web_address(self):
        app = self._app()
        app.FMEServer = " "
        self.assertIn("FME Server is empty.", self._messages(app, "error"))
        app.FMEServer = "fme.example"
        self.assertIn(
            "FME Server does not start with http:// or https://.",
            self._messages(app, "warning"),
        )

    def test_a_v4_workspace_is_named_without_its_repository(self):
        app = self._app(FMEWorkspace="repo/convert.fmw")
        warnings = " ".join(self._messages(app, "warning"))
        self.assertIn("bare workspace name in v4", warnings)

    def test_v3_needs_the_upload_endpoint_and_the_transformation(self):
        app = self._app(
            FMEApiVersion="v3",
            FMEWorkspaceParams=WKS_PARAMS_V3,
            FMEResourceConnection="",
            FMERepository="",
            FMEWorkspace="repo/convert.fmw",
        )
        app.FMEUploadEndpoint = ""
        app.FMETransformation = None
        errors = self._messages(app, "error")
        self.assertIn("FME Upload endpoint is empty.", errors)
        self.assertIn("FME Transformation path is empty.", errors)
        # the v4 settings mean nothing to v3
        self.assertNotIn("FME Repository", " ".join(errors))
        self.assertNotIn("FME Resource connection", " ".join(errors))
        self.assertNotIn("bare workspace name", " ".join(self._messages(app)))

    def test_v3_takes_any_upload_parameters(self):
        app = self._app(
            FMEApiVersion="v3",
            FMEWorkspaceParams=WKS_PARAMS_V3,
            FMEUploadParams="createDirectories: true",
        )
        self.assertNotIn("createDirectories", " ".join(self._messages(app)))

    def test_tmdirectives_on_v3_is_not_reported(self):
        app = self._app(
            FMEApiVersion="v3",
            FMEWorkspaceParams=(
                "{{'publishedParameters': [], 'TMDirectives': {{'rtc': false}}}}"
            ),
        )
        self.assertEqual(self._messages(app), [])

    def test_a_workspace_that_is_not_an_fmw_file_is_a_warning(self):
        app = self._app(FMEWorkspace="convert.txt")
        self.assertIn(
            "FME Workspace does not end in .fmw.", self._messages(app, "warning")
        )

    def test_a_template_that_cannot_be_rendered_is_explained(self):
        # a positional field: no value is given for it; a lone closing brace
        for template in ("{{'f': '{0}'}}", "{{'f': 'a}b'}}"):
            app = self._app(FMEWorkspaceParams=template)
            messages = " ".join(self._messages(app, "error"))
            self.assertIn("cannot be rendered", messages, template)

    def test_a_template_that_is_not_an_object_is_an_error(self):
        app = self._app(FMEWorkspaceParams="['{GET_FILE}']")
        self.assertIn(
            "FME Workspace exec parameters must be a JSON object.",
            self._messages(app, "error"),
        )

    def test_saving_reports_the_problem_count(self):
        app = self._app(FMERepository="")
        app.manage_settings_html = Mock(return_value="<html/>")
        request = Mock()
        request.form = {"title": "t"}

        app.manage_settings(request)

        self.assertIn(
            "problem(s) found",
            app.manage_settings_html.call_args[1]["manage_tabs_message"],
        )


class FMEConversionApplicationFailureFeedbackTest(BaseUnitTest):
    """A failed step is reported once, by name, without error details"""

    _make_app = FMEConversionApplicationV4Test._make_app

    # the private helpers, as seen through name mangling
    POST = "_RemoteFMEConversionApplication__post_feedback"
    FINISH = "_RemoteFMEConversionApplication__finish"

    def _call(self, app):
        with patch.object(app, self.POST) as post, patch.object(
            app, self.FINISH
        ) as finish:
            app.callApplication("workitem", None)
        return post, finish

    def _exhaust(self, workitem, step, err="HTTP: 500: secret details"):
        storage = getattr(workitem, "fme_app")[step]
        storage["retries_left"] = 0
        storage["last_error"] = err

    def test_an_exhausted_upload_posts_one_feedback_naming_the_step(self):
        app, workitem, _env = self._make_app()
        getattr(workitem, "fme_app")["upload"]["status"] = "failed"
        self._exhaust(workitem, "upload")

        post, finish = self._call(app)

        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args[0][1], "upload")
        message = post.call_args[0][2]
        self.assertIn("File upload to FME", message)
        self.assertNotIn("500", message)
        self.assertNotIn("secret", message)
        self.assertTrue(workitem.failure)
        self.assertEqual(finish.call_count, 1)

    def test_an_exhausted_upload_keeps_the_details_out_of_the_events(self):
        app, workitem, _env = self._make_app()
        getattr(workitem, "fme_app")["upload"]["status"] = "failed"
        self._exhaust(workitem, "upload")

        with patch("Products.Reportek.RemoteFMEConversionApplication.logger") as logger:
            self._call(app)

        self.assertIn("secret details", str(logger.error.call_args))
        self.assertFalse(any("secret" in e or "500" in e for e in workitem.events))

    def test_an_exhausted_workspace_execution_names_its_step(self):
        app, workitem, _env = self._make_app()
        getattr(workitem, "fme_app")["upload"]["status"] = "completed"
        getattr(workitem, "fme_app")["fmw_exec"]["status"] = "retry"
        self._exhaust(workitem, "fmw_exec")

        post, finish = self._call(app)

        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args[0][1], "fmw_exec")
        self.assertIn("FME workspace execution", post.call_args[0][2])
        self.assertNotIn("500", post.call_args[0][2])
        self.assertEqual(finish.call_count, 1)

    def test_exhausted_result_polling_names_its_step(self):
        app, workitem, _env = self._make_app()
        storage = getattr(workitem, "fme_app")
        storage["upload"]["status"] = "completed"
        storage["fmw_exec"]["status"] = "completed"
        storage["results"] = {
            1: {
                "retries_left": 0,
                "last_error": "FME Status: RUNNING",
                "next_run": DateTime(),
                "status": "retry",
            }
        }
        app.handle_cleanup = Mock()

        post, finish = self._call(app)

        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args[0][1], "results")
        self.assertIn("Retrieval of FME results", post.call_args[0][2])
        self.assertNotIn("RUNNING", post.call_args[0][2])

    def test_a_second_failure_does_not_post_another_feedback(self):
        app, workitem, _env = self._make_app()
        getattr(workitem, "fme_app")["upload"]["status"] = "failed"
        self._exhaust(workitem, "upload")

        post, _finish = self._call(app)
        self.assertEqual(post.call_count, 1)

        # e.g. a job failing in the same run
        getattr(workitem, "fme_app")["results"][2] = {
            "retries_left": 3,
            "last_error": None,
            "next_run": DateTime(),
            "status": "retry",
        }
        with patch.object(app, self.POST) as post:
            app.handle_res_zip_download = Mock(return_value=(1, "ok"))
            app.handle_job_failure("workitem", 2, "FME_FAILURE")
        self.assertEqual(post.call_count, 0)
        self.assertTrue(getattr(workitem, "fme_app")["failure_reported"])

    def test_a_failed_job_posts_a_single_feedback(self):
        app, workitem, _env = self._make_app()
        getattr(workitem, "fme_app")["results"] = {
            1: {
                "retries_left": 3,
                "last_error": None,
                "next_run": DateTime(),
                "status": "retry",
            },
            2: {
                "retries_left": 3,
                "last_error": None,
                "next_run": DateTime(),
                "status": "retry",
            },
        }
        app.handle_res_zip_download = Mock(return_value=(1, "ok"))

        with patch.object(app, self.POST) as post:
            app.handle_job_failure("workitem", 1, "FME_FAILURE")
            app.handle_job_failure("workitem", 2, "FME_FAILURE")

        self.assertEqual(post.call_count, 1)
        self.assertEqual(
            post.call_args[0][2], "Conversion failed at step: FME workspace run."
        )
        self.assertNotIn("FME_FAILURE", post.call_args[0][2])

    def test_missing_convertible_files_fail_without_retrying(self):
        app, workitem, _env = self._make_app()
        app.get_files = Mock(side_effect=ValueError("No convertible files found"))

        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post"
        ) as post:
            app.upload_to_fme("workitem")

        upload = getattr(workitem, "fme_app")["upload"]
        self.assertFalse(post.called)
        self.assertEqual(upload["status"], "failed")
        self.assertEqual(upload["retries_left"], 0)
        self.assertIn("No convertible files", upload["last_error"])

    def test_each_failed_attempt_is_logged_not_shown(self):
        app, workitem, _env = self._make_app()
        doc = Mock()
        doc.title_or_id.return_value = "file.gml"
        doc.data_file.open.return_value = BytesIO(b"gml")
        app.get_files = Mock(return_value=[doc])

        with patch("Products.Reportek.RemoteFMEConversionApplication.logger") as logger:
            with patch(
                "Products.Reportek.RemoteFMEConversionApplication.requests.post",
                return_value=Mock(status_code=503, content=b"down"),
            ):
                app.upload_to_fme("workitem")

        self.assertEqual(getattr(workitem, "fme_app")["upload"]["retries_left"], 4)
        self.assertIn("503", str(logger.warning.call_args))
        self.assertEqual(workitem.events, [])

    def test_a_new_run_removes_the_failure_feedback_of_the_previous_one(self):
        app, workitem, env = self._make_app()
        stale = Mock(fme_failure_app="fme_app")
        stale.getId.return_value = "fme_app_upload_old"
        other_app = Mock(fme_failure_app="other_app")
        other_app.getId.return_value = "other_app_upload_old"
        qa = Mock(spec=["getId"])
        qa.getId.return_value = "qa_feedback"
        env.objectValues.return_value = [stale, other_app, qa]
        app.aq_parent = env
        app._RemoteFMEConversionApplication__initialize = Mock()
        app.upload_to_fme = Mock()

        app("workitem")

        env.manage_delObjects.assert_called_once_with(["fme_app_upload_old"])

    def test_failure_feedback_is_marked_for_the_next_run(self):
        app, workitem, env = self._make_app()
        app.aq_parent = env
        env.objectIds.return_value = []
        feedback = Mock()
        env.fme_app_upload_workitem = feedback

        app._RemoteFMEConversionApplication__post_feedback(
            workitem, "upload", "Conversion failed at step: x.", failure=True
        )

        self.assertEqual(feedback.fme_failure_app, "fme_app")

    def test_unmarked_failure_feedback_from_older_runs_is_removed_too(self):
        app, workitem, env = self._make_app()

        def feedback(fb_id, title, text, **kwargs):
            fb = Mock(spec=["getId", "title", "feedbacktext"] + list(kwargs))
            fb.getId.return_value = fb_id
            fb.title = title
            fb.feedbacktext = text
            return fb

        old_upload = feedback("a", "fme_app results", "File upload failed! Aborting.")
        old_exec = feedback(
            "b", "fme_app results", "FME Workspace execution failed! Aborting."
        )
        success = feedback("c", "fme_app results", "Conversion successful. 3 files")
        other = feedback("d", "other results", "File upload failed! Aborting.")
        env.objectValues.return_value = [old_upload, old_exec, success, other]
        app.aq_parent = env
        app._RemoteFMEConversionApplication__initialize = Mock()
        app.upload_to_fme = Mock()

        app("workitem")

        env.manage_delObjects.assert_called_once_with(["a", "b"])

    def test_a_forbidden_upload_is_not_retried(self):
        app, workitem, _env = self._make_app()
        doc = Mock()
        doc.title_or_id.return_value = "file.gml"
        doc.data_file.open.return_value = BytesIO(b"gml")
        app.get_files = Mock(return_value=[doc])

        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=Mock(status_code=403, content=b"nope"),
        ):
            app.upload_to_fme("workitem")

        self.assertEqual(getattr(workitem, "fme_app")["upload"]["retries_left"], 0)

    def test_a_server_error_upload_is_still_retried(self):
        app, workitem, _env = self._make_app()
        doc = Mock()
        doc.title_or_id.return_value = "file.gml"
        doc.data_file.open.return_value = BytesIO(b"gml")
        app.get_files = Mock(return_value=[doc])

        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=Mock(status_code=503, content=b"down"),
        ):
            app.upload_to_fme("workitem")

        self.assertEqual(getattr(workitem, "fme_app")["upload"]["retries_left"], 4)

    def test_a_forbidden_workspace_execution_is_not_retried(self):
        app, workitem, _env = self._make_app()
        app.get_job_request = Mock(return_value=("https://fme.example/x", {}, "f"))

        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post",
            return_value=Mock(status_code=401, content=b"nope"),
        ):
            app.execute_workspace("workitem")

        self.assertEqual(getattr(workitem, "fme_app")["fmw_exec"]["retries_left"], 0)

    def test_a_bad_workspace_configuration_is_not_retried(self):
        app, workitem, _env = self._make_app()
        app.get_job_request = Mock(side_effect=ValueError("bad workspace params"))

        with patch(
            "Products.Reportek.RemoteFMEConversionApplication.requests.post"
        ) as post:
            app.execute_workspace("workitem")

        fmw_exec = getattr(workitem, "fme_app")["fmw_exec"]
        self.assertFalse(post.called)
        self.assertEqual(fmw_exec["retries_left"], 0)
        self.assertIn("bad workspace params", fmw_exec["last_error"])

    def test_a_failing_cleanup_does_not_stop_the_run(self):
        app, workitem, env = self._make_app()
        env.objectValues.side_effect = RuntimeError("boom")
        app.aq_parent = env
        app._RemoteFMEConversionApplication__initialize = Mock()
        app.upload_to_fme = Mock()

        app("workitem")

        self.assertTrue(app.upload_to_fme.called)

    def test_a_failed_posting_does_not_flag_the_failure_as_reported(self):
        app, workitem, _env = self._make_app()
        getattr(workitem, "fme_app")["upload"]["status"] = "failed"
        self._exhaust(workitem, "upload")

        with patch.object(app, self.POST, side_effect=RuntimeError("boom")):
            with patch.object(app, self.FINISH):
                with self.assertRaises(RuntimeError):
                    app.callApplication("workitem", None)
        self.assertFalse(getattr(workitem, "fme_app").get("failure_reported"))

        post, _finish = self._call(app)
        self.assertEqual(post.call_count, 1)

    def test_a_log_without_a_feedback_summary_is_still_attached(self):
        app, workitem, env = self._make_app()
        app.aq_parent = env
        env.objectIds.return_value = ["conversion_log_1"]
        doc = Mock(content_type="text/html")
        doc.getId.return_value = "conversion_log_1"
        doc.data_file.open.return_value.__enter__ = Mock(
            return_value=BytesIO(b"<html><body>no summary</body></html>")
        )
        doc.data_file.open.return_value.__exit__ = Mock(return_value=False)
        env.conversion_log_1 = doc
        feedback = Mock()
        feedback.feedbacktext = ""
        env.fme_app_1_workitem = feedback

        app._RemoteFMEConversionApplication__post_feedback(workitem, 1, "msg")

        env.manage_delObjects.assert_called_once_with(["conversion_log_1"])
        self.assertIn("no summary", feedback.feedbacktext)

    def test_the_summary_of_a_conversion_log_sets_the_feedback_status(self):
        app, _workitem, _env = self._make_app()
        parse = app._RemoteFMEConversionApplication__parse_log_summary

        self.assertEqual(
            parse('<span id="feedbackStatus" class="BLOCKER">Bad</span>'),
            ("BLOCKER", "Bad"),
        )
        self.assertEqual(parse("<p>nothing</p>"), (None, None))
