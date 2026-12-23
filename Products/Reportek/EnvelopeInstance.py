# The contents of this file are subject to the Mozilla Public
# License Version 1.1 (the "License"); you may not use this file
# except in compliance with the License. You may obtain a copy of
# the License at http://www.mozilla.org/MPL/
#
# Software distributed under the License is distributed on an "AS
# IS" basis, WITHOUT WARRANTY OF ANY KIND, either express or
# implied. See the License for the specific language governing
# rights and limitations under the License.
#
# The Original Code is Reportek version 1.0.
#
# The Initial Developer of the Original Code is European Environment
# Agency (EEA).  Portions created by Finsiel are
# Copyright (C) European Environment Agency.  All
# Rights Reserved.
#
# Contributor(s):
# Soren Roug, EEA
# Miruna Badescu, Finsiel Romania


"""EnvelopeInstance class

This class is part of the workflow system

"""

import json
import logging
from functools import reduce
from time import time

import plone.protect.interfaces

# Zope imports
from AccessControl import ClassSecurityInfo, Unauthorized, getSecurityManager
from AccessControl.class_init import InitializeClass
from Acquisition import aq_base, aq_inner, aq_parent
from ZPublisher import zpublish
from DateTime import DateTime
from OFS.Folder import Folder
from zope.globalrequest import getRequest
from zope.interface import alsoProvides
from zExceptions import BadRequest
from ZPublisher.BaseRequest import BaseRequest

from Products.PageTemplates.PageTemplateFile import PageTemplateFile
from Products.Reportek.CatalogAware import CatalogAware
from Products.Reportek.constants import (
    CONTENT_TYPE_JSON,
    DEFAULT_CATALOG,
    ENGINE_ID,
    METATYPE_ACTIVITY,
    METATYPE_TRANSITION,
    METATYPE_WORKITEM,
    WORKFLOW_ROLE_CHECK_ENFORCE,
    WORKFLOW_ROLE_CHECK_OFF,
)
from Products.Reportek.exceptions import ApplicationException

# Product specific imports
from Products.Reportek.expression import expr_namespace
from Products.Reportek.rabbitmq import queue_msg
from Products.Reportek.RemoteRabbitMQQAApplication import (
    RemoteRabbitMQQAApplication,
)
from Products.Reportek.RepUtils import (
    getToolByName,
    refuse_when_frozen,
    safe_redirect_url,
    service_url,
)
from Products.Reportek.workitem import workitem
from Products.Reportek.permissions import (
    add_envelopes,
    change_envelopes,
    manage_openflow,
    use_openflow,
)

RMQ_MESSAGE_FORMAT = "{}|{}"  # the message of the queue: url|frequency

try:
    # do you have CMF?
    # if so use its Expression class
    from Products.CMFCore.Expression import Expression
except ImportError:
    # I guess you have no CMF...
    # here's a what you need:
    from .expression import Expression
logger = logging.getLogger("Reportek")

# request.other key: the published call that _requested_directly already
# answered for, so that an inner call of the same method is not taken for it
_DIRECT_CALL_KEY = "_reportek_direct_call"
# the verdict of the workflow audit log for managers
ALLOWED_MANAGER = "allowed (manager)"


def _role_verdict(
    is_manager,
    roles,
    step_roles,
    workitem,
    username,
    managers_only=False,
    assignee_may=False,
    assignee_only=False,
):
    """The verdict of EnvelopeInstance._check_workitem_roles, as logged: it
    starts with "allowed" or with "refused"."""
    actor = workitem.actor if workitem is not None else None
    if is_manager:
        return ALLOWED_MANAGER
    if managers_only:
        return "refused (managers only)"
    if assignee_may and actor and actor == username:
        return "allowed (assigned to them)"
    if not step_roles:
        verdict = "allowed (step without roles)"
    elif roles & step_roles:
        verdict = "allowed"
    else:
        verdict = "refused"
    if assignee_only and verdict != "refused" and actor and actor != username:
        return "refused (assigned to another user)"
    return verdict


