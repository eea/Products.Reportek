"""callApplication of the remote QA applications: what it does at each step of
the analysis, and that it always answers 1 (triggerApplication's response)."""

import unittest
from unittest.mock import Mock

from Products.Reportek.RemoteApplication import RemoteApplication
from Products.Reportek.RemoteRestQaApplication import RemoteRestQaApplication


class CallApplicationTest(unittest.TestCase):
    def call(self, cls, code, local_scripts_done=True):
        prefix = f"_{cls.__name__}__"
        app = Mock(app_name="qa")
        app._local_scripts_done.return_value = local_scripts_done
        workitem = Mock(failure=False)
        workitem.qa = {"analyze": {"code": code}, "localQA": {}, "getResult": {}}
        app.wi = workitem
        request = Mock()
        result = cls.callApplication(app, "wi", request)
        self.assertEqual(1, result)
        return (
            app,
            getattr(app, prefix + "analyzeDocuments"),
            getattr(app, prefix + "finishApplication"),
            workitem,
            request,
        )

    def test_both_applications(self):
        for cls in (RemoteApplication, RemoteRestQaApplication):
            with self.subTest(cls=cls.__name__):
                self.check(cls)

    def check(self, cls):
        # not analysed yet: analyse, then follow the jobs up (the analysis
        # adds the jobs that are followed up)
        app, analyze, finish, workitem, request = self.call(cls, 0)
        self.assertTrue(analyze.called)
        app._follow_up_jobs.assert_called_once_with(
            "wi", workitem, workitem.qa, request
        )
        self.assertFalse(finish.called)
        names = [c[0] for c in app.mock_calls]
        self.assertLess(names.index(analyze._mock_name), names.index("_follow_up_jobs"))

        # analysed: follow the jobs up
        app, analyze, finish, workitem, request = self.call(cls, 1)
        self.assertFalse(analyze.called)
        self.assertTrue(app._follow_up_jobs.called)
        self.assertFalse(finish.called)

        # the analysis failed, the local scripts are done: finish as failed
        app, analyze, finish, workitem, request = self.call(cls, -2)
        self.assertFalse(analyze.called)
        self.assertFalse(app._follow_up_jobs.called)
        finish.assert_called_once_with("wi", request)
        self.assertTrue(workitem.failure)
        request.set.assert_any_call("RemoteApplicationSucceded", 0)

        # the analysis failed, local scripts still running: follow them up
        app, analyze, finish, workitem, request = self.call(
            cls, -2, local_scripts_done=False
        )
        self.assertFalse(analyze.called)
        self.assertTrue(app._follow_up_jobs.called)
        self.assertFalse(finish.called)


class FMEUploadFormTest(unittest.TestCase):
    def test_the_form_posts_to_the_upload_method(self):
        import os
        import re

        from Products.Reportek import EnvelopeCustomDataflows as ecd

        zpt = os.path.join(
            os.path.dirname(ecd.__file__), "zpt", "envelope", "add_fmeconvfile.zpt"
        )
        with open(zpt) as f:
            action = re.search(r'<form action="([^"]+)"', f.read()).group(1)
        cls = ecd.EnvelopeCustomDataflows
        self.assertTrue(callable(getattr(cls, action, None)))
        self.assertTrue(hasattr(cls, action + "__roles__"))


