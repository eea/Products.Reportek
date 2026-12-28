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
# Miruna Badescu, Eau de Web
# Olimpiu Rob, Eau de Web

"""
Feedback module
===============

Feedback objects are sub-objects of Report Envelopes.

"""

# $Id$

import html as html_module
import json
import logging
import re
import tempfile
from io import StringIO

import plone.protect.interfaces
from AccessControl import ClassSecurityInfo
from AccessControl.class_init import InitializeClass
from BTrees.OOBTree import BTree
from DateTime import DateTime
from OFS.ObjectManager import ObjectManager
from OFS.PropertyManager import PropertyManager
from OFS.SimpleItem import SimpleItem
from zope.annotation.interfaces import IAnnotations
from zope.event import notify
from zope.interface import alsoProvides, implementer
from zope.lifecycleevent import ObjectModifiedEvent
from ZPublisher import zpublish

from Products.PageTemplates.PageTemplateFile import PageTemplateFile
from Products.PageTemplates.ZopePageTemplate import ZopePageTemplate
from Products.Reportek import RepUtils, constants
from Products.Reportek.blob import add_OfsBlobFile
from Products.Reportek.CatalogAware import CatalogAware
from Products.Reportek.Comment import CommentsManager
from Products.Reportek.interfaces import IFeedback, IFeedbackHistory
from Products.Reportek.modification_date import set_reportek_modification_date
from Products.Reportek.RepUtils import (
    DFlowCatalogAware,
    parse_uri,
    refuse_when_frozen,
)
from Products.Reportek.constants import METATYPE_FEEDBACK
from Products.Reportek.permissions import change_feedback

EDIT_FEEDBACK_FORM_URL = "%s/manage_editFeedbackForm"

__version__ = "$Rev$"[6:-2]
ANNOTATION_KEY = "feedback.history"
logger = logging.getLogger("Reportek")


def ensure_text(value, encoding="utf-8"):
    """Return text for feedback fields stored/rendered inline."""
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


def ensure_bytes(value, encoding="utf-8"):
    """Return bytes for feedback attachments/blob writes."""
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode(encoding)
    return str(value).encode(encoding)


manage_addFeedbackForm = PageTemplateFile("zpt/feedback/add", globals())


def manage_addFeedback(
    self,
    id="",
    title="",
    feedbacktext="",
    file=None,
    activity_id="",
    automatic=0,
    content_type="text/plain",
    document_id=None,
    script_url=None,
    restricted="",
    REQUEST=None,
):
    """Adds feedback as a file to a folder."""

    if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
        if REQUEST:
            alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
    # get the release date of the envelope
    releasedate = self.reportingdate
    # generate id from the release date
    # Normally, there can only be one feedback for a release
    if not id:
        id = "feedback" + str(int(releasedate))
    feedbacktext = ensure_text(feedbacktext)
    tmp = StringIO(feedbacktext)
    convs = getattr(self.getPhysicalRoot(), constants.CONVERTERS_ID, None)
    # if Local Conversion Service is down
    # the next line of code will raise an exception
    # because we don't want to save unsecure html
    sanitizer = convs["safe_html"]
    feedbacktext = sanitizer.convert(tmp, sanitizer.id).text

    ob = ReportFeedback(
        id,
        releasedate,
        title,
        feedbacktext,
        activity_id,
        automatic,
        content_type,
        document_id,
    )
    if file:
        if not isinstance(file, list):
            file = [file]

        engine = getattr(self, constants.ENGINE_ID, None)
        for f in file:
            filename = RepUtils.getFilename(f.filename)
            if engine is not None:
                engine.AVService.scan(f, filename=filename)
            add_OfsBlobFile(ob, filename, f)

    self._setObject(id, ob)
    obj = self._getOb(id)

    r_enabled = (
        hasattr(self, "is_globally_restricted") and self.is_globally_restricted()
    ) or (hasattr(self, "is_workflow_restricted") and self.is_workflow_restricted())
    if restricted or r_enabled:
        obj.manage_restrictFeedback()
    else:
        if document_id not in [None, "xml"]:
            doc = self._getOb(document_id, None)
            if doc is not None:
                if not doc.acquiredRolesAreUsedBy("View"):
                    obj.manage_restrictFeedback()

    # Send notification to UNS
    engine = self.getEngine()
    envelope = self.getMySelf()

    envelope._invalidate_zip_cache()

    if engine.UNS_server and not ob.automatic:
        engine.sendNotificationToUNS(
            envelope,
            "Feedback posted",
            "Feedback was posted in the envelope %s (%s)"
            % (envelope.title_or_id(), obj.absolute_url()),
            self.REQUEST.AUTHENTICATED_USER.getUserName(),
        )

    if REQUEST is not None:
        if "file_upload" in REQUEST.form:
            REQUEST.RESPONSE.redirect(EDIT_FEEDBACK_FORM_URL % obj.absolute_url())
        else:
            return self.messageDialog(
                message="The Feedback %s was successfully created!" % id,
                action=self.absolute_url(),
            )


