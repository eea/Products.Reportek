"""After an action, the user is sent back to the page they came from only if
it is on this site: each action that goes back to the Referer."""

import io
from unittest.mock import Mock, patch

from Acquisition import aq_base
from DateTime import DateTime
from ZPublisher.HTTPRequest import HTTPRequest
from ZPublisher.HTTPResponse import HTTPResponse

from .test_workflow_roles import WorkflowTestBase

EVIL = "https://evil.example/"


class RefererRedirectTest(WorkflowTestBase):
    def afterSetUp(self):
        super().afterSetUp()
        self.create_envelope()
        [self.wi] = self.env.objectValues("Workitem")

    def request(self, referer, **form):
        env = {
            "SERVER_NAME": "nohost",
            "SERVER_PORT": "80",
            "REQUEST_METHOD": "POST",
            "HTTP_REFERER": referer,
        }
        request = HTTPRequest(io.BytesIO(b""), env, HTTPResponse())
        request.processInputs()
        request.form.update(form)
        request.other["SESSION"] = Mock()
        request.other["AUTHENTICATED_USER"] = Mock(
            getUserName=Mock(return_value="manager")
        )
        return request

    def location(self, request):
        return request.RESPONSE.headers.get("location")

    def assertGoesBack(self, obj, action):
        """``action(request)`` sends an outside Referer to obj's page and an
        on-site one back to it."""
        request = self.request(EVIL)
        action(request)
        self.assertEqual(self.location(request), obj.absolute_url())
        back = obj.absolute_url() + "/page"
        request = self.request(back)
        action(request)
        self.assertEqual(self.location(request), back)

    # --- the envelope's workflow ------------------------------------------

    def test_suspend_resume_and_terminate(self):
        self.assertGoesBack(self.env, lambda r: self.env.suspendInstance(REQUEST=r))
        self.assertGoesBack(self.env, lambda r: self.env.resumeInstance(REQUEST=r))
        self.assertGoesBack(self.env, lambda r: self.env.terminateInstance(REQUEST=r))

    def test_fallin_and_end_fallin(self):
        activity = self.wi.activity_id
        self.assertGoesBack(
            self.env,
            lambda r: self.env.fallinWorkitem(self.wi.id, activity, REQUEST=r),
        )
        self.assertGoesBack(
            self.env, lambda r: self.env.endFallinWorkitem(self.wi.id, REQUEST=r)
        )

    def test_fallin_coming_from(self):
        activity = self.wi.activity_id
        request = self.request(self.env.absolute_url())
        self.env.fallinWorkitem(
            self.wi.id, activity, coming_from="////evil.example", REQUEST=request
        )
        self.assertEqual(self.location(request), self.env.absolute_url())

    def test_cancel_activity(self):
        # an automatic step (only those can be cancelled), not forwarded
        self.env.activateWorkitem(self.wi.id, "openflow_engine")
        self.wi.activity_id = "AutomaticQA"
        self.wi.wf_status = "manual"
        self.assertGoesBack(
            self.env, lambda r: self.env.cancel_activity(self.wi.id, REQUEST=r)
        )

    # --- the workflow engine and its processes -----------------------------

    def test_workflow_engine(self):
        wf = self.app.WorkflowEngine
        wf.manage_addProcess("p1", BeginEnd=1)
        wf.manage_addProcess("p2", BeginEnd=1)
        request = self.request(EVIL)
        wf.deleteProcess(proc_ids=["p1"], REQUEST=request)
        self.assertEqual(self.location(request), wf.absolute_url())
        wf._applications = dict(getattr(wf, "_applications", {}), app1={})
        self.assertGoesBack(
            wf, lambda r: wf.deleteApplication(app_ids=["app1"], REQUEST=r)
        )

    def test_process(self):
        wf = self.app.WorkflowEngine
        wf.manage_addProcess("p3", BeginEnd=1)
        process = wf.p3
        request = self.request(EVIL)
        process.addTransition("t1", "Begin", "End", REQUEST=request)
        self.assertEqual(self.location(request), process.absolute_url())
        request = self.request(process.absolute_url() + "/page")
        process.manage_delObjects(ids=["t1"], REQUEST=request)
        self.assertEqual(self.location(request), process.absolute_url() + "/page")

    # --- the language -----------------------------------------------------

    def test_language(self):
        engine = self.engine
        request = self.app.REQUEST
        request.form["chlang"] = "en"
        for referer, expected in (
            (EVIL, engine.absolute_url()),
            (engine.absolute_url() + "/page", engine.absolute_url() + "/page"),
        ):
            request.environ["HTTP_REFERER"] = referer
            with patch.object(request, "RESPONSE", HTTPResponse()):
                engine.setCookieLanguage()
                self.assertEqual(
                    request.RESPONSE.headers.get("location"), expected, referer
                )

    # --- comments ---------------------------------------------------------

    def test_comments(self):
        from Products.Reportek.Comment import CommentItem

        self.app._setObject(
            "comment", CommentItem("comment", "t", "b", "a", DateTime(), "")
        )
        comment = self.app.comment
        with patch.object(
            aq_base(comment).__class__, "checkPermissionEditComments", return_value=True
        ):
            self.assertGoesBack(comment, lambda r: comment.editFileComment(REQUEST=r))
        # deleted from the feedback that holds them
        from Products.Reportek.Feedback import ReportFeedback

        self.env._setObject("fb", ReportFeedback("fb", DateTime(), "a feedback"))
        feedback = self.env.fb
        for id in ("c1", "c2"):
            feedback._setObject(id, CommentItem(id, "t", "b", "a", DateTime(), ""))
        request = self.request(EVIL)
        feedback.deleteComment(id="c1", REQUEST=request)
        self.assertEqual(self.location(request), feedback.absolute_url())
        back = feedback.absolute_url() + "/page"
        request = self.request(back)
        feedback.deleteComment(id="c2", REQUEST=request)
        self.assertEqual(self.location(request), back)
