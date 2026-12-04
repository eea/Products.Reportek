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
# Miruna Badescu, Finsiel Romania


# ZCatalog
DEFAULT_CATALOG = "Catalog"

# The meta_type of the content classes. The classes define it and the code that
# looks for them by it (the catalog, objectValues, ...) uses the same constants
METATYPE_COLLECTION = "Report Collection"
METATYPE_ENVELOPE = "Report Envelope"
METATYPE_DOCUMENT = "Report Document"
METATYPE_FEEDBACK = "Report Feedback"
METATYPE_HYPERLINK = "Report Hyperlink"
METATYPE_FEEDBACK_COMMENT = "Report Feedback Comment"
METATYPE_REFERRAL = "Repository Referral"
METATYPE_BLOB_FILE = "File (Blob)"
METATYPE_QASCRIPT = "QAScript"
# the OpenFlow workflow objects
METATYPE_WORKITEM = "Workitem"
METATYPE_ACTIVITY = "Activity"
METATYPE_PROCESS = "Process"
METATYPE_TRANSITION = "Transition"

CONTENT_TYPE_HTML = "text/html"
CONTENT_TYPE_XML = "text/xml"
CONTENT_TYPE_JSON = "application/json"

ACL_USERS_PATH = "/acl_users/"

# the label of the role of the Reporter that is the owner of a collection (BDR)
REPORTER_OWNER_ROLE = "Reporter (Owner)"

# ids of Root objects
# The name of the engine is hardcoded in DTML files
ENGINE_ID = "ReportekEngine"
FEEDBACKTEXT_LIMIT = 1024 * 16  # 16KB
WORKFLOW_ENGINE_ID = "WorkflowEngine"
CONVERTERS_ID = "Converters"
QAREPOSITORY_ID = "QARepository"
DATAFLOW_MAPPINGS = "DataflowMappings"
APPLICATIONS_FOLDER_ID = "Applications"
REPORTEK_UTILITIES = "ReportekUtilities"
REGISTRY = "portal_registry"
REGISTRY_MANAGEMENT = "european_registry"
REPORTEK_API = "api"
ECAS_ID = "eCas"
MIGRATION_ID = "Migrations"
CUSTOM_DFLOWS = "custom_dflows.py"

DF_URL_PREFIX = "http://rod.eionet.europa.eu/obligations/"

# remote servers
WEBQ_XML_REPOSITORY = "http://cdr.eionet.europa.eu/xmlexports/groundwater/"

CONTENT_TYPES = {
    "application/zip": ".zip",
    "image/png": ".png",
    "application/vnd.google-earth.kml+xml": ".kml",
}

# Mime-types ignored by sentry logger
IGNORED_MIME_TYPES = [
    "application/octet-stream",
    "text/plain",
]

# ReportekEngine.workflow_role_check: when users act on a workflow step
# directly, whether their roles are checked against the step's pull and push
# roles (administrative actions: managers only), and whether QA results come
# from one of ReportekEngine.qa_service_accounts
WORKFLOW_ROLE_CHECK_OFF = "off"
WORKFLOW_ROLE_CHECK_LOG = "log"
WORKFLOW_ROLE_CHECK_ENFORCE = "enforce"
WORKFLOW_ROLE_CHECK_MODES = (
    WORKFLOW_ROLE_CHECK_OFF,
    WORKFLOW_ROLE_CHECK_LOG,
    WORKFLOW_ROLE_CHECK_ENFORCE,
)