def manage_addManualQAFeedback(
    self,
    id="",
    title="",
    feedbacktext="",
    file=None,
    activity_id="",
    automatic=0,
    content_type="text/plain",
    document_id=None,
    script_url=None,
    restricted="",
    message="",
    feedback_status="",
    REQUEST=None,
):
    """Adds a manual QA feedback as a file to a folder.
    To be used by Managers."""
    self.manage_addFeedback(
        id=id,
        title=title,
        feedbacktext=feedbacktext,
        file=file,
        activity_id=activity_id,
        automatic=automatic,
        content_type=content_type,
        document_id=document_id,
        script_url=script_url,
        restricted=restricted,
        REQUEST=REQUEST,
    )
    if not id:
        id = "feedback" + str(int(self.reportingdate))

    obj = self._getOb(id)
    obj.feedback_status = feedback_status
    obj.message = message
    obj.reindexObject()
    if REQUEST is not None:
        return self.messageDialog(
            message="The Feedback %s was successfully created!" % id,
            action=self.absolute_url(),
        )


# Feedback text is compiled as a page template so that its i18n markup is
# translated. A page template runs code only through the namespaces of the
# template engine (tal, metal, i18n and meta, all under
# http://xml.zope.org/namespaces/): text that could reach them is shown as it
# is, everything else (the namespaces of reported data included) is compiled.
_TEMPLATE_NAMESPACE = re.compile(
    r"xml\.zope\.org/namespaces|genshi\.edgewall\.org", re.I
)
# the prefixes the engine binds to its namespaces without a declaration
_TEMPLATE_PREFIXES = frozenset({"tal", "metal", "meta"})
_I18N_PREFIX = "i18n"
# i18n attributes that only name messages; the others hold expressions
_MESSAGE_ATTRIBUTES = frozenset(
    {
        "translate",
        "name",
        "domain",
        "attributes",
        "comment",
        "ignore",
        "ignore-attributes",
    }
)
_NOT_IN_A_NAME = r"(?<![\w.:-])"
_PREFIXED_ATTRIBUTE = re.compile(_NOT_IN_A_NAME + r"([\w.-]+):([\w.-]+)\s*=")
_PREFIXED_ELEMENT = re.compile(r"</?([\w.-]+):")
_XMLNS = re.compile(_NOT_IN_A_NAME + r"xmlns(?::[\w.-]+)?\s*=", re.I)
_XMLNS_DECLARATION = re.compile(
    _NOT_IN_A_NAME + r"""xmlns(?::[\w.-]+)?\s*=\s*("[^"]*"|'[^']*'|[^\s>"']+)""",
    re.I,
)
# data-tal-content and the like, when the engine's data attributes are on
_DATA_ATTRIBUTE = re.compile(_NOT_IN_A_NAME + r"data-(?:tal|metal|i18n|meta)-", re.I)
# processing instructions other than <?xml ...>, such as <?python ... ?>
_PROCESSING_INSTRUCTION = re.compile(r"<\?(?!xml)", re.I)
# QA scripts declare the i18n prefix with the namespace of ZCML, which the
# template engine does not know: it would leave their messages untranslated.
# Undeclared, the prefix is the engine's own i18n.
_ZCML_I18N_DECLARATION = re.compile(
    r"""\s+xmlns:i18n\s*=\s*(["'])\s*https?://namespaces\.zope\.org/i18n/?\s*\1""",
    re.I,
)


def with_i18n_messages(html):
    """html with its i18n messages for the template engine: without the ZCML
    namespace some QA scripts declare the i18n prefix with."""
    return _ZCML_I18N_DECLARATION.sub("", html)


def _has_template_element(html):
    """Whether an element of ``html`` is in a template or i18n namespace."""
    return any(
        prefix.lower() in _TEMPLATE_PREFIXES or prefix.lower() == _I18N_PREFIX
        for prefix in _PREFIXED_ELEMENT.findall(html)
    )