class FollowUpJobsTest(unittest.TestCase):
    """_follow_up_jobs on a real application: only the remote call, the
    local scripts and the finishing step are replaced."""

    def make(self, cls, jobs, local_qa=None, job_result=None):
        app = cls("qa_app", "", "", "", "qa")
        prefix = f"_{cls.__name__}__"
        self.get_result = Mock()

        def get_result(workitem_id, job_id):
            code = job_result if job_result is not None else 1
            jobs[job_id]["code"] = code  # the real call records the outcome
            self.get_result(workitem_id, job_id)
            return {job_id: {"code": code}}

        self.finish = Mock()
        setattr(app, prefix + "getResult4XQueryServiceJob", get_result)
        setattr(app, prefix + "finishApplication", self.finish)
        app.runAutomaticLocalApps = Mock()
        self.events = []
        workitem = Mock(failure=False)
        workitem.addEvent = self.events.append
        self.workitem = workitem
        prop = {"getResult": jobs, "localQA": local_qa or {}}
        return app, workitem, prop

    def job(self, code, due=True, url="http://x/env/a.xml"):
        from DateTime import DateTime

        when = DateTime() - 1 if due else DateTime() + 1
        return {"code": code, "next_run": when, "fileURL": url}

    def test_both_applications(self):
        for cls in (RemoteApplication, RemoteRestQaApplication):
            for name in [n for n in dir(self) if n.startswith("check_")]:
                with self.subTest(cls=cls.__name__, case=name):
                    getattr(self, name)(cls)

    def check_due_job_succeeds(self, cls):
        jobs = {"7": self.job(0)}
        app, wi, prop = self.make(cls, jobs, {"a.xml": {"s1": "done"}})
        request = Mock()
        app._follow_up_jobs("wi", wi, prop, request)
        app.runAutomaticLocalApps.assert_called_once_with(wi)
        self.get_result.assert_called_once_with("wi", "7")
        self.assertEqual(
            ["qa job(s) completed: <ul><li>#7, #s1 for file a.xml</li></ul>"],
            self.events,
        )
        self.assertFalse(wi.failure)
        request.set.assert_any_call("RemoteApplicationSucceded", 1)
        request.set.assert_any_call("actor", "openflow_engine")
        self.finish.assert_called_once_with("wi", request)

    def check_failed_job_and_script(self, cls):
        jobs = {"7": self.job(-2)}
        app, wi, prop = self.make(cls, jobs, {"a.xml": {"s1": "failed"}})
        request = Mock()
        app._follow_up_jobs("wi", wi, prop, request)
        self.assertFalse(self.get_result.called)  # not due for a result
        self.assertEqual(
            ["Giving up on qa job(s): <ul><li>#s1 for file a.xml</li></ul>"],
            self.events,
        )
        self.assertTrue(wi.failure)
        request.set.assert_any_call("RemoteApplicationSucceded", 0)
        self.finish.assert_called_once_with("wi", request)

    def check_due_job_fails(self, cls):
        jobs = {"7": self.job(0)}
        app, wi, prop = self.make(cls, jobs, job_result=-2)
        request = Mock()
        app._follow_up_jobs("wi", wi, prop, request)
        self.assertEqual(
            ["Giving up on qa job(s): <ul><li>#7 for file a.xml</li></ul>"],
            self.events,
        )
        self.assertTrue(wi.failure)
        request.set.assert_any_call("RemoteApplicationSucceded", 0)
        self.finish.assert_called_once_with("wi", request)

    def check_job_not_due_waits(self, cls):
        jobs = {"7": self.job(0, due=False), "8": self.job(1)}
        app, wi, prop = self.make(cls, jobs)
        app._follow_up_jobs("wi", wi, prop, Mock())
        self.assertFalse(self.get_result.called)
        self.assertEqual([], self.events)
        self.assertFalse(self.finish.called)

    def check_no_jobs_waits(self, cls):
        app, wi, prop = self.make(cls, {}, {"a.xml": {"s1": "done"}})
        app._follow_up_jobs("wi", wi, prop, Mock())
        self.assertFalse(self.finish.called)
        self.assertEqual(
            ["qa job(s) completed: <ul><li>#s1 for file a.xml</li></ul>"],
            self.events,
        )

    def check_without_request(self, cls):
        jobs = {"7": self.job(1)}
        app, wi, prop = self.make(cls, jobs)
        app._follow_up_jobs("wi", wi, prop, None)
        self.finish.assert_called_once_with("wi", None)

    def check_two_jobs_for_one_file(self, cls):
        jobs = {"7": self.job(0), "8": self.job(0)}
        app, wi, prop = self.make(cls, jobs, {"a.xml": {}})
        app._follow_up_jobs("wi", wi, prop, Mock())
        self.assertEqual(
            ["qa job(s) completed: <ul><li>#7, #8 for file a.xml</li></ul>"],
            self.events,
        )
        self.assertTrue(self.finish.called)

    def check_result_still_pending(self, cls):
        jobs = {"7": self.job(0)}
        app, wi, prop = self.make(cls, jobs, job_result=0)
        request = Mock()
        app._follow_up_jobs("wi", wi, prop, request)
        self.assertEqual([], self.events)
        self.assertFalse(request.set.called)
        self.assertFalse(self.finish.called)
        self.assertFalse(wi.failure)

    def check_both_events_in_order(self, cls):
        jobs = {"7": self.job(0)}
        local = {"b.xml": {"s1": "failed", "s2": "done", "s3": "failed"}}
        app, wi, prop = self.make(cls, jobs, local)
        request = Mock()
        app._follow_up_jobs("wi", wi, prop, request)
        self.assertEqual(
            [
                (
                    "qa job(s) completed: <ul><li>#7 for file a.xml</li>"
                    "<li>#s2 for file b.xml</li></ul>"
                ),
                "Giving up on qa job(s): <ul><li>#s1, #s3 for file b.xml</li></ul>",
            ],
            self.events,
        )
        self.assertTrue(wi.failure)

    def check_failed_job_and_script_on_one_file(self, cls):
        jobs = {"7": self.job(0)}
        app, wi, prop = self.make(cls, jobs, {"a.xml": {"s1": "failed"}}, -2)
        app._follow_up_jobs("wi", wi, prop, Mock())
        self.assertEqual(
            ["Giving up on qa job(s): <ul><li>#7, #s1 for file a.xml</li></ul>"],
            self.events,
        )

    def check_failed_before_with_nothing_to_log(self, cls):
        # failed on an earlier run: the step finishes as failed, no new events
        jobs = {"7": self.job(-2), "8": self.job(1)}
        app, wi, prop = self.make(cls, jobs)
        request = Mock()
        app._follow_up_jobs("wi", wi, prop, request)
        self.assertEqual([], self.events)
        self.assertFalse(wi.failure)
        request.set.assert_any_call("RemoteApplicationSucceded", 0)
        self.finish.assert_called_once_with("wi", request)

    def check_failed_and_pending_waits(self, cls):
        jobs = {"7": self.job(-2), "8": self.job(0, due=False)}
        app, wi, prop = self.make(cls, jobs)
        app._follow_up_jobs("wi", wi, prop, Mock())
        self.assertFalse(self.finish.called)
