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


"""EnvelopeRemoteServicesManager

This class which Envelope subclasses from handles the integration with
remote systems (GDEM, UNS, etc.)

"""

import html
import logging
import re
import secrets

import plone.protect.interfaces
import transaction
from AccessControl import ClassSecurityInfo, Unauthorized

# Zope imports
from AccessControl.class_init import InitializeClass
from zExceptions import NotFound
from zope.interface import alsoProvides

from Products.PageTemplates.PageTemplateFile import PageTemplateFile

# Product specific imports
from Products.Reportek import RepUtils
from Products.Reportek.constants import (
    ENGINE_ID,
    CONTENT_TYPE_HTML,
    CONTENT_TYPE_XML,
    METATYPE_DOCUMENT,
)
from Products.Reportek import qa
from Products.Reportek.Document import Document
from Products.Reportek.exceptions import EnvelopeReleasedException
from Products.Reportek.permissions import change_envelopes

logger = logging.getLogger("Reportek")

# the output of the QA scripts a user last ran, in the session of the user,
# until the frame of the page that shows it loads it (as note_text):
# (token, content type, output)
QA_RESULT_KEY = "reportek_qa_result"


class EnvelopeRemoteServicesManager:
    """This class which Envelope subclasses from handles the integration
    with various remote systems (GDEM, UNS, etc.)
    """

    security = ClassSecurityInfo()
    webq_xml_pat = re.compile(r"(?P<base>.+__\d+)(?P<additional>\.\d+)?\.xml")

    security.declareProtected("View", "hasSpecificFile")

    def hasSpecificFile(self, schema):
        """Checks if an envelope has an XML file with certain schema"""
        return len(
            [
                x
                for x in self.objectValues(METATYPE_DOCUMENT)
                if x.xml_schema_location == schema
            ]
        )

    # duplicate function - check where it is called and remove
    security.declarePublic("hasFilesForSchema")

    def hasFilesForSchema(self, p_schema_url):
        """If a values was provided for the p_schema_url, determine whether
        there are XML files in the envelope with a certain schema.
        Otherwise checks if there are any files at all
        """
        l_list = [
            x
            for x in self.objectValues(METATYPE_DOCUMENT)
            if x.xml_schema_location == p_schema_url
        ]
        return len(l_list)

    security.declareProtected("View", "getFilesForSchema")

    def getFilesForSchema(self, schema_uri):
        """Return a list of Documents names in this envelope that are bound
        to the schema_uri.
        """
        return [
            doc
            for doc in self.objectValues(Document.meta_type)
            if doc.xml_schema_location == schema_uri
        ]

    security.declarePublic("getNextDocId")

    def getNextDocId(self, schema_uri=None, baseName=None):
        """Find an available name for a document inside this envelope.
        Could be a new document per schema or another document (multilang)
        for a schema that already has some documents.
        schema_uri - give a name in the familly of this schema
        baseName - use this as a base for naming the document, otherwise
        envelope id will be used
        """
        if not baseName:
            baseName = self.id
        else:
            baseName = RepUtils.cleanup_id(baseName)
            if len(baseName) < 3:
                baseName = self.id

        docs = [doc for doc in self.objectValues(METATYPE_DOCUMENT)]
        # first file
        if not docs:
            return "%s__1.xml" % baseName

        docNames = [doc.id for doc in docs]

        docNamesForSchema = None
        if schema_uri:
            docNamesForSchema = [
                doc.id for doc in docs if doc.xml_schema_location == schema_uri
            ]
        # try to add a document in the name__nn.mm.xml familly
        if docNamesForSchema:
            base = None
            for doc in docNamesForSchema:
                m = self.webq_xml_pat.match(doc)
                if m:
                    base = m.group("base")
                    break
                elif doc.endswith(".xml"):
                    base = doc[:-4]
                    break
            # no naming we know, but there are files for this schema
            if not base:
                base = baseName
            for i in range(1, 1000):
                candidate_id = "%s.%d.xml" % (base, i)
                if candidate_id not in docNames:
                    return candidate_id
            raise IndexError("More than 1000 schemas in a mapping")

        else:
            # No other files for this schema, but there are files whatsoever
            for i in range(1, 1000):
                candidate_id = "%s__%d.xml" % (baseName, i)
                if candidate_id not in docNames:
                    return candidate_id
            raise IndexError("More than 1000 schemas in a mapping")

    ##################################################
    # QA service
    ##################################################

    security.declareProtected("View", "canRunQAOnFiles")

    def canRunQAOnFiles(self):
        """Returns a list of QA script labels
        which can be manually run against the contained XML files
        """
        return qa.can_run_qa_on_files(self, self.objectValues(METATYPE_DOCUMENT))

    security.declareProtected("View", "note")
    note = PageTemplateFile("zpt/envelope/note", globals())

    @staticmethod
    def _is_published(REQUEST, name):
        """Whether the method name is the one the request publishes, not one
        a page calls."""
        return getattr(REQUEST.get("PUBLISHED", None), "__name__", None) == name

    def _qa_result_frame(self, REQUEST, content_type, output):
        """Keep the output of the QA scripts the user ran in the session of
        the user, in place of the one before, and return the frame that shows
        it (qa_result)."""
        token = secrets.token_urlsafe(16)
        REQUEST.SESSION.set(
            QA_RESULT_KEY, (token, content_type or CONTENT_TYPE_HTML, output)
        )
        return RepUtils.framed_page_frame(
            self,
            "%s/qa_result?token=%s" % (self.absolute_url(), token),
            title="QA result",
        )

    security.declareProtected("View", "qa_result")

    def qa_result(self, token="", REQUEST=None):
        """The output of QA scripts the user ran, as the page the frame of
        the page of their result shows."""
        kept = REQUEST.SESSION.get(QA_RESULT_KEY, None)
        if not kept or not secrets.compare_digest(str(token), kept[0]):
            raise NotFound("This QA result has expired, run the QA again.")
        # shown once, as the page of the result
        REQUEST.SESSION.set(QA_RESULT_KEY, None)
        _, content_type, output = kept
        response = REQUEST.RESPONSE
        if content_type.startswith(CONTENT_TYPE_HTML):
            start, end = RepUtils.framed_page(self, self.absolute_url() + "/")
            RepUtils.set_framed_page_headers(response)
            if isinstance(output, bytes):
                output = output.decode("utf-8", "replace")
            return start + output + end
        response.setHeader("Content-Type", content_type)
        RepUtils.set_file_security_headers(response, content_type)
        return output

    security.declareProtected("View", "runQAScript")

    def runQAScript(self, p_file_url, p_script_id, REQUEST, return_inline=0):
        """Runs the QA script with the specified id against
        the source XML file
        This method can be only called from the browser and the result is
        displayed in a temporary page or, in case 'return_inline' is not
        false, the result is a string
        """
        # only when the engine allows it (qa_return_inline), ignored if not
        engine = getattr(self, ENGINE_ID, None)
        return_inline = return_inline not in (0, "0", "", None, False) and bool(
            getattr(engine, "qa_return_inline", False)
        )
        l_qa_app = qa.get_qa_application(self)
        if not l_qa_app:
            if return_inline:
                return "System error."
            REQUEST.SESSION.set("note_content_type", CONTENT_TYPE_HTML)
            REQUEST.SESSION.set("note_title", "Error")
            REQUEST.SESSION.set("note_text", "The operation could not be completed.")
            REQUEST.RESPONSE.redirect("note")
            return
        try:
            l_file_id, l_tmp = qa.run_qa_script(self, p_file_url, p_script_id)
            if not l_tmp:
                REQUEST.SESSION.set("note_content_type", CONTENT_TYPE_HTML)
                REQUEST.SESSION.set("note_title", "Error")
                REQUEST.SESSION.set(
                    "note_text",
                    """QA Service returned an empty result running """
                    """script_id: {}, for file: {}.""".format(
                        html.escape(p_script_id), html.escape(p_file_url)
                    ),
                )
                REQUEST.RESPONSE.redirect("note")
            else:
                if return_inline:
                    if self._is_published(REQUEST, "runQAScript"):
                        # the output, on a page of its own
                        content_type = l_tmp[0] or CONTENT_TYPE_HTML
                        REQUEST.RESPONSE.setHeader("Content-Type", content_type)
                        RepUtils.set_file_security_headers(
                            REQUEST.RESPONSE, content_type
                        )
                    return l_tmp[1].data
                REQUEST.SESSION.set("note_content_type", CONTENT_TYPE_HTML)
                if l_file_id != "xml":
                    REQUEST.SESSION.set(
                        "note_title", "QA result for file %s" % l_file_id
                    )
                else:
                    REQUEST.SESSION.set("note_title", "QA result for envelope")
                REQUEST.SESSION.set(
                    "note_tip",
                    """This page is only temporary. The page URL address """
                    """can not be used as a reference to the result. <br />"""
                    """<br />Please use the "<em>File >> Save As</em>" """
                    """option within your browser to save the """
                    """validation results.""",
                )
                REQUEST.SESSION.set(
                    "note_text",
                    self._qa_result_frame(REQUEST, l_tmp[0], l_tmp[1].data),
                )
                REQUEST.RESPONSE.redirect("note")
        except Unauthorized:
            raise
        except Exception as err:
            l_err = html.escape(str(err))
            if return_inline:
                msg = (
                    """The operation could not be completed because """
                    """of the following error: %s""" % l_err
                )
                return msg
            REQUEST.SESSION.set("note_content_type", CONTENT_TYPE_HTML)
            REQUEST.SESSION.set("note_title", "Error")
            REQUEST.SESSION.set(
                "note_text",
                """The operation could not be completed because of """
                """the following error: %s""" % l_err,
            )
            REQUEST.RESPONSE.redirect("note")

    security.declareProtected("View", "runQAScripts")

    def runQAScripts(self, REQUEST):
        """Runs multiple QA scripts with the specified file ids
        This method can be only called from the browser and the result is
        displayed in a temporary page

        Parameters in query string:
        |   file_url1=script_id11,script_id12&...
        This function assumes that all qa results have the same
        content type: 'text/html'
        """
        l_qa_app = qa.get_qa_application(self)

        # extract the file ids and scripts from the REQUEST
        l_files_dict = {}
        for l_file, l_scripts in list(REQUEST.form.items()):
            l_files_dict[l_file] = l_scripts.split(",")
        if len(list(l_files_dict.keys())) == 0 or not l_qa_app:
            REQUEST.SESSION.set("note_content_type", CONTENT_TYPE_HTML)
            REQUEST.SESSION.set("note_title", "Error in QA service")
            REQUEST.SESSION.set(
                "note_text",
                "The quality assessment operation could not be completed.",
            )
            REQUEST.RESPONSE.redirect("note")
            return

        try:
            l_res = []
            for l_file, l_scripts in list(l_files_dict.items()):
                l_file_id = l_file.split("/")[-1]
                l_res.append(
                    "<h2>QA results for file %s</h2><hr />" % html.escape(l_file_id)
                )
                for l_script in l_scripts:
                    l_f, l_d = qa.run_qa_script(self, l_file, l_script)
                    l_res.append(l_d[1].data)

            REQUEST.SESSION.set("note_content_type", CONTENT_TYPE_HTML)
            REQUEST.SESSION.set("note_title", "Quality assessment results")
            REQUEST.SESSION.set(
                "note_tip",
                'This page is only temporary. The page url address can not\
                 be used as a reference to the result. <br /><br />\
                 Please use the "<em>File >> Save As</em>" option within\
                  your browser to save the validation results.',
            )
            REQUEST.SESSION.set(
                "note_text",
                self._qa_result_frame(REQUEST, CONTENT_TYPE_HTML, " ".join(l_res)),
            )
            REQUEST.RESPONSE.redirect("note")

        except Unauthorized:
            raise
        except Exception:
            REQUEST.SESSION.set("note_content_type", CONTENT_TYPE_HTML)
            REQUEST.SESSION.set("note_title", "Error in QA service")
            REQUEST.SESSION.set(
                "note_text",
                "The quality assessment operation could not be completed.",
            )
            REQUEST.RESPONSE.redirect("note")

    ##################################################
    # Remote applications functions
    ##################################################

    security.declareProtected("View", "getDocumentsForRemoteService")

    def getDocumentsForRemoteService(self):
        """Finds all Report Documents of type XML that have to begin/complete
        a remote operation
        Returns the dictionary of {xml_schema_location:[URL_file]}
        """

        def parse_uri(uri, replace=False):
            """Use only http uris if QA http resources is checked in
            ReportekEngine props
            """
            if replace:
                new_uri = uri.replace("https://", "http://")
                logger.info(
                    "Original uri: %s has been replaced with uri: %s" % (uri, new_uri)
                )
                uri = new_uri
            return uri

        l_res = {}
        engine = self.getEngine()
        http_res = getattr(engine, "qa_httpres", False)
        l_valid_schemas = self.getDataflowMappingsContainer().getSchemasForDataflows(
            self.dataflow_uris
        )
        for docu in self.objectValues(METATYPE_DOCUMENT):
            if docu.xml_schema_location:
                schema_locations = docu.xml_schema_location.split(" ")
                schema_locations.append(docu.xml_schema_location)
                for schema in schema_locations:
                    if (
                        docu.content_type == CONTENT_TYPE_XML
                        and schema
                        and (schema in l_valid_schemas or not l_valid_schemas)
                    ):
                        l_key = str(schema)
                        if l_key in l_res:
                            l_res[l_key].append(
                                parse_uri(RepUtils.service_url(docu), http_res)
                            )
                        else:
                            l_res[l_key] = [
                                parse_uri(RepUtils.service_url(docu), http_res)
                            ]
        # add the envelope 'xml' method for each obligation
        for l_dataflow in self.dataflow_uris:
            l_res[l_dataflow] = [
                parse_uri(RepUtils.service_url(self), http_res) + "/xml"
            ]
        return l_res

    security.declareProtected("Use OpenFlow", "triggerApplication")

    def triggerApplication(self, p_workitem_id, REQUEST=None):
        """Triggers remote applications"""
        app_path = self.getApplicationUrl(p_workitem_id)
        app_ob = self.restrictedTraverse(app_path)
        l_res = app_ob.__of__(self).callApplication(p_workitem_id, REQUEST)

        # returns the result just to be able to see the result in a browser
        # if something goes wrong
        return l_res

    # not called by any client; the QA results come through forwardState
    security.declarePrivate("triggerApplicationPayload")

    def triggerApplicationPayload(self, p_workitem_id, payload=None, REQUEST=None):
        """Triggers remote applications"""
        app_path = self.getApplicationUrl(p_workitem_id)
        app_ob = self.restrictedTraverse(app_path)
        l_res = app_ob.__of__(self).callApplication(p_workitem_id, payload, REQUEST)

        # returns the result just to be able to see the result in a browser
        # if something goes wrong
        return l_res

    ##################################################
    # WebQ integration functions
    ##################################################

    security.declareProtected(change_envelopes, "webqKeepAlive")

    def webqKeepAlive(self):
        """This is used by webq to keep user logged in.
        Webq has all the browser request context we have, because the webq link
        is part of the same domain as BDR. Apache forwards the call to webq
        domain, keeping all the context (cookies). When webq calls this api,
        with the BDR specific cookies attached a login check will be made by
        PAS, refreshing the ZCacheable TTL for this user if he is logged in.
        302 will be returned otherwise (to the login page).
        """
        return ""

    # Protected by the same permission as for adding Report Documents
    security.declareProtected(change_envelopes, "saveXML")

    def saveXML(
        self,
        file_id,
        file,
        schema_url="",
        title="",
        applyRestriction="",
        restricted="",
        REQUEST="",
    ):
        """Saves the XML file modified by the WebQ as Report Document
        Called by HTTP
        For now, the return values are file_id- success and
        0 - something went wrong, but
        they could be detailed with error codes and values
        """
        if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
            if REQUEST:
                alsoProvides(REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        if self.released:
            raise EnvelopeReleasedException(
                "Envelope is released.\
                                             The document cannot be saved."
            )
        try:
            if file_id in self.objectIds():
                # the file will be replaced
                l_file = self._getOb(file_id)
                savepoint = transaction.savepoint()
                try:
                    l_file.manage_file_upload(file=file, content_type=CONTENT_TYPE_XML)
                except Exception as e:
                    savepoint.rollback()
                    raise e
            else:
                # the file will be added
                if not file_id:
                    file_id = RepUtils.generate_id("doc")
                self.manage_addDocument(
                    id=file_id, title=title, file=file, content_type=CONTENT_TYPE_XML
                )
                l_file = self._getOb(file_id)
            # enforce the schema_url attribute - maybe the
            # parser did not detect it at file upload
            if schema_url and l_file.schema_url != schema_url:
                l_file.schema_url = schema_url
            if applyRestriction:
                if restricted == "1":
                    self.manage_restrict([file_id], None)
                elif restricted == "0":
                    self.manage_unrestrict([file_id], None)
            REQUEST.RESPONSE.setHeader("Content-Type", "text/plain")
            REQUEST.RESPONSE.write(("1" + file_id).encode("utf-8"))
            return "1"
        except Exception as err:
            REQUEST.RESPONSE.setHeader("Content-Type", "text/plain")
            REQUEST.RESPONSE.write(("0" + str(err)).encode("utf-8"))
            return "0"

    security.declareProtected("View", "getXMLFiles")

    def getXMLFiles(self):
        """Returns a list of the XML files in this envelope.
        The return value is a struct where the key is the schemaurl and
        the value is a list of structs containing fileurls and file-titles
        """
        l_ret_dict = {}
        for l_doc in self.objectValues(METATYPE_DOCUMENT):
            if l_doc.content_type == CONTENT_TYPE_XML and l_doc.xml_schema_location:
                if l_doc.xml_schema_location in l_ret_dict:
                    l_ret_dict[str(l_doc.xml_schema_location)].append(
                        (l_doc.absolute_url(), l_doc.title_or_id())
                    )
                else:
                    l_ret_dict[str(l_doc.xml_schema_location)] = [
                        (l_doc.absolute_url(), l_doc.title_or_id())
                    ]
        return l_ret_dict

    security.declareProtected("View", "getXMLSchemas")

    def getXMLSchemas(self):
        """Gets all the schemas from the contained XML files"""
        l_dict = {}
        l_list = [
            x.xml_schema_location
            for x in self.objectValues(METATYPE_DOCUMENT)
            if x.xml_schema_location != ""
        ]
        # remove duplicates
        for l_item in l_list:
            l_dict[l_item] = ""
        return list(l_dict.keys())

    security.declareProtected(change_envelopes, "getValidXMLSchemas")

    def getValidXMLSchemas(self, web_form_only=False):
        """The purpose is to know if to put an edit button and a record in
        'view as...' select next to XML files
        """
        mappings_c = self.getDataflowMappingsContainer()
        return mappings_c.getSchemasForDataflows(
            self.dataflow_uris, web_form_only=web_form_only
        )

    security.declareProtected(change_envelopes, "get_webform_for_schema")

    def get_webform_for_schema(self, schema):
        mappings_c = self.getDataflowMappingsContainer()
        wf_cust = mappings_c.get_webform_url_for_schema(
            schema, self.dataflow_uris, web_form_only=True
        )
        return wf_cust or self.getEngine().webq_before_edit_page

    security.declareProtected(change_envelopes, "getWebQ_BeforeEditForm_URL")

    def getWebQ_BeforeEditForm_URL(self, schema=None, custom_params=False):
        """Retrieves the URL to the edit for of the XML file - if any"""
        attributes = {
            "instance": self.absolute_url(),
            "envelope": self.absolute_url(),
            "schema": schema,
            "obligation": self.dataflow_uris[0],
            "language": "En",
            "companyId": self.company_id,
            "countrycode": (
                self.getCountryCode(self.country)
                if getattr(self, "country", "")
                else None
            ),
            "file_id": "",
            "file_url": "",
        }
        if schema:
            sch_files = self.getFilesForSchema(schema)
            if sch_files:
                attributes["file_id"] = sch_files[0].id
                attributes["file_url"] = sch_files[0].absolute_url()

        form_url = self.get_webform_for_schema(schema).format(**attributes)
        if custom_params:
            return form_url.split("?")[0]
        return form_url

    security.declareProtected(change_envelopes, "getWebQ_MenuEnvelope_URL")

    def getWebQ_MenuEnvelope_URL(self):
        """Retrieves the URL to the edit for of the XML file - if any"""
        return self.getEngine().webq_envelope_menu


# Initialize the class in order the security assertions be taken into account
InitializeClass(EnvelopeRemoteServicesManager)