def _has_template_namespace(html):
    """Whether ``html`` declares a template namespace, or a namespace that
    cannot be told apart."""
    declarations = _XMLNS_DECLARATION.findall(html)
    if len(declarations) != len(_XMLNS.findall(html)):
        return True
    # the template engine decodes character references in the URI
    return any(
        _TEMPLATE_NAMESPACE.search(html_module.unescape(value))
        for value in declarations
    )


def _has_template_attribute(html):
    """Whether an attribute of ``html`` is a template attribute, or an i18n
    one that does more than name a message."""
    for prefix, name in _PREFIXED_ATTRIBUTE.findall(html):
        prefix = prefix.lower()
        if prefix in _TEMPLATE_PREFIXES:
            return True
        if prefix == _I18N_PREFIX and name.lower() not in _MESSAGE_ATTRIBUTES:
            return True
    return False


def is_safe_to_compile(html):
    """Whether ``html`` can be compiled as a page template without running
    anything: none of its markup reaches the template engine's namespaces,
    apart from the i18n attributes that name messages.
    """
    return not (
        _PROCESSING_INSTRUCTION.search(html)
        or _DATA_ATTRIBUTE.search(html)
        or _has_template_element(html)
        or _has_template_namespace(html)
        or _has_template_attribute(html)
    )