class EnvelopeInstance(CatalogAware, Folder, object):
    """The Envelope class subclasses from EnvelopeInstance which implements
    the workflow operations
    Each envelope follows a certain workflow process established at
    creation time.
    """

    security = ClassSecurityInfo()

    manage_options = (
        {"label": "History", "action": "history_section"},
        {"label": "Workflow", "action": "manage_history_html"},
    )

    def __init__(self, process, priority=0):
        """constructor"""
        self.creation_time = DateTime()
        self.priority = priority
        self.process_path = process.absolute_url(1)
        self.begin_activity_id = process.begin
        self.status = "initiated"  # initiated,running,active,complete,...
        self.old_status = ""  # Used to remeber the status after a suspension
        # logging structure
        # each event has the form {'start':xxx, 'end':yyy,
        #                           'comment':zzz, 'actor':aaa}
        # 'start' and 'end' are time in msec, 'actor' and 'comment' are string
        self.initiation_log = []  # 1 log
        self.running_log = []
        self.activation_log = []
        self.completion_log = []  # 1 log
        # statistic data in msec
        self.initiation_time = 0
        self.running_time = 0
        self.active_time = 0
        # log initialization
        self.initiation_log.append(
            {"start": time(), "end": None, "comment": "creation", "actor": ""}
        )

    # History of the envelope for administrators
    security.declareProtected(manage_openflow, "manage_history_html")
    manage_history_html = PageTemplateFile("zpt/envelope/manage_history", globals())

    security.declareProtected(manage_openflow, "chooseFallin")
    chooseFallin = PageTemplateFile("zpt/envelope/choose_fallin", globals())

    security.declarePublic("activity_operations")
    activity_operations = PageTemplateFile("zpt/envelope/operations", globals())

    @zpublish(False)
    def getWorkflowTabs(self, REQUEST):
        """Returns the tuple:
        (tabs available for the current user with respect to the active
         workitems, the selected tab)
        """
        l_return = []
        for w in self.getWorkitemsActiveForMe(REQUEST):
            l_application_url = self.getApplicationUrl(w.id)
            if l_application_url:
                l_return.append(
                    [
                        w.id,
                        l_application_url,
                        self.unrestrictedTraverse(l_application_url).title_or_id(),
                    ]
                )
        return l_return

    ###########################################
    #   Methods to get the environment objects
    ###########################################

    @zpublish(False)
    def getOpenFlowEngine(self):
        """Returns the Collection object, parent of the process"""
        process = self.unrestrictedTraverse(self.process_path, None)
        if process:
            return process.aq_parent

    @zpublish(False)
    def getActivity(self, workitem_id):
        """Returns the activity of a workitem"""
        workitem = getattr(self, workitem_id)
        activity_id = workitem.activity_id
        process = self.unrestrictedTraverse(self.process_path, None)
        return getattr(process, activity_id, None)

    security.declareProtected(use_openflow, "getApplicationUrl")

    def getApplicationUrl(self, workitem_id):
        """Return application definition URL relative to instance and
        workitem
        """
        activity = self.getActivity(workitem_id)
        if activity:
            return activity.mapped_application_details()["path"]

    @zpublish(False)
    def getEnvironment(self, workitem_id):
        """Returns the engine, the workitem object, the current process and
        activity
        """
        workitem = getattr(self, workitem_id)
        activity_id = workitem.activity_id
        wfengine = self.getOpenFlowEngine()
        process = getattr(wfengine, self.process_path.split("/")[-1], None)
        activity = getattr(process, activity_id, None)
        return wfengine, workitem, process, activity

    @zpublish(False)
    def getInstanceProcessId(self):
        """Returns the process id from its path"""
        return self.process_path.split("/")[-1]

    @zpublish(False)
    def getProcess(self):
        """Returns the process as an object"""
        return self.unrestrictedTraverse(self.process_path, None)

    security.declareProtected("View management screens", "setProcess")

    def setProcess(self, process_path):
        """Returns the process as an object
        It's something only Managers can do, and only after verifying
        the compatibility between the two processes
        """
        self.process_path = process_path
        self._p_changed = 1

    ###########################################
    #   Workitems
    ###########################################

    def addWorkitem(self, activity_id, blocked, push_roles=[], pull_roles=[]):
        w_id = str(len(self.objectValues(METATYPE_WORKITEM)))
        w = workitem(
            w_id,
            self.id,
            activity_id,
            blocked,
            push_roles=push_roles,
            pull_roles=pull_roles,
        )
        self._setObject(str(w.id), w)
        w.addEvent("creation")
        self._invalidate_qa_cache()
        return w

    def _invalidate_qa_cache(self):
        """Clear per-request caches for workitems and feedbacks so that
        get_qa_workitems, get_qa_feedbacks, and getListOfWorkitems
        return fresh data after modifications."""
        try:
            request = getattr(self, "REQUEST", None)
            if not isinstance(request, BaseRequest):
                return
            url_path = self.absolute_url_path()
            for prefix in (
                "_get_qa_workitems_",
                "_get_qa_feedbacks_",
                "_getListOfWorkitems_",
            ):
                key = prefix + url_path
                request.other.pop(key, None)
        except AttributeError:
            pass

    def getJoiningWorkitem(self, activity_id):
        w_list = (
            wk
            for wk in self.getListOfWorkitems(status="blocked")
            if wk.process_path == self.process_path and wk.activity_id == activity_id
        )
        # Return the first element from the generator or None
        return next(w_list, None)

    @zpublish(False)
    def setStatus(self, status, comment="", actor=""):
        """ """
        old_status = self.status
        new_status = status
        now = time()

        if old_status == "initiated":
            self.initiation_log[-1]["end"] = now
            self.initiation_time += now - self.initiation_log[-1]["start"]
            if new_status == "running":
                self.running_log.append(
                    {
                        "start": now,
                        "end": None,
                        "comment": comment,
                        "actor": actor,
                    }
                )

        if old_status == "running":
            self.running_log[-1]["end"] = now
            self.running_time += now - self.running_log[-1]["start"]
            if new_status == "active":
                self.activation_log.append(
                    {
                        "start": now,
                        "end": None,
                        "comment": comment,
                        "actor": actor,
                    }
                )
            if new_status == "complete":
                self.completion_log.append(
                    {
                        "start": now,
                        "end": None,
                        "comment": comment,
                        "actor": actor,
                    }
                )

        if old_status == "active":
            self.activation_log[-1]["end"] = now
            self.active_time += now - self.activation_log[-1]["start"]
            if new_status == "running":
                self.running_log.append(
                    {
                        "start": now,
                        "end": None,
                        "comment": comment,
                        "actor": actor,
                    }
                )

        self.status = status
        self.reindexObject()

    security.declareProtected("View", "is_active_for_me")

    def is_active_for_me(self, REQUEST=None):
        """returns >0 if there is an active workitem for that person"""
        actor = REQUEST.AUTHENTICATED_USER.getUserName() if REQUEST else ""
        for item in self.getActiveWorkitems():
            if item.actor in (actor, ""):
                return True
        return False

    security.declareProtected(use_openflow, "getActiveWorkitems")

    def getActiveWorkitems(self):
        """returns all active workitems"""
        return self.getListOfWorkitems(status="active")

    security.declareProtected("View", "getListOfWorkitems")

    def getListOfWorkitems(self, status=None):
        """Returns all workitems given a list of statuses
        If the status is not provided, all workitems are returned.

        The full workitem list (status=None) is cached on the REQUEST
        for the duration of a single request. Filtered results are not
        cached because workitem status can change during workflow
        transitions within the same request.
        """
        try:
            request = getattr(self, "REQUEST", None)
            if isinstance(request, BaseRequest):
                cache_key = "_getListOfWorkitems_{}".format(self.absolute_url_path())
                cached = request.get(cache_key)
                if cached is not None:
                    workitems = cached
                else:
                    workitems = self.objectValues(METATYPE_WORKITEM)
                    request.set(cache_key, workitems)
            else:
                workitems = self.objectValues(METATYPE_WORKITEM)
        except AttributeError:
            workitems = self.objectValues(METATYPE_WORKITEM)

        if status is None:
            return workitems

        statuses = set(status) if isinstance(status, list) else set([status])
        return [x for x in workitems if x.status in statuses]

    def setPriority(self, value):
        self.priority = value
        self.reindexObject()

    def isActiveOrRunning(self):
        return self.status in ("active", "running")

    security.declareProtected(manage_openflow, "suspendInstance")

    def suspendInstance(self, REQUEST=None):
        """suspend a specified instance"""
        if self.isActiveOrRunning() or self.status == "initiated":
            if REQUEST:
                actor = REQUEST.AUTHENTICATED_USER.getUserName()
            else:
                actor = ""
            self.old_status = self.status
            self.setStatus(status="suspended", actor=actor)
        if REQUEST:
            if "DestinationURL" in REQUEST:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST["DestinationURL"], self)
                )
            else:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
                )

    security.declareProtected(manage_openflow, "resumeInstance")

    def resumeInstance(self, REQUEST=None):
        """resume a specified instance"""
        if self.status == "suspended":
            if REQUEST:
                actor = REQUEST.AUTHENTICATED_USER.getUserName()
            else:
                actor = ""
            self.setStatus(status=self.old_status, actor=actor)
            self.old_status = ""
        if REQUEST:
            if "DestinationURL" in REQUEST:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST["DestinationURL"], self)
                )
            else:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
                )

    security.declareProtected(manage_openflow, "handle_wk_response")

    def handle_wk_response(self, workitem):
        # Handle responses for wk actions
        data = {
            "workitem": {
                "id": workitem.getId(),
                "activityId": workitem.activity_id,
                "activeTime": workitem.active_time,
                "url": workitem.absolute_url(),
                "actor": workitem.actor,
                "status": workitem.status,
            }
        }
        if getattr(self, "REQUEST"):
            if self.REQUEST.environ.get("HTTP_ACCEPT") == CONTENT_TYPE_JSON:
                self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
                return json.dumps(data, indent=4)
            if "DestinationURL" in self.REQUEST:
                self.REQUEST.RESPONSE.redirect(
                    safe_redirect_url(self.REQUEST["DestinationURL"], self)
                )
            else:
                self.REQUEST.RESPONSE.redirect(
                    safe_redirect_url(self.REQUEST.get("HTTP_REFERER", ""), self)
                )
        return json.dumps(data, indent=4)

    security.declareProtected(manage_openflow, "terminateInstance")

    def terminateInstance(self, REQUEST=None):
        """terminate a specified instance"""
        if self.status != "complete":
            if REQUEST:
                actor = REQUEST.AUTHENTICATED_USER.getUserName()
            else:
                actor = ""
            self.setStatus(status="terminated", actor=actor)
        if REQUEST:
            if "DestinationURL" in REQUEST:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST["DestinationURL"], self)
                )
            else:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
                )

    security.declareProtected(use_openflow, "startInstance")

    @refuse_when_frozen
    def startInstance(self, REQUEST=None):
        """Starts the flowing of the process instance inside the process
        definition
        """
        if self._requested_directly(REQUEST, "startInstance"):
            self._check_workitem_roles(None, "start instance", managers_only=True)
        if REQUEST:
            actor = REQUEST.AUTHENTICATED_USER.getUserName()
        else:
            actor = ""
        self.setStatus(status="running", actor=actor)
        activity_id = self.begin_activity_id
        engine = self.getOpenFlowEngine()
        push_roles = engine.getPushRoles(self.getInstanceProcessId(), activity_id)
        pull_roles = engine.getPullRoles(self.getInstanceProcessId(), activity_id)
        w = self.addWorkitem(activity_id, 0, push_roles, pull_roles)
        self.manageWorkitemCreation(w.id)
        if REQUEST and "DestinationURL" in REQUEST:
            REQUEST.RESPONSE.redirect(
                safe_redirect_url(REQUEST["DestinationURL"], self)
            )

    def linkWorkitems(self, workitem_from_id, workitem_to_id_list):
        workitem_from = getattr(self, workitem_from_id)
        workitem_from.addTo(workitem_to_id_list)
        for w_id in workitem_to_id_list:
            w = getattr(self, w_id)
            w.addFrom(workitem_from_id)
            w.setGraphLevel(workitem_from.graph_level + 1)
        self._invalidate_qa_cache()

    security.declareProtected(use_openflow, "assignWorkitem")

    @refuse_when_frozen
    def assignWorkitem(self, workitem_id, actor, REQUEST=None):
        """Assign the specified workitem of the specified instance to the
        specified actor (string)
        """
        workitem = getattr(self, workitem_id)
        if self._requested_directly(REQUEST, "assignWorkitem"):
            self._check_workitem_roles(workitem, "assign", managers_only=True)
        activity = self.getActivity(workitem_id)
        user_is_ok = (
            REQUEST is None
            or [
                r
                for r in REQUEST.AUTHENTICATED_USER.getRoles()
                if r in workitem.push_roles
            ]
            or (
                [
                    r
                    for r in REQUEST.AUTHENTICATED_USER.getRoles()
                    if r in workitem.pull_roles
                ]
                and activity.isSelfAssignable()
            )
        )
        workitem_is_ok = (
            self.isActiveOrRunning()
            and not workitem.status == "completed"
            and workitem.actor == ""
        )
        if user_is_ok and workitem_is_ok:
            workitem.assignTo(actor)
        return self.handle_wk_response(workitem)

    security.declareProtected(use_openflow, "unassignWorkitem")

    @refuse_when_frozen
    def unassignWorkitem(self, workitem_id, REQUEST=None):
        """Unassign the specified workitem"""
        workitem = getattr(self, str(workitem_id))
        if self._requested_directly(REQUEST, "unassignWorkitem"):
            self._check_workitem_roles(workitem, "unassign", managers_only=True)
        if self.isActiveOrRunning() and workitem.status != "completed":
            getattr(self, workitem_id).assignTo("")
        return self.handle_wk_response(workitem)

    def _requested_directly(self, REQUEST, name):
        """Whether the method ``name`` of this envelope is what the request
        published, as when a user follows a link, posts a form or calls the
        API; not when code (an application, a remote service) calls it.

        Only the publisher's own call counts, and it is the first to ask:
        the methods ask before doing anything. When that call goes on to call
        the same method of this envelope again, for the next step (completing
        a step runs a dummy or an automatic step, which is completed in
        turn), the inner call is the engine acting, not the user. So a method
        asks once, at its start, and keeps the answer: asking again in the
        same call answers False."""
        if REQUEST is None:
            REQUEST = getattr(self, "REQUEST", None)
        if REQUEST is None or not hasattr(REQUEST, "get"):
            return False
        published = REQUEST.get("PUBLISHED")
        if getattr(published, "__name__", None) != name or aq_base(
            getattr(published, "__self__", None)
        ) is not aq_base(self):
            return False
        other = getattr(REQUEST, "other", None)
        if other is None:
            return True
        if other.get(_DIRECT_CALL_KEY) is published:
            return False
        other[_DIRECT_CALL_KEY] = published
        return True

    def _in_published_request(self):
        """Whether the code runs for a request that the publisher serves (a
        user, an application or a service calling a URL), not in a script."""
        request = getattr(self, "REQUEST", None)
        if not isinstance(request, BaseRequest):
            # reached without the request in the acquisition chain
            request = getRequest()
        if not isinstance(request, BaseRequest):
            return False
        return request.get("PUBLISHED") is not None

    def _is_qa_service_account(self):
        """Whether the user is one of ReportekEngine.qa_service_accounts."""
        engine = getattr(self, ENGINE_ID, None)
        accounts = set(getattr(engine, "qa_service_accounts", ()) or ())
        user = getSecurityManager().getUser()
        return bool(accounts & {user.getId(), user.getUserName()})

    def _is_manual_step(self, workitem_id):
        """Whether the workitem's activity is one a user works on: standard,
        started by hand, not a subflow."""
        activity = self.getActivity(workitem_id)
        return (
            activity is not None
            and activity.kind == "standard"
            and not activity.start_mode
            and not activity.isSubflow()
        )

    def _check_step_kind(self, workitem, action, expected, is_expected):
        """For an action published directly that only makes sense on one kind
        of step (a dummy one, an automatic one): refuse it on other steps,
        managers apart. Logs or refuses as ReportekEngine.workflow_role_check
        says."""
        engine = getattr(self, ENGINE_ID, None)
        mode = getattr(engine, "workflow_role_check", WORKFLOW_ROLE_CHECK_ENFORCE)
        if mode == WORKFLOW_ROLE_CHECK_OFF or is_expected:
            return
        security_manager = getSecurityManager()
        user = security_manager.getUser()
        if "Manager" in user.getRolesInContext(self) or (
            security_manager.checkPermission(manage_openflow, self)
        ):
            return
        logger.warning(
            "Workflow step check (%s): refused (not %s) %s on %s workitem %s "
            "(%s) by %s",
            mode,
            expected,
            action,
            self.absolute_url(1),
            workitem.getId(),
            workitem.activity_id,
            user.getUserName(),
        )
        if mode == WORKFLOW_ROLE_CHECK_ENFORCE:
            raise Unauthorized("This step is not %s." % expected)

    def _manages_workflow(self):
        """Whether the user is a manager or manages the workflow here."""
        security_manager = getSecurityManager()
        return "Manager" in security_manager.getUser().getRolesInContext(self) or bool(
            security_manager.checkPermission(manage_openflow, self)
        )

    def _current_user_name(self):
        return getSecurityManager().getUser().getUserName()

    def _step_roles(self, workitem):
        """The roles that may work on the workitem's activity, as the workflow
        engine is configured now (what the envelope's operations offer), not
        the copy the workitem took when it was created."""
        openflow = self.getOpenFlowEngine()
        if workitem is None or openflow is None:
            return set()
        process_id = self.getInstanceProcessId()
        return set(openflow.getPullRoles(process_id, workitem.activity_id)) | set(
            openflow.getPushRoles(process_id, workitem.activity_id)
        )

    def _check_workitem_roles(
        self,
        workitem,
        action,
        actor_given=False,
        managers_only=False,
        assignee_may=False,
        assignee_only=False,
    ):
        """For a user acting on the workflow directly: whether they hold one
        of the pull or push roles of the workitem's activity here, or for the
        administrative actions (``managers_only``) whether they manage the
        workflow; managers always may. With ``assignee_may`` the user the
        workitem is assigned to may too, as the envelope's operations offer
        it to them. With ``assignee_only`` a workitem assigned to another
        user is refused, as the envelope's operations offer it only to the
        user it is assigned to. Depending on ReportekEngine.workflow_role_check
        it does nothing, logs, or also refuses."""
        engine = getattr(self, ENGINE_ID, None)
        mode = getattr(engine, "workflow_role_check", WORKFLOW_ROLE_CHECK_ENFORCE)
        if mode == WORKFLOW_ROLE_CHECK_OFF:
            return
        security_manager = getSecurityManager()
        user = security_manager.getUser()
        roles = set(user.getRolesInContext(self))
        step_roles = self._step_roles(workitem)
        is_manager = "Manager" in roles or security_manager.checkPermission(
            manage_openflow, self
        )
        verdict = _role_verdict(
            is_manager,
            roles,
            step_roles,
            workitem,
            user.getUserName(),
            managers_only=managers_only,
            assignee_may=assignee_may,
            assignee_only=assignee_only,
        )
        refused = verdict.startswith("refused")
        logger.log(
            logging.WARNING if refused else logging.INFO,
            "Workflow role check (%s): %s %s on %s workitem %s (%s) by %s; "
            "roles %s, step roles %s; assigned to %s; actor given: %s",
            mode,
            verdict,
            action,
            self.absolute_url(1),
            workitem.getId() if workitem is not None else "-",
            workitem.activity_id if workitem is not None else "-",
            user.getUserName(),
            sorted(roles),
            sorted(step_roles),
            (workitem.actor if workitem is not None else "") or "nobody",
            actor_given,
        )
        if refused and mode == WORKFLOW_ROLE_CHECK_ENFORCE:
            raise Unauthorized("You are not allowed to do this on this step.")

    def _user_edits_files(self):
        """Whether the request publishes an action of the reporters on this
        envelope or on one of its files: one protected by Change Envelopes or
        Add Envelopes (uploads, conversions, edits), not a workflow action,
        an application or a service."""
        request = getattr(self, "REQUEST", None)
        published = request.get("PUBLISHED") if hasattr(request, "get") else None
        owner = getattr(published, "__self__", None)
        name = getattr(published, "__name__", None)
        if owner is None or not name:
            return False
        owner_base = aq_base(owner)
        if owner_base is not aq_base(self):
            owner_id = getattr(owner_base, "getId", lambda: None)()
            child = self._getOb(owner_id, None) if owner_id else None
            if child is None or aq_base(child) is not owner_base:
                return False
        # the permission protecting the method (read on the class: wrappers
        # do not show it)
        roles = getattr(type(owner_base), name + "__roles__", None)
        return getattr(roles, "__name__", None) in (change_envelopes, add_envelopes)

    # what a user publishes to bring a file in from elsewhere (WebDAV COPY or
    # MOVE, paste): the published method is not one of this envelope's
    USER_TRANSFERS = ("COPY", "MOVE", "manage_pasteObjects")

    def _check_file_edit(self, action, transfer=False):
        """A reporter's action that adds or changes files of the envelope: for
        the user working on it, not once it is released (as the envelope's
        file operations offer it). With ``transfer`` (a file added) also when
        the file is brought in from elsewhere. Code acting as the owner of
        the envelope (RepUtils.manage_as_owner) is not checked."""
        request = getattr(self, "REQUEST", None)
        if getattr(request, "_reportek_as_owner", False):
            return
        published = request.get("PUBLISHED") if hasattr(request, "get") else None
        transferred = (
            transfer and getattr(published, "__name__", None) in self.USER_TRANSFERS
        )
        if transferred or self._user_edits_files():
            self._check_active_for_me(action, refuse_released=True)

    def _check_active_for_me(self, action, refuse_released=False):
        """For a user changing the files of the envelope directly: whether a
        workitem is active for them (assigned to them or to nobody), as the
        envelope's file operations are offered only then, and with
        ``refuse_released`` whether the envelope is not released; managers
        always may. Logs or refuses as ReportekEngine.workflow_role_check
        says."""
        engine = getattr(self, ENGINE_ID, None)
        mode = getattr(engine, "workflow_role_check", WORKFLOW_ROLE_CHECK_ENFORCE)
        if mode == WORKFLOW_ROLE_CHECK_OFF:
            return
        security_manager = getSecurityManager()
        user = security_manager.getUser()
        name = user.getUserName()
        if "Manager" in user.getRolesInContext(self) or (
            security_manager.checkPermission(manage_openflow, self)
        ):
            verdict = ALLOWED_MANAGER
        elif refuse_released and getattr(self, "released", False):
            verdict = "refused (released)"
        elif any(w.actor in (name, "") for w in self.getActiveWorkitems()):
            verdict = "allowed"
        else:
            verdict = "refused (no workitem active for them)"
        refused = verdict.startswith("refused")
        logger.log(
            logging.WARNING if refused else logging.INFO,
            "Envelope file check (%s): %s %s on %s by %s",
            mode,
            verdict,
            action,
            self.absolute_url(1),
            name,
        )
        if refused and mode == WORKFLOW_ROLE_CHECK_ENFORCE:
            raise Unauthorized("You are not working on this envelope.")

    def _check_service_account(self, action):
        """For a request delivering automation results directly: whether its
        account is one of ReportekEngine.qa_service_accounts (managers always
        may). Logs or refuses as ReportekEngine.workflow_role_check says."""
        engine = getattr(self, ENGINE_ID, None)
        mode = getattr(engine, "workflow_role_check", WORKFLOW_ROLE_CHECK_ENFORCE)
        if mode == WORKFLOW_ROLE_CHECK_OFF:
            return
        security_manager = getSecurityManager()
        user = security_manager.getUser()
        accounts = set(getattr(engine, "qa_service_accounts", ()) or ())
        if accounts & {user.getId(), user.getUserName()}:
            verdict = "allowed (QA service account)"
        elif "Manager" in user.getRolesInContext(self) or (
            security_manager.checkPermission(manage_openflow, self)
        ):
            verdict = ALLOWED_MANAGER
        else:
            verdict = "refused (not a QA service account)"
        refused = verdict.startswith("refused")
        logger.log(
            logging.WARNING if refused else logging.INFO,
            "QA service account check (%s): %s %s on %s by %s",
            mode,
            verdict,
            action,
            self.absolute_url(1),
            user.getUserName(),
        )
        if refused and mode == WORKFLOW_ROLE_CHECK_ENFORCE:
            raise Unauthorized("Only the QA service can deliver results.")

    # FIXME: In Openflow, the actor is not set when you activate the item,
    # unless you have given it as an argument. This seems strange given
    # that activateWorkitem (at least for Reportek) serves to 'reserve' the
    # workitem to a specific worker.
    security.declareProtected(use_openflow, "activateWorkitem")

    @refuse_when_frozen
    def activateWorkitem(self, workitem_id, actor=None, REQUEST=None):
        """declares the activation of the specified workitem of the given
        instance
        """
        if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
            if REQUEST:
                alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        workitem = getattr(self, str(workitem_id))
        if self._requested_directly(REQUEST, "activateWorkitem"):
            # a user acts for themselves: an actor in the request is ignored
            self._check_workitem_roles(workitem, "activate", actor_given=bool(actor))
            actor = None
            action_actor = self._current_user_name()
        elif actor:
            action_actor = actor
        else:
            if REQUEST:
                action_actor = REQUEST.AUTHENTICATED_USER.getUserName()
            else:
                action_actor = ""
        if (
            self.isActiveOrRunning()
            and workitem.status == "inactive"
            and not workitem.blocked
        ):
            if workitem.actor == "":
                if actor is not None:
                    self.assignWorkitem(workitem_id, actor)
                elif action_actor != "":
                    self.assignWorkitem(workitem_id, action_actor)
            workitem.setStatus("active", actor=action_actor)
            self.setStatus(status="active", actor=action_actor)
            self._invalidate_qa_cache()
        return self.handle_wk_response(workitem)

    security.declareProtected(use_openflow, "inactivateWorkitem")

    @refuse_when_frozen
    def inactivateWorkitem(self, workitem_id, REQUEST=None):
        """declares the inactivation of the specified workitem of the given
        instance
        """
        if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
            if REQUEST:
                alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        workitem = getattr(self, str(workitem_id))
        if self._requested_directly(REQUEST, "inactivateWorkitem"):
            self._check_workitem_roles(
                workitem, "inactivate", assignee_may=True, assignee_only=True
            )
        actor = ""  # We don't need any actor name
        if (
            self.isActiveOrRunning()
            and workitem.status == "active"
            and not workitem.blocked
        ):
            workitem.setStatus("inactive", actor=actor)
            self._invalidate_qa_cache()
            if len(self.getActiveWorkitems()) == 0:
                self.setStatus(status="running", actor=actor)
        return self.handle_wk_response(workitem)

    security.declareProtected(use_openflow, "suspendWorkitem")

    @refuse_when_frozen
    def suspendWorkitem(self, workitem_id, REQUEST=None):
        """declares the suspension of the specified workitem of the given
        instance
        """
        workitem = getattr(self, str(workitem_id))
        if self._requested_directly(REQUEST, "suspendWorkitem"):
            self._check_workitem_roles(workitem, "suspend", managers_only=True)
        if REQUEST:
            actor = REQUEST.AUTHENTICATED_USER.getUserName()
        else:
            actor = ""
        if (
            self.isActiveOrRunning()
            and workitem.status == "inactive"
            and not workitem.blocked
        ):
            workitem.setStatus("suspended", actor=actor)
            self._invalidate_qa_cache()
            if len(self.getActiveWorkitems()) == 0:
                self.setStatus(status="running", actor=actor)
        return self.handle_wk_response(workitem)

    security.declareProtected(use_openflow, "resumeWorkitem")

    @refuse_when_frozen
    def resumeWorkitem(self, workitem_id, REQUEST=None):
        """declares the resumption of the specified workitem of the given
        instance
        """
        workitem = getattr(self, str(workitem_id))
        if self._requested_directly(REQUEST, "resumeWorkitem"):
            self._check_workitem_roles(workitem, "resume", managers_only=True)
        if REQUEST:
            actor = REQUEST.AUTHENTICATED_USER.getUserName()
        else:
            actor = ""
        if (
            self.isActiveOrRunning()
            and workitem.status == "suspended"
            and not workitem.blocked
        ):
            workitem.setStatus("inactive", actor=actor)
            self._invalidate_qa_cache()
        return self.handle_wk_response(workitem)

    security.declareProtected(use_openflow, "completeWorkitem")

    @refuse_when_frozen
    def completeWorkitem(self, workitem_id, actor=None, REQUEST=None):
        """declares the completion of the specified workitem of the given
        instance
        """

        if REQUEST:
            if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
                alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        workitem = getattr(self, workitem_id)
        if self._requested_directly(REQUEST, "completeWorkitem"):
            # a user acts for themselves: an actor in the request is ignored
            self._check_workitem_roles(
                workitem,
                "complete",
                # the publisher passes an actor of the form as the argument
                actor_given=bool(actor),
                assignee_only=True,
            )
            l_actor = self._current_user_name()
        else:
            if (
                self._in_published_request()
                and self._is_manual_step(workitem_id)
                and not self._is_qa_service_account()
            ):
                # another published action completes a step of a user: the
                # same rule as when the user completes it (applications,
                # dummy steps); the QA services deliver results for any step
                self._check_workitem_roles(
                    workitem, "complete (through another action)", assignee_only=True
                )
            if actor and isinstance(actor, str):
                # code names the actor, e.g. openflow_engine for applications
                l_actor = actor
            elif REQUEST is not None and REQUEST.other.get("actor"):
                # set by code with REQUEST.set("actor", ...), never from a form
                l_actor = REQUEST.other["actor"]
            elif REQUEST is not None:
                l_actor = REQUEST.AUTHENTICATED_USER.getUserName()
            else:
                l_actor = "openflow_engine"
        activity = self.getActivity(workitem_id)
        process = self.unrestrictedTraverse(self.process_path)
        if self.isActiveOrRunning():
            if workitem.status in ("active", "fallout"):
                workitem.setStatus("complete", actor=l_actor)
                self._invalidate_qa_cache()
                if len(self.getActiveWorkitems()) == 0:
                    self.setStatus(status="running", actor=l_actor)
                if self.isEnd(workitem.activity_id):
                    subflow_workitem_id = self.getSubflowWorkitem(workitem_id)
                    if subflow_workitem_id is not None:
                        self.completeSubflow(subflow_workitem_id)
                    else:
                        self.setStatus(status="complete", actor=l_actor)
                        self.wf_status = "complete"
                        self.reindexObject()
            if (
                activity.isAutoFinish()
                and not process.end == activity.id
                and not activity.isSubflow()
            ):
                # If the current activity is auto start and not bundled with
                # previous, let it be handled by the forwarder
                if activity.isAutoStart() and not activity.isBundled():
                    self.wf_status = activity.get_wf_status()
                    self.reindexObject()
                # If it's manually started or bundled with previous, forward it
                # manually as we might have template forms that have form
                # values
                else:
                    self.forwardWorkitem(workitem_id)
            return self.handle_wk_response(workitem)

    security.declareProtected(use_openflow, "forwardState")

    @refuse_when_frozen
    def forwardState(self, REQUEST=None):
        """.."""
        # Disable CSRF protection
        if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
            alsoProvides(self.REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        result = {}
        engine = getattr(self, ENGINE_ID)
        rmq = getattr(engine, "env_fwd_rmq", False)
        if getattr(self, "wf_status", None) in ["forward", "hybrid"]:
            wks = self.getListOfWorkitems()
            wk = wks[-1]
            forwardable = [
                w
                for w in wks
                if w.status == "complete"
                and not (w.activity_id == "End" or w.workitems_to)
            ]
            if forwardable:
                wk = forwardable[0]
            if wk.status in ["complete", "inactive"]:
                self.handleWorkitem(wk.id)
                result["forwarded"] = wk.activity_id
                wks = self.getListOfWorkitems()
                latest_wk = wks[-1]
                if wk != latest_wk:
                    result["triggerable"] = latest_wk.activity_id
            else:
                if self.wf_status == "forward":
                    wk.triggerApplication(wk.id, REQUEST)
                    if rmq:
                        activity = self.getActivity(wk.id)
                        self._queue_forwarder_message(wk.id, activity.getId())
                    result["triggered"] = wk.activity_id
                elif self.wf_status == "hybrid":
                    wk.triggerApplication(wk.id, REQUEST)

        return engine.jsonify(result)

    @zpublish(False)
    def isEnd(self, activity_id):
        """ """
        process = self.restrictedTraverse(self.process_path)
        return process.end == activity_id

    security.declareProtected(use_openflow, "getNextTransitions")

    def getNextTransitions(self, workitem_id):
        """Returns the list of transition that the given workitem (of the
        specified instance) will be routed on"""
        process = self.unrestrictedTraverse(self.process_path)
        activity = self.getActivity(workitem_id)
        engine = self.getOpenFlowEngine()
        workitem = getattr(self, workitem_id)
        transition_list = []
        split_mode = activity.split_mode
        transition_condition_list = [
            {"transition_id": x.id, "condition": x.condition}
            for x in process.objectValues("Transition")
            if x.From == activity.id and hasattr(process, x.To)
        ]
        if len(transition_condition_list) == 1:
            transition_list = [transition_condition_list[0]["transition_id"]]
        else:
            if split_mode == "and":
                transition_list = [
                    x["transition_id"] for x in transition_condition_list
                ]
            elif split_mode == "xor":
                for r in [c for c in transition_condition_list if c["condition"]]:
                    expr = Expression(r["condition"])
                    ec = expr_namespace(
                        instance=self,
                        workitem=workitem,
                        process=process,
                        activity=activity,
                        openflow=engine,
                    )
                    if expr(ec):
                        transition_list = [r["transition_id"]]
                        break
        return transition_list

    # Test on path type was not in Openflow
    def getDestinations(self, workitem_id, path=None):
        process = self.unrestrictedTraverse(self.process_path)
        if path:
            transition_list = [self._chosen_transition(process, workitem_id, path)]
        else:
            transition_list = self.getNextTransitions(workitem_id)
        return [
            self._destination(process, transition_id)
            for transition_id in transition_list
        ]

    def _chosen_transition(self, process, workitem_id, path):
        """The id of the transition ``path``, checked: it leaves the
        workitem's activity and, unless a manager forces another, it is the
        route the workflow takes itself (its conditions, the branches of a
        split)."""
        activity = self.getActivity(workitem_id)
        transition = getattr(aq_base(process), str(path), None)
        if (
            activity is None
            or getattr(transition, "meta_type", None) != METATYPE_TRANSITION
            or transition.From != activity.id
        ):
            raise BadRequest("Not a transition from this step")
        if not self._manages_workflow():
            routed = self.getNextTransitions(workitem_id)
            if str(path) not in routed:
                raise BadRequest("The workflow does not take this transition")
            if activity.split_mode == "and" and len(routed) > 1:
                raise BadRequest("This step goes on all its transitions")
        return str(path)

    @staticmethod
    def _destination(process, transition_id):
        """Where the transition leads: its activity, and how many of the
        activity's incoming transitions an "and" join still waits for."""
        activity_to_id = getattr(process, transition_id).To
        # the activity of this process, not one acquired from elsewhere
        activity_to = getattr(aq_base(process), activity_to_id, None)
        if getattr(activity_to, "meta_type", None) != METATYPE_ACTIVITY:
            raise BadRequest("The transition leads to no step")
        activity_to = process._getOb(activity_to_id)
        if activity_to.join_mode == "and":
            blocked_init = activity_to.getIncomingTransitionsNumber() - 1
        else:
            blocked_init = 0
        return {
            "activity_to_id": activity_to_id,
            "blocked_init": blocked_init,
            "process_to_id": process.id,
        }

    def _queue_forwarder_message(self, workitem_id, activity_id):
        """Ask the forwarder (RabbitMQ) to go on with the envelope, which it
        calls at its URL on the site (RepUtils.service_url)."""
        queue_msg(
            RMQ_MESSAGE_FORMAT.format(service_url(self), self.get_freq(workitem_id)),
            queue=self.get_rmq_queue(activity_id),
        )

    def get_rmq_queue(self, act_id=None):
        engine = self.unrestrictedTraverse(ENGINE_ID, None)
        queue = getattr(engine, "env_fwd_rmq_queue", "fwd_envelopes")
        # Uncomment to allow for separate queues based on Activity
        # if act_id and act_id in ['AutomaticQA', 'FMEConversionApplication']:
        #     queue = 'poll_envelopes'
        return queue

    @zpublish(False)
    def get_freq(self, workitem_id):
        """Return the frequency at which the application should be exec"""
        freq = 5
        application_url = self.getApplicationUrl(workitem_id)
        application = self.unrestrictedTraverse(application_url, None)
        if application:
            freq = int(getattr(application, "retryFrequency", freq))
        return freq

    def handleWorkitem(self, workitem_id, REQUEST=None):
        # If it's a previously failed application, retry it, otherwise forward
        # it
        workitem = getattr(self, workitem_id)
        activity = self.getActivity(workitem_id)
        engine = self.unrestrictedTraverse(ENGINE_ID, None)
        rmq = getattr(engine, "env_fwd_rmq", False)
        if (
            self.isActiveOrRunning()
            and workitem.status == "inactive"
            and getattr(self, "wf_status", None) == "forward"
        ):
            if activity.isDummy():
                self.manageDummyActivity(workitem_id)
            elif activity.isStandard():
                if activity.isAutoPush():
                    self.callAutoPush(workitem_id)
                if activity.isAutoStart():
                    self.wf_status = activity.get_wf_status()
                    self.reindexObject()
                    self.startAutomaticApplication(workitem_id)
                    if rmq:
                        self._queue_forwarder_message(workitem_id, activity.getId())
                else:
                    self.wf_status = "manual"
                    self.reindexObject()
            elif activity.isSubflow():
                self.startSubflow(workitem_id)
        else:
            self.forwardWorkitem(workitem_id)

    security.declareProtected(use_openflow, "forwardWorkitem")

    @refuse_when_frozen
    def forwardWorkitem(self, workitem_id, path=None, REQUEST=None):
        """instructs openflow to forward the specified workitem"""
        if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
            if REQUEST:
                alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        if self._requested_directly(REQUEST, "forwardWorkitem"):
            self._check_workitem_roles(
                getattr(self, str(workitem_id)), "forward", managers_only=True
            )
        destinations = self.getDestinations(workitem_id, path)
        if destinations == []:
            self.falloutWorkitem(workitem_id)
        else:
            workitem = getattr(self, workitem_id)
            engine = self.getOpenFlowEngine()
            activity = self.getActivity(workitem_id)
            new_workitems = []
            if self.isActiveOrRunning() and (
                workitem.status == "complete"
                and (not workitem.workitems_to or activity.isSubflow())
            ):
                activity_to_id_list = [x["activity_to_id"] for x in destinations]
                workitem.addEvent(
                    "forwarded to "
                    + reduce(lambda x, y: x + ", " + y, activity_to_id_list)
                )
                workitem_to_id_list = []
                for d in destinations:
                    w = self.getJoiningWorkitem(d["activity_to_id"])
                    if w:
                        w.unblock()
                        workitem_to_id_list.append(w.id)
                    else:
                        activity_id = d["activity_to_id"]
                        push_roles = engine.getPushRoles(
                            self.getInstanceProcessId(), activity_id
                        )
                        pull_roles = engine.getPullRoles(
                            self.getInstanceProcessId(), activity_id
                        )
                        w = self.addWorkitem(
                            activity_id,
                            d["blocked_init"],
                            push_roles,
                            pull_roles,
                        )
                        workitem_to_id_list.append(w.id)
                    if w.blocked == 0:
                        new_workitems.append(w.id)
                        w.addEvent("arrival from " + workitem.activity_id)
                self.linkWorkitems(workitem_id, workitem_to_id_list)
            for w in new_workitems:
                self.manageWorkitemCreation(w)
        if REQUEST:
            if "DestinationURL" in REQUEST:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST["DestinationURL"], self)
                )
            else:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
                )

    security.declareProtected("View", "getPreviousActor")

    def getPreviousActor(self, workitem_id):
        """Returns the actor that completed the previous workitem"""
        if workitem_id:
            l_w = getattr(self, str(int(workitem_id) - 1))
            return l_w.completion_log[-1]["actor"]
        else:
            return ""

    security.declareProtected(use_openflow, "changeWorkitem")

    @refuse_when_frozen
    def changeWorkitem(
        self,
        workitem_id,
        push_roles=None,
        pull_roles=None,
        event_log=None,
        activity_id=None,
        blocked=None,
        priority=None,
        workitems_from=None,
        workitems_to=None,
        status=None,
        actor=None,
        graph_level=None,
        REQUEST=None,
    ):
        """use this API to modify anything of a fallout workitem
        usable only if workitem status is 'fallout'
        """
        workitem = getattr(self, workitem_id)
        if workitem.status == "fallout":
            if push_roles is not None:
                workitem.push_roles = push_roles
            if pull_roles is not None:
                workitem.pull_roles = pull_roles
            if event_log is not None:
                workitem.event_log = event_log
            # the workitem.edit takes care of reindexing as well
            workitem.edit(
                activity_id=activity_id,
                blocked=blocked,
                priority=priority,
                workitems_from=workitems_from,
                workitems_to=workitems_to,
                status=status,
                actor=actor,
                graph_level=graph_level,
            )
            workitem._p_changed = 1
        return self.handle_wk_response(workitem)

    security.declareProtected(use_openflow, "falloutWorkitem")

    @refuse_when_frozen
    def falloutWorkitem(self, workitem_id, REQUEST=None):
        """drops the workitem in exceptional handling"""
        workitem = getattr(self, workitem_id)
        if self._requested_directly(REQUEST, "falloutWorkitem"):
            self._check_workitem_roles(workitem, "fallout", managers_only=True)
        if REQUEST:
            actor = REQUEST.AUTHENTICATED_USER.getUserName()
        else:
            actor = ""
        workitem.setStatus("fallout", actor=actor)
        self._invalidate_qa_cache()
        return self.handle_wk_response(workitem)

    def sendWorkitemsToException(self, process_id, activity_id):
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        for wi in catalog.searchResults(
            meta_type=METATYPE_WORKITEM,
            process_id=process_id,
            activity_id=activity_id,
            status=["active", "inactive"],
        ):
            self.falloutWorkitem(wi.id)

    security.declareProtected(manage_openflow, "fallinWorkitem")

    def fallinWorkitem(self, workitem_id, activity_id, coming_from=None, REQUEST=None):
        """the exceptional specified workitem (of the specified instance)
        will be put back in the activity specified by process_path and
        activity_id; workitem will still be in exceptional state:
        use endFallinWorkitem API to specify the end of the exceptional state
        """
        if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
            if REQUEST:
                alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        try:
            username = REQUEST["AUTHENTICATED_USER"].getUserName()
        except Exception:
            username = "N/A"
        self.delete_app_jobs(workitem_id)
        workitem_from = getattr(self, workitem_id)
        engine = self.getOpenFlowEngine()
        push_roles = engine.getPushRoles(self.getInstanceProcessId(), activity_id)
        pull_roles = engine.getPullRoles(self.getInstanceProcessId(), activity_id)
        workitem_to = self.addWorkitem(activity_id, 0, push_roles, pull_roles)
        self.linkWorkitems(workitem_id, [workitem_to.id])
        event = "fallin to activity {} in process {} (workitem {}) - {}".format(
            activity_id, self.process_path, str(workitem_to.id), username
        )
        workitem_from.addEvent(event)
        event = "fallin from activity {} in process {} (workitem {}) - {}".format(
            workitem_from.activity_id,
            self.process_path,
            str(workitem_id),
            username,
        )
        workitem_to.addEvent(event)
        self.manageWorkitemCreation(workitem_to.id)
        if REQUEST:
            if coming_from is not None:
                REQUEST.RESPONSE.redirect(safe_redirect_url(coming_from, self))
            else:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
                )

    security.declareProtected(manage_openflow, "endFallinWorkitem")

    def endFallinWorkitem(self, workitem_id, REQUEST=None):
        """Ends the exceptional state of the given workitem"""
        if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
            if REQUEST:
                alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        workitem = getattr(self, workitem_id)
        workitem.addEvent("handled fallout")
        if not [x for x in workitem.getEventLog() if x["event"] == "complete"]:
            workitem.endFallin()
        if REQUEST:
            if "DestinationURL" in REQUEST:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST["DestinationURL"], self)
                )
            else:
                REQUEST.RESPONSE.redirect(
                    safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
                )

    security.declarePublic("getActiveWorkitemsForMe")

    @zpublish(False)
    def getWorkitemsActiveForMe(self, REQUEST):
        """Returns the list of active workitems
        where an user is the current actor of
        """
        l_actor = REQUEST.AUTHENTICATED_USER.getUserName()
        return [wk for wk in self.getActiveWorkitems() if wk.actor == l_actor]

    ###########################################
    #   Activities and applications
    ###########################################

    security.declareProtected(use_openflow, "manageDummyActivity")

    def manageDummyActivity(self, workitem_id):
        """ """
        if self._requested_directly(None, "manageDummyActivity"):
            workitem = getattr(self, str(workitem_id))
            self._check_workitem_roles(workitem, "run dummy activity")
            self._check_step_kind(
                workitem,
                "run dummy activity",
                "a dummy step",
                self.getActivity(workitem_id).isDummy(),
            )
        self.activateWorkitem(workitem_id, "openflow_engine")
        self.completeWorkitem(workitem_id)
        if not self.isEnd(self.getActivity(workitem_id).id):
            self.forwardWorkitem(workitem_id)

    security.declareProtected(use_openflow, "startAutomaticApplication")

    def startAutomaticApplication(self, workitem_id, REQUEST=None):
        """ """
        if self._requested_directly(REQUEST, "startAutomaticApplication"):
            workitem = getattr(self, str(workitem_id))
            self._check_workitem_roles(workitem, "run automatic application")
            self._check_step_kind(
                workitem,
                "run automatic application",
                "an automatic step",
                bool(self.getActivity(workitem_id).isAutoStart()),
            )
        application_url = self.getApplicationUrl(workitem_id)
        activity_obj = self.getActivity(workitem_id)
        self.activateWorkitem(workitem_id, "openflow_engine")

        if application_url:
            args = {"workitem_id": workitem_id}
            if REQUEST:
                args["REQUEST"] = REQUEST
            else:
                args["REQUEST"] = self.REQUEST
            application = self.restrictedTraverse(application_url)
            try:
                application(**args)
            except Exception as e:
                msg = (
                    "ApplicationException while executing: {} "
                    "for envelope: {}, with workitem_id: {} - "
                    "Error: {}".format(
                        application_url, self.absolute_url(), workitem_id, e
                    )
                )
                logger.exception(msg)
                raise ApplicationException(msg)

        if activity_obj.complete_automatically:
            self.completeWorkitem(workitem_id)

    security.declarePrivate("callAutoPush")

    def callAutoPush(self, workitem_id, REQUEST=None):
        """ """
        engine = self.getOpenFlowEngine()
        application_id = self.getActivity(workitem_id).push_application
        if application_id != "" and engine._applications[application_id]["url"]:
            application_url = engine._applications[application_id]["url"]
            args = {"workitem_id": workitem_id, "REQUEST": REQUEST}
            # Why should the application return the actor?
            # actor = apply(self.restrictedTraverse(application_url), (), args)
            application = self.restrictedTraverse(application_url)
            try:
                application(**args)
            except Exception as e:
                msg = (
                    "ApplicationException while executing: {} "
                    "for envelope: {}, with workitem_id: {} - "
                    "Error: {}".format(
                        application_url, self.absolute_url(), workitem_id, e
                    )
                )
                logger.exception(msg)
                raise ApplicationException(msg)

            if REQUEST:
                actor = REQUEST.AUTHENTICATED_USER.getUserName()
            else:
                actor = ""
            self.assignWorkitem(workitem_id, actor)

    @zpublish(False)
    def manageWorkitemCreation(self, workitem_id):
        """ """
        activity = self.getActivity(workitem_id)
        engine = self.unrestrictedTraverse(ENGINE_ID, None)
        rmq = getattr(engine, "env_fwd_rmq", False)
        if self.status in ("active", "running") and activity:
            if activity.isDummy():
                self.manageDummyActivity(workitem_id)
            elif activity.isStandard():
                if activity.isAutoPush():
                    self.callAutoPush(workitem_id)
                if activity.isAutoStart():
                    self.wf_status = activity.get_wf_status()
                    self.reindexObject()
                    self.startAutomaticApplication(workitem_id)
                    application_url = self.getApplicationUrl(workitem_id)
                    application = self.restrictedTraverse(application_url)
                    if rmq and not isinstance(application, RemoteRabbitMQQAApplication):
                        self._queue_forwarder_message(workitem_id, activity.getId())
                else:
                    self.wf_status = "manual"
                    self.reindexObject()
            elif activity.isSubflow():
                self.startSubflow(workitem_id)

    ###########################################
    #   Subflows - not used, not tested
    ###########################################

    security.declarePrivate("startSubflow")

    def startSubflow(self, workitem_id, REQUEST=None):
        """ """
        self.activateWorkitem(workitem_id)
        self.assignWorkitem(workitem_id, "openflow_engine")
        subflow_id = self.getActivity(workitem_id).subflow
        engine = self.getOpenFlowEngine()
        begin_activity_id = getattr(self, subflow_id).begin
        push_roles = engine.getPushRoles(subflow_id, begin_activity_id)
        pull_roles = engine.getPullRoles(subflow_id, begin_activity_id)

        w = self.addWorkitem(begin_activity_id, 0, push_roles, pull_roles)
        self.linkWorkitems(workitem_id, [w.id])
        self.manageWorkitemCreation(w.id)

    @zpublish(False)
    def getSubflowWorkitem(self, workitem_id):
        """TODO!"""
        same_process_path = self.unrestrictedTraverse(self.process_path).id
        while workitem_id != []:
            _, workitem, process, activity = self.getEnvironment(workitem_id)
            if activity and activity.isSubflow() and (process.id != same_process_path):
                return workitem_id
            workitem_id = workitem.workitems_from and workitem.workitems_from[0]
        return None

    @zpublish(False)
    def completeSubflow(self, workitem_id):
        """ """
        self.completeWorkitem(workitem_id)
        if not self.isEnd(self.getActivity(workitem_id).id):
            self.forwardWorkitem(workitem_id)

    @zpublish(False)
    def traceActivity(self, steps=0, activity_type=None):
        """Return required activity by crawling up it's history."""

        wk_ids = [int(wk_id) for wk_id in self.objectIds(METATYPE_WORKITEM)]
        last_workitem_id = max(wk_ids)

        if not steps and not activity_type:
            return getattr(self, str(last_workitem_id))

        count = 1
        last_workitem = getattr(self, str(last_workitem_id))

        while str(last_workitem_id) != "0":
            workitem_from = getattr(last_workitem, "workitems_from")
            if len(workitem_from) > 0:
                workitem_from = workitem_from[-1]
            prev_wk = getattr(self, workitem_from)
            prev_wk_id = prev_wk.activity_id

            steps_cond = not activity_type and count == steps
            act_cond = not steps and activity_type == prev_wk_id

            if steps_cond or act_cond:
                return prev_wk
            else:
                last_workitem = getattr(self, prev_wk.getId())
                last_workitem_id = prev_wk.getId()
                count += 1

    @zpublish(False)
    def getPreviousActivityOfType(self, activity_type):
        """Return previous activity of type activity_type."""

        return self.traceActivity(activity_type=activity_type)

    @zpublish(False)
    def getPreviousActivity(self, steps=1):
        """Return previous step activity."""

        activity = self.traceActivity(steps=steps)
        if activity:
            return activity.activity_id

    @zpublish(False)
    def get_viable_cancel_fallin(self):
        """Looks over the envelope's history and determines the manual activity
        to which it can fall into
        """
        wks = self.getListOfWorkitems()[:-1]
        for wk in reversed(wks):
            activity = self.getActivity(wk.getId())
            if not activity.isAutoStart():
                return wk.activity_id
        return "Draft"

    @zpublish(False)
    def is_globally_restricted(self):
        """Return True if is globally restricted"""
        engine = self.unrestrictedTraverse(ENGINE_ID, None)
        if getattr(engine, "globally_restricted_site", False):
            return True

    @zpublish(False)
    def is_workflow_restricted(self):
        """Return True if is workflow restricted"""
        process = self.getProcess()
        if getattr(process, "restricted", False):
            return True

    def _lock_context(self):
        """The engine, and the collection a soft lock is judged against."""
        engine = getattr(self, ENGINE_ID, None)
        collection = aq_parent(aq_inner(self))
        if not hasattr(collection, "has_reported"):
            collection = None
        return engine, collection

    security.declarePublic("active_locks")

    @zpublish(False)
    def active_locks(self):
        """Return {uri: record} for the locks closing this envelope."""
        engine, collection = self._lock_context()
        if engine is None:
            return {}
        return engine.get_locks(self.dataflow_uris, collection=collection, context=self)

    security.declarePublic("closed_locks")

    @zpublish(False)
    def closed_locks(self):
        """Return {uri: record} for the locks closed on this obligation."""
        engine = getattr(self, ENGINE_ID, None)
        if engine is None:
            return {}
        return engine.get_closed_locks(self.dataflow_uris)

    security.declarePublic("lock_body")

    @zpublish(False)
    def lock_body(self, record, audience):
        """The message a lock shows to that audience, blank for the default."""
        return getattr(self, ENGINE_ID).lock_body(record, audience)

    security.declarePublic("lock_notice")

    @zpublish(False)
    def lock_notice(self):
        """What to tell the viewer about the locks on this envelope."""
        engine, collection = self._lock_context()
        if engine is None:
            return None
        return engine.get_lock_notice(
            self.dataflow_uris, collection=collection, context=self
        )

    security.declarePublic("is_frozen")

    @zpublish(False)
    def is_frozen(self):
        """Return True if this envelope is read only for the current user."""
        return bool(self.active_locks())

    @zpublish(False)
    def delete_app_jobs(self, workitem_id):
        """Delete jobs associated with the mapped activity"""
        wk = getattr(self, workitem_id)
        if wk.status != "complete":
            if wk.activity_id.startswith("Automatic"):
                annotations = wk._metadata()
                qa_prop = annotations.get(
                    wk.activity_id, getattr(wk, wk.activity_id, None)
                )
                if qa_prop:
                    jobs = qa_prop.get("getResult", {})
                    app_url = self.getApplicationUrl(wk.id)
                    app = self.unrestrictedTraverse(app_url)
                    for job in list(jobs.keys()):
                        app.delete_job(job, workitem_id)
            elif wk.activity_id.startswith("FMEConversion"):
                fme_prop = getattr(wk, "FMEConversion")
                if fme_prop:
                    jobs = fme_prop.get("results", {})
                    app_url = self.getApplicationUrl(wk.id)
                    app = self.unrestrictedTraverse(app_url)
                    for job in jobs:
                        app.delete_job(job, workitem_id)

    security.declareProtected("Reportek Cancel Activity", "cancel_activity")

    @refuse_when_frozen
    def cancel_activity(self, workitem_id, actor=None, REQUEST=None):
        """Cancel the current activity"""
        wk = getattr(self, workitem_id)

        if wk.status != "complete" and len(self.getActiveWorkitems()) > 0:
            r_app = wk.activity_id.startswith(("Automatic", "FMEConversion"))
            if not r_app:
                if REQUEST:
                    REQUEST.SESSION.set("note_content_type", "text/html")
                    REQUEST.SESSION.set("note_title", "Error")
                    REQUEST.SESSION.set(
                        "note_text",
                        """Unable to cancel this activity. """
                        """Activity id is: {}""".format(wk.activity_id),
                    )
                    REQUEST.RESPONSE.redirect("note")
            if wk.wf_status in ["forward", "hybrid"]:
                fallinto = self.get_viable_cancel_fallin()
                self.fallinWorkitem(
                    workitem_id=workitem_id,
                    activity_id=fallinto,
                    REQUEST=REQUEST,
                )
                if wk.status != "complete":
                    self.falloutWorkitem(workitem_id, REQUEST=REQUEST)
                    self.endFallinWorkitem(workitem_id=workitem_id, REQUEST=REQUEST)
            if REQUEST:
                if "DestinationURL" in REQUEST:
                    REQUEST.RESPONSE.redirect(
                        safe_redirect_url(REQUEST["DestinationURL"], self)
                    )
                else:
                    REQUEST.RESPONSE.redirect(
                        safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
                    )
        else:
            if REQUEST:
                REQUEST.SESSION.set("note_content_type", "text/html")
                REQUEST.SESSION.set("note_title", "Error")
                REQUEST.SESSION.set(
                    "note_text",
                    """Unable to cancel activity. """
                    """Activity status is: {}""".format(wk.status),
                )
                REQUEST.RESPONSE.redirect("note")

    @zpublish(False)
    def is_cancellable(self, workitem_id):
        """Return True if activity is cancellable"""
        wk = getattr(self, workitem_id, None)
        if (
            wk
            and not self.is_frozen()
            and getSecurityManager().checkPermission("Reportek Cancel Activity", self)
        ):
            is_lr = wk.activity_id.startswith(("Automatic", "FMEConversion"))
            unfinished = wk.status != "complete" and len(self.getActiveWorkitems()) > 0
            if is_lr and unfinished:
                return True

    security.declareProtected(use_openflow, "get_wk_metadata")

    def get_wk_metadata(self, workitem_id, REQUEST=None):
        """Used to get the last history entry"""
        self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        wk = getattr(self, workitem_id, None)

        result = {}
        if wk:
            act_type = {0: "manual", 1: "automatic"}.get(
                wk.getActivity(wk.id).start_mode
            )
            result["activity_type"] = act_type
            result["blocker"] = getattr(wk, "blocker", False)
            result["failure"] = getattr(wk, "failure", False)
            result["activity_id"] = getattr(wk, "activity_id", "")
            result["history"] = [
                {"event": evt.get("event"), "time": evt.get("time").HTML4()}
                for evt in wk.event_log
            ]
        return json.dumps(result)


InitializeClass(EnvelopeInstance)
