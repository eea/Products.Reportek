import requests
from requests.exceptions import ConnectionError
from bs4 import BeautifulSoup as bs
from OFS.SimpleItem import SimpleItem
from ZPublisher import zpublish
from Products.Reportek import zip_content
from Products.Reportek.exceptions import LocalConversionException
from ZODB.POSException import ConflictError
from Products.Reportek.constants import CONTENT_TYPE_HTML, FEEDBACKTEXT_LIMIT

try:
    from cBytesIO import BytesIO
except ImportError:
    try:
        from BytesIO import BytesIO
    except ImportError:
        from io import BytesIO


class BaseRemoteApplication(SimpleItem):
    # the QA jobs of a workitem, as callApplication follows them up

    @staticmethod
    def _add_local_qa_results(local_qa, files_success, files_failed):
        """Adds the local scripts, as "#script", to the succeeded and failed
        {file name: "#job, #script"} dicts."""
        for filename, scripts in local_qa.items():
            success = ", ".join(
                "#" + script for script, status in scripts.items() if status == "done"
            )
            fail = ", ".join(
                "#" + script for script, status in scripts.items() if status != "done"
            )
            if success:
                if filename in files_success:
                    success = ", " + success
                files_success[filename] = files_success.get(filename, "") + success
            if fail:
                if filename in files_failed:
                    fail = ", " + fail
                files_failed[filename] = files_failed.get(filename, "") + fail

    @staticmethod
    def _jobs_list(files):
        """The HTML list items of a {file name: "#job, #script"} dict."""
        return "".join(
            f"<li>{jobs} for file {filename}</li>" for filename, jobs in files.items()
        )

    @staticmethod
    def _jobs_state(jobs):
        """(complete, failed) as 1 or 0: complete when there are jobs and all
        have a result or have failed for good, failed when any did."""
        complete = 1 if jobs else 0
        failed = 0
        for job in jobs.values():
            if job["code"] == -2:
                failed = 1
            elif job["code"] != 1:
                complete = 0
        return complete, failed

    def ensure_text(self, value, encoding="utf-8"):
        """Return text for values received from remote services."""
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, bytes):
            for enc in (encoding, "utf-8-sig", "utf-8", "cp1252", "latin-1"):
                try:
                    return value.decode(enc)
                except UnicodeDecodeError:
                    pass
            return value.decode(encoding, "replace")
        return str(value)

    def ensure_bytes(self, value, encoding="utf-8"):
        """Return bytes for attachment/blob writes."""
        if value is None:
            return b""
        if isinstance(value, bytes):
            return value
        if isinstance(value, str):
            return value.encode(encoding)
        return str(value).encode(encoding)

    def normalize_content_type(self, content_type, default=CONTENT_TYPE_HTML):
        content_type = self.ensure_text(content_type).strip()
        return content_type or default

    @zpublish(False)
    def store_feedback_content(
        self,
        feedback_ob,
        content,
        content_type=CONTENT_TYPE_HTML,
        filename="qa-output",
        limit=None,
    ):
        """Store remote QA output safely.

        Inline feedback text is always stored as ``str``. Large feedback is
        stored as bytes in an attachment, preserving previous behaviour.
        """
        if limit is None:
            limit = FEEDBACKTEXT_LIMIT

        content_type = self.normalize_content_type(content_type)
        raw = self.ensure_bytes(content)

        if len(raw) > limit:
            text = self.ensure_text(raw[:8192])
            file_h = BytesIO(raw)
            file_h.filename = filename
            if hasattr(feedback_ob, "_getOb"):
                feedback_attach = feedback_ob._getOb(filename, None)
            else:
                feedback_attach = feedback_ob.unrestrictedTraverse(filename, None)
            if feedback_attach is not None:
                feedback_ob.manage_uploadAttFeedback(filename, file_h)
            else:
                feedback_ob.manage_uploadFeedback(file_h, filename=filename)
            if hasattr(feedback_ob, "_getOb"):
                feedback_attach = feedback_ob._getOb(filename)
            else:
                feedback_attach = feedback_ob.unrestrictedTraverse(filename)
            feedback_attach.data_file.content_type = content_type
            feedback_ob.feedbacktext = (
                "Feedback too large for inline display; "
                '<a href="{}/view">see attachment</a>.'.format(filename)
            )
            feedback_ob.content_type = CONTENT_TYPE_HTML
        else:
            text = self.ensure_text(content)
            feedback_ob.feedbacktext = text
            feedback_ob.content_type = content_type

        return text

    @property
    def wf_state_type(self):
        return getattr(self, "_wf_state_type", "forwarding")

    @wf_state_type.setter
    def wf_state_type(self, value):
        self._wf_state_type = value

    def extract_metadata(self, fb=None, string_content=None):
        fb_status = "UNKNOWN"
        fb_message = "N/A"
        f = getattr(fb, "feedbacktext", string_content)
        if f:
            f = self.ensure_text(f)
            soup = bs(f, features="html.parser")
            log_sum = soup.find("span", attrs={"id": "feedbackStatus"})
            if log_sum:
                fb_status = log_sum.get("class", ["UNKNOWN"])
                if isinstance(fb_status, list):
                    fb_status = fb_status[0] if fb_status else "UNKNOWN"
                fb_message = log_sum.text
        return fb_status, fb_message

    def add_zip_feedback(
        self, archive, fb, files, wk, l_file_id, l_ret, job_id, restricted=False
    ):
        """"""
        envelope = self.aq_parent
        feedback_id = "{0}_{1}_{2}".format(self.app_name, fb, job_id)
        if l_file_id == "xml":
            l_filename = " result for: "
        else:
            l_filename = " result for file %s: " % l_file_id
        fb_title = "".join([self.app_name, l_filename, l_ret["SCRIPT_TITLE"]])
        envelope.manage_addFeedback(
            id=feedback_id,
            title=fb_title,
            activity_id=wk.activity_id,
            automatic=1,
            document_id=l_file_id,
            restricted=restricted,
        )
        feedback_ob = envelope[feedback_id]
        for f in files:
            archive.setcurrentfile(f)
            f_name = envelope.cook_file_id(f)
            if not f_name:
                continue
            if f_name.endswith(".html"):
                self._html_feedback_text(feedback_ob, archive.read(), wk)
            else:
                feedback_ob.manage_uploadFeedback(archive, filename=f_name)

    def _html_feedback_text(self, feedback_ob, content, wk):
        """Store the HTML result as the feedback text, with the status and
        message it gives; a blocker or a failure marks the workitem."""
        preview = self.store_feedback_content(
            feedback_ob,
            content,
            CONTENT_TYPE_HTML,
            limit=FEEDBACKTEXT_LIMIT,
        )
        fb_status, fb_message = self.extract_metadata(string_content=preview)
        feedback_ob.feedback_status = fb_status
        if fb_status == "BLOCKER":
            wk.blocker = True
        if fb_status == "FAILED":
            wk.failure = True
        feedback_ob.message = fb_message

    def add_html_feedback(
        self, rfile, fb, wk, l_file_id, l_ret, job_id, restricted=False
    ):
        """"""
        envelope = self.aq_parent
        feedback_id = "{0}_{1}_{2}".format(self.app_name, fb, job_id)
        if l_file_id == "xml":
            l_filename = " result for: "
        else:
            l_filename = " result for file %s: " % l_file_id
        fb_title = "".join([self.app_name, l_filename, l_ret["SCRIPT_TITLE"]])
        envelope.manage_addFeedback(
            id=feedback_id,
            title=fb_title,
            activity_id=wk.activity_id,
            automatic=1,
            document_id=l_file_id,
            restricted=restricted,
        )
        feedback_ob = envelope[feedback_id]
        content_type = l_ret.get("feedbackContentType")
        content_type = content_type if content_type else CONTENT_TYPE_HTML

        content = rfile.read()
        self.store_feedback_content(
            feedback_ob,
            content,
            content_type,
            limit=FEEDBACKTEXT_LIMIT,
        )

        fb_status = l_ret.get("feedbackStatus")
        fb_status = fb_status if fb_status else "UNKNOWN"
        feedback_ob.feedback_status = fb_status
        if feedback_ob.feedback_status == "BLOCKER":
            wk.blocker = True
        if feedback_ob.feedback_status == "FAILED":
            wk.failure = True
        feedback_ob.message = l_ret.get("feedbackMessage")

    def handle_remote_file(
        self, url, l_file_id, workitem_id, l_ret, job_id, restricted=False
    ):
        """"""
        wk = getattr(self, workitem_id)
        result = {}
        try:
            r = requests.get(
                url,
                allow_redirects=True,
                headers={"Authorization": self.token},
                verify=True,
            )
            result["status_code"] = r.status_code
            result["url"] = url
            ctype = l_ret.get("feedbackContentType", r.headers.get("Content-Type", ""))
            ctype = ctype if ctype else CONTENT_TYPE_HTML
            result["content_type"] = ctype
            result["content_lenght"] = len(r.content)

            if r.status_code == requests.codes.ok:
                from contextlib import closing

                file_h = BytesIO(r.content)
                if result["content_type"] == "application/zip":
                    with closing(r), zip_content.ZZipFile(file_h) as archive:
                        self.add_zip_feedback(
                            archive,
                            "",
                            archive.namelist(),
                            wk,
                            l_file_id,
                            l_ret,
                            job_id,
                            restricted=restricted,
                        )
                elif CONTENT_TYPE_HTML in result["content_type"]:
                    with closing(r), file_h as rfile:
                        self.add_html_feedback(
                            rfile,
                            "",
                            wk,
                            l_file_id,
                            l_ret,
                            job_id,
                            restricted=restricted,
                        )

            else:
                result["content"] = r.content
                wk.addEvent(
                    "Error while downloading results for job #{} from {}. "
                    "Got {} status.".format(job_id, url, r.status_code)
                )
                wk.failure = True
        except ConflictError as err:
            # we need to raise this so that it can be retried
            wk.addEvent(
                "Error while saving results for job #{}, retrieved from {}. "
                "It will be retried automatically in a few minutes".format(job_id, url)
            )
            raise err
        except (LocalConversionException, ConnectionError) as err:
            # we need to raise this so that it can be retried
            wk.addEvent(
                "Error while downloading results for job #{} from {}. "
                "It will be retried automatically in a few minutes".format(job_id, url)
            )
            raise err
        except Exception as e:
            result["content"] = str(e)
            wk.addEvent(
                "Error while downloading results for job #{} from {}. "
                "Got {} error.".format(job_id, url, str(e))
            )
            wk.failure = True

        return result