@implementer(IFeedback, IFeedbackHistory)
class ReportFeedback(
    CatalogAware,
    ObjectManager,
    SimpleItem,
    PropertyManager,
    CommentsManager,
    DFlowCatalogAware,
):
    """
    Feedback objects are created in envelopes either manually (by Clients)
    or automatically (by activities such as the Automatic QA or
    Confirmation Receipt).

    They can refer to the entire delivery, or to a single Document inside
    it.
    Feedback items can contain files and have comments posted on them by
    people discussing the content of the feedback.
    """

    meta_type = METATYPE_FEEDBACK
    icon = "++resource++images/feedback.gif"

    # what management options are there?
    manage_options = (
        (ObjectManager.manage_options[0],)
        + PropertyManager.manage_options
        + ({"label": "View", "action": "index_html"},)
        + SimpleItem.manage_options
    )

    _properties = (
        {"id": "title", "type": "string", "mode": "w"},
        {"id": "feedbacktext", "type": "text", "mode": "w"},
        {"id": "releasedate", "type": "string", "mode": "r"},
        {"id": "automatic", "type": "boolean", "mode": "r"},
        {"id": "content_type", "type": "string", "mode": "w"},
        {"id": "document_id", "type": "string", "mode": "w"},
    )

    # Create a SecurityInfo for this class. We will use this
    # in the rest of our class definition to make security
    # assertions.
    security = ClassSecurityInfo()

    def __init__(
        self,
        id,
        releasedate,
        title="",
        feedbacktext="",
        activity_id="",
        automatic=0,
        content_type="text/plain",
        document_id=None,
        message="",
        feedback_status="",
    ):
        """Initialize a new Feedback instance"""
        set_reportek_modification_date(self)
        self.id = id
        self.releasedate = releasedate
        self.title = title
        self.automatic = automatic
        self.feedbacktext = ensure_text(feedbacktext)
        self.content_type = content_type
        self.activity_id = activity_id
        self.document_id = document_id
        self.postingdate = DateTime()
        self.message = message
        self.feedback_status = feedback_status
        self.__history = None

    @zpublish(False)
    def update_item(self, postingdate=None):
        """If the parameter is provided, updates the postingdate to it
        If not, checks if the property exists and sets it to
        bobobase_modification_time
        """
        if postingdate:
            self.postingdate = postingdate
            self._p_changed = 1
        elif not hasattr(self, "postingdate"):
            self.postingdate = self.bobobase_modification_time()
            self._p_changed = 1

    def all_meta_types(self, interfaces=None):
        """Called by Zope to determine what kind of object the envelope can
        contain
        """
        y = [
            {
                "name": "File",
                "action": "manage_addProduct/OFSP/fileAdd",
                "permission": "Add Envelopes",
            },
            {
                "name": "File (Blob)",
                "action": "manage_addProduct/Reportek/blob_add",
                "permission": "Add Envelopes",
            },
        ]
        return y

    security.declareProtected(change_feedback, "manage_editFeedback")

    @refuse_when_frozen
    def manage_editFeedback(
        self,
        title="",
        feedbacktext="",
        content_type="",
        document_id=None,
        applyRestriction="",
        restricted="",
        feedback_status="",
        message="",
        REQUEST=None,
    ):
        """Edits the properties"""
        if title:
            self.title = title
        if feedbacktext:
            feedbacktext = ensure_text(feedbacktext)
            tmp = StringIO(feedbacktext)
            convs = getattr(self.getPhysicalRoot(), constants.CONVERTERS_ID, None)
            # if Local Conversion Service is down
            # the next line of code will raise an exception
            # because we don't want to save unsecure html
            sanitizer = convs["safe_html"]
            self.feedbacktext = sanitizer.convert(tmp, sanitizer.id).text
        if content_type:
            self.content_type = content_type
        if document_id != "None":
            self.document_id = document_id
        if feedback_status:
            self.feedback_status = feedback_status
        if message:
            self.message = message

        if applyRestriction:
            if restricted:
                self.manage_restrictFeedback()
            else:
                self.manage_unrestrictFeedback()
        notify(ObjectModifiedEvent(self))
        if REQUEST is not None:
            REQUEST.RESPONSE.redirect("index_html")

    def sanitize_html(self, html):
        """Sanitizes HTML."""
        tmp = StringIO(ensure_text(html))
        convs = getattr(self.getPhysicalRoot(), constants.CONVERTERS_ID, None)
        sanitizer = convs["safe_html"]
        return sanitizer.convert(tmp, sanitizer.id).text

    @zpublish(False)
    def set_html_feedback(self, content, metadata):
        """Sets HTML feedback."""

        raw_content = ensure_bytes(content)
        text_content = ensure_text(content)
        filename = ensure_text(metadata.get("filename") or "")
        content_type = ensure_text(
            metadata.get("content_type") or metadata.get("content-type") or "text/html"
        )
        if len(raw_content) > constants.FEEDBACKTEXT_LIMIT or filename:
            filename = filename or "qa-output"
            with tempfile.TemporaryFile() as tmp:
                tmp.write(raw_content)
                tmp.seek(0)
                if not self.unrestrictedTraverse(filename, None):
                    self.manage_uploadFeedback(tmp, filename=filename)
                else:
                    self.manage_uploadAttFeedback(filename, tmp)
            fb_attach = self.unrestrictedTraverse(filename)
            fb_attach.data_file.content_type = content_type
            if filename == "qa-output":
                self.feedbacktext = (
                    "Feedback too large for inline display; "
                    '<a href="{}/view">see attachment</a>.'.format(filename)
                )
                self.content_type = "text/html"
        else:
            self.feedbacktext = text_content
            self.content_type = content_type

    def deserialize_html_feedback(self, value):
        """Deserializes HTML feedback."""
        # {
        #     "data": "",
        #     "content-type": "text/html",
        #     "filename": "qa-output",
        #     "encoding": "base64"
        # }
        kwargs = {}
        if isinstance(value, dict):
            if "content-type" in value:
                kwargs["content_type"] = ensure_text(value["content-type"])
            if "filename" in value:
                kwargs["filename"] = ensure_text(value["filename"])
            if "encoding" in value:
                value = value.get("data", "").decode(value["encoding"])
            else:
                value = value.get("data", "")
        return value, kwargs

    security.declareProtected(change_feedback, "edit")

    def edit(self):
        """Edits the properties of the feedback.
        To be used by the FME"""
        VALID_ATTRS_MAP = {
            "title": "title",
            "feedback-data": "feedbacktext",
            "content_type": "content_type",
            "document_id": "document_id",
            "feedback_status": "feedback_status",
            "message": "message",
        }
        history = {}
        accept = self.REQUEST.environ.get("HTTP_ACCEPT")
        if accept == "application/json":
            if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
                alsoProvides(
                    self.REQUEST,
                    plone.protect.interfaces.IDisableCSRFProtection,
                )
            self.REQUEST.RESPONSE.setHeader("Content-Type", "application/json")
            res = {}
            data = json.loads(self.REQUEST.get("BODY") or "{}")
            if not isinstance(data, dict):
                res["result"] = "Fail"
                res["message"] = "Malformed body"

            for attr in list(VALID_ATTRS_MAP.keys()):
                history[VALID_ATTRS_MAP[attr]] = getattr(self, VALID_ATTRS_MAP[attr])
                if attr in data:
                    try:
                        if attr == "feedback-data":
                            for s_data in data[attr]:
                                html, kwargs = self.deserialize_html_feedback(s_data)
                                self.set_html_feedback(html, kwargs)
                        else:
                            setattr(self, attr, data[attr])
                    except Exception as e:
                        err_msg = "Error while setting %s: %s" % (attr, e)
                        logger.exception(err_msg)
                        res["result"] = "Fail"
                        res["message"] = err_msg
                        return json.dumps(res)
            history["author"] = self.author
            self.author = self.REQUEST.AUTHENTICATED_USER.getUserName()
            notify(ObjectModifiedEvent(self))
            self.add_to_history(history)
            res["result"] = "Success"
            res["message"] = "Feedback updated"
            return json.dumps(res, indent=4)
        else:
            self.REQUEST.RESPONSE.redirect(EDIT_FEEDBACK_FORM_URL % self.absolute_url())

    def _history(self, create=True):
        if getattr(self, "__history", None) is not None:
            return self.__history

        annotations = IAnnotations(self)
        history = annotations.get(ANNOTATION_KEY, None)
        if history is None and create:
            history = annotations.setdefault(ANNOTATION_KEY, BTree())
        if history is not None:
            self.__history = history
            return self.__history

    def get_history(self):
        history = self._history(create=False)
        return history

    def add_to_history(self, history):
        annotations = self._history()
        annotations.insert(DateTime().HTML4(), history)

    @property
    def author(self):
        return getattr(self, "_author", "Original author")

    @author.setter
    def author(self, value):
        self._author = value

    security.declareProtected(change_feedback, "manage_uploadFeedback")

    @refuse_when_frozen
    def manage_uploadFeedback(self, file="", REQUEST=None, filename=None):
        """Upload an attachment to a feedback.
        FIXME: Misnamed method name
        """
        if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
            if REQUEST:
                alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        if filename is None:
            filename = RepUtils.getFilename(file.filename)
        engine = self.getEngine()
        engine.AVService.scan(file)
        add_OfsBlobFile(self, filename, file)
        if REQUEST:
            REQUEST.RESPONSE.redirect(EDIT_FEEDBACK_FORM_URL % self.absolute_url())

    security.declareProtected(change_feedback, "manage_uploadAttFeedback")

    @refuse_when_frozen
    def manage_uploadAttFeedback(self, file_id="", file="", REQUEST=None):
        """Replace the content of an existing attachment"""
        file_ob = self._getOb(file_id)
        self.getEngine().AVService.scan(file, filename=file_id)
        with file_ob.data_file.open("wb") as f:
            for chunk in RepUtils.iter_file_data(file):
                f.write(chunk)
        if REQUEST:
            REQUEST.RESPONSE.redirect(EDIT_FEEDBACK_FORM_URL % self.absolute_url())

    security.declareProtected(change_feedback, "manage_deleteAttFeedback")

    @refuse_when_frozen
    def manage_deleteAttFeedback(self, file_id="", REQUEST=None):
        """Delete an attachment
        FIXME: Why is the 'go' parameter not an method argument?   !#&%!!
        """
        if REQUEST is not None:
            p_action = REQUEST.get("go", "")
            if p_action == "Delete":
                self.manage_delObjects(file_id)
            REQUEST.RESPONSE.redirect(EDIT_FEEDBACK_FORM_URL % self.absolute_url())

    def renderFeedbacktext(self):
        feedbacktext = ensure_text(self.feedbacktext)
        source = with_i18n_messages(feedbacktext)
        if not is_safe_to_compile(source):
            return feedbacktext
        pt = ZopePageTemplate(self.id + "_tmp")
        pt.write(source)
        try:
            result = pt.__of__(self)()
        except Exception:
            result = feedbacktext
            logger.warning(
                "Unable to render feedbacktext with translations: {}".format(
                    self.absolute_url()
                )
            )
        return result

    security.declareProtected("View", "feedback_frame")

    @zpublish(False)
    def feedback_frame(self):
        """The frame the HTML of the feedback is shown in on its page."""
        return RepUtils.framed_page_frame(
            self, self.absolute_url() + "/framed_content", title="Feedback"
        )

    security.declareProtected("View", "framed_content")

    def framed_content(self, REQUEST):
        """The HTML of the feedback, as the page its frame shows (in BDR with
        the messages translated)."""
        if self.getEngine().getDeploymentType() == "BDR":
            text = ensure_text(self.renderFeedbacktext())
        else:
            text = ensure_text(self.feedbacktext)
        # its links as on the page of the feedback
        start, end = RepUtils.framed_page(self, self.absolute_url() + "/")
        RepUtils.set_framed_page_headers(REQUEST.RESPONSE)
        return start + text + end

    security.declareProtected("View", "compileFeedbacktext")

    def compileFeedbacktext(self, REQUEST):
        """If the feedbacktext has another content type than plain text or
        HTML, it will be displayed separately on this page
        """
        response = REQUEST.RESPONSE
        response.setHeader("Content-type", self.content_type)
        RepUtils.set_file_security_headers(response, self.content_type)
        # the publisher encodes it with the charset of the type
        return ensure_text(self.feedbacktext)

    @zpublish(False)
    def getActivityDetails(self, p_attribute):
        """returns the activity's description"""
        l_process = self.unrestrictedTraverse(self.getParentNode().process_path)
        return getattr(getattr(l_process, self.activity_id), p_attribute)

    security.declareProtected("View", "get_owner")

    def get_owner(self, *args, **kwargs):
        return self.getOwner(*args, **kwargs)

    security.declareProtected("Change Envelopes", "manage_restrictFeedback")

    def manage_restrictFeedback(self, REQUEST=None):
        """Restrict access to this feedback"""
        self.manage_restrict(ids=[self.id])
        if REQUEST:
            return self.messageDialog(
                message="File restricted to public.",
                action=REQUEST["HTTP_REFERER"],
            )

    security.declareProtected("Change Envelopes", "manage_unrestrictFeedback")

    def manage_unrestrictFeedback(self, REQUEST=None):
        """Remove access restriction for this feedback"""
        self.manage_unrestrict(ids=[self.id])
        if REQUEST:
            return self.messageDialog(
                message="Document released to public.",
                action=REQUEST["HTTP_REFERER"],
            )

    @RepUtils.manage_as_owner
    def unrestrict_feedback(self):
        """Remove access restriction for this feedback.
        To be called by Applications.
        """
        self.manage_unrestrict(ids=[self.id])

    @RepUtils.manage_as_owner
    def restrict_feedback(self):
        """Restrict access to this feedback.
        To be called by Applications
        """
        self.manage_restrict(ids=[self.id])

    security.declarePublic("isRestricted")

    def isRestricted(self):
        """Returns True if the feedback is restricted, False otherwise"""
        return not self.acquiredRolesAreUsedBy("View")

    security.declareProtected("View", "index_html")
    index_html = PageTemplateFile("zpt/feedback/index", globals())

    security.declareProtected(change_feedback, "manage_editFeedbackForm")
    manage_editFeedbackForm = PageTemplateFile("zpt/feedback/edit", globals())

    security.declareProtected(change_feedback, "manage_uploadAttFeedbackForm")
    manage_uploadAttFeedbackForm = PageTemplateFile("zpt/feedback/uploadatt", globals())

    security.declareProtected(change_feedback, "manage_deleteAttFeedbackForm")
    manage_deleteAttFeedbackForm = PageTemplateFile("zpt/feedback/deleteatt", globals())

    security.declareProtected("View", "rdf")

    def rdf(self, REQUEST):
        """Returns the feedback data in RDF format.
        This will include parsing the XHTML reply from XMLCONV.
        Note that the metadata is already provided by then envelope rdf.
        If feedback is restricted the 'View' permission flag is removed.
        """
        REQUEST.RESPONSE.setHeader("content-type", "application/rdf+xml; charset=utf-8")
        engine = self.getEngine()
        http_res = getattr(engine, "exp_httpres", False)
        # if not self.canViewContent():
        #    raise Unauthorized, "Envelope is not available"

        res = []

        res.append('<?xml version="1.0" encoding="utf-8"?>')
        res.append('<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"')
        res.append(' xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"')
        res.append(' xmlns:dct="http://purl.org/dc/terms/"')
        res.append(' xmlns:cr="http://cr.eionet.europa.eu/ontologies/contreg.rdf#"')
        res.append(' xmlns="http://rod.eionet.europa.eu/schema.rdf#">')

        res.append(
            '<rdf:Description rdf:about="%s">'
            % RepUtils.xmlEncode(parse_uri(self.absolute_url(), http_res))
        )
        res.append("</rdf:Description>")
        res.append("</rdf:RDF>")
        return "\n".join(res)


InitializeClass(ReportFeedback)
