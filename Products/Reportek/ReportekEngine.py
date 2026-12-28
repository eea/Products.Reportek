# -*- coding: utf-8 -*-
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
# Daniel Bărăgan, Eau de Web

import base64
import importlib
import json
import logging
import os
import socket
import tempfile
import xmlrpc.client
from collections import OrderedDict
from copy import copy, deepcopy
from io import BytesIO
from operator import itemgetter
from time import localtime, strftime, time
from urllib.parse import urlencode, urlparse
from xmlrpc.client import Fault as XMLRPCFault
from zipfile import ZIP64_LIMIT, ZIP_DEFLATED, ZipFile, ZipInfo

import plone.protect.interfaces
from plone.protect import CheckAuthenticator
import requests
import transaction
import xlwt
from AccessControl import ClassSecurityInfo, SpecialUsers, getSecurityManager
from AccessControl.class_init import InitializeClass
from AccessControl.Permissions import view, view_management_screens
from AccessControl.SecurityManagement import (
    newSecurityManager,
    setSecurityManager,
)
from App.Common import package_home
from BTrees.OOBTree import OOBTree
from DateTime import DateTime

# Zope imports
from OFS.Folder import Folder
from plone.memoize import ram
from zExceptions import BadRequest, Unauthorized
from ZPublisher import zpublish
from ZODB.PersistentList import PersistentList
from ZODB.PersistentMapping import PersistentMapping
from zope.component import getUtility
from zope.i18n.interfaces import II18nAware, INegotiator
from zope.i18n.negotiator import normalize_lang
from zope.interface import alsoProvides, implementer

import Products
from zope.event import notify
from Products.Five import BrowserView
from Products.Five.browser.pagetemplatefile import ViewPageTemplateFile
from Products.PageTemplates.PageTemplateFile import PageTemplateFile
from Products.Reportek import RegistryCache
from Products.Reportek.BdrAuthorizationMiddleware import (
    BdrAuthorizationMiddleware,
)
from Products.Reportek.clamav import AVService
from Products.Reportek.clamav import DEFAULT_MAX_FILE_SIZE as DEFAULT_CLAM_MAX_FILE_SIZE
from Products.Reportek.constants import (
    CONTENT_TYPE_JSON,
    DEFAULT_CATALOG,
    ECAS_ID,
    METATYPE_COLLECTION,
    METATYPE_DOCUMENT,
    METATYPE_ENVELOPE,
)
from Products.Reportek.ContentRegistryPingger import ContentRegistryPingger
from Products.Reportek.RegistryManagement import (
    BDRRegistryAPI,
    FGASRegistryAPI,
    lookup_stats,
    prefetch_requests,
)
from Products.Reportek.events import LocalRolesChangedEvent
from Products.Reportek.RepUtils import getToolByName, safe_redirect_url
from Products.Reportek.permissions import audit_envelopes

# product imports
from . import RepUtils, constants
from .config import DEPLOYMENT_BDR, DEPLOYMENT_CDR, REPORTEK_DEPLOYMENT
from .CountriesManager import CountriesManager
from .DataflowsManager import DataflowsManager
from .interfaces import IReportekEngine
from .paginator import DiggPaginator, EmptyPage, InvalidPage
from .Toolz import Toolz

__doc__ = """
      Engine for the Reportek Product
      Keeps all the global settings and implements administrative functions
      for the entire site
      Added in the Root folder by product's __init__
"""

logger = logging.getLogger("Reportek")
# the user name Zope gives the user who is not logged in
ANONYMOUS_USER = "Anonymous User"

BDR_ROLE_AUDITOR = "Auditor"
BDR_CLIENT_ROLES = ("ClientFG", "ClientODS", "ClientCARS", "ClientHDV")
BDR_LOCAL_ROLES = (BDR_ROLE_AUDITOR,) + BDR_CLIENT_ROLES

# Only these sorts are limited to the requested window. The catalog orders the
# tied values of the sorts with few distinct values (released, country, actor)
# differently when limited, so they keep the full sort.
WINDOWED_SORT_KEYS = ("reportingdate",)
# Beyond this many rows building the window costs more than the catalog's own
# sort (measured: faster up to about 7000 rows), so deeper pages keep the full
# sort.
WINDOW_MAX_ROWS = 5000


class _OutsideWindow:
    """Stands for a row that is not in the sorted window; it has no attributes,
    so that using it fails instead of returning a wrong row."""

    __slots__ = ()

    def __repr__(self):
        return "<row outside of the sorted window>"


OUTSIDE_WINDOW = _OutsideWindow()


class SortedWindow:
    """The first rows of a sorted catalog result.

    It is as long as the number of matching rows, so that batches and
    paginators know how many pages there are and how many rows the next ones
    have. A Batch also looks at rows after its own, to know where the rows end.
    Those, and the other rows after the sorted window, are OUTSIDE_WINDOW.
    """

    # the rows are catalog brains, as in the lazy results of the catalog
    __allow_access_to_unprotected_subobjects__ = 1

    def __init__(self, rows, length):
        self._rows = rows
        self._length = length

    def __len__(self):
        return self._length

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(self._length))]
        if index < 0:
            index += self._length
        if not 0 <= index < self._length:
            raise IndexError(index)
        if index < len(self._rows):
            return self._rows[index]
        return OUTSIDE_WINDOW


def windowed_search(catalog, window, **query):
    """Search sorted on a key of WINDOWED_SORT_KEYS, sorting only `window` rows.

    The catalog may order the rows sharing a sort value differently depending
    on the limit, so the window is extended to not end inside such a group and
    its rows are ordered by sort value and then by record id. Every window is
    then the start of the same order, and the pages of a listing are
    consistent.
    """
    keys = catalog._catalog.getIndex(query["sort_on"]).documentToKeyMap()
    reverse = query.get("sort_order") in ("reverse", "descending")
    size = max(window, 1)
    while True:
        # one row more than the window to see if its value is shared
        results = catalog.searchResults(sort_limit=size + 1, **query)
        length = getattr(results, "actual_result_count", None)
        rows = list(results)
        length = len(rows) if length is None else length
        if len(rows) <= size or keys.get(rows[size].getRID()) != keys.get(
            rows[size - 1].getRID()
        ):
            break
        size += max(size, 25)
    rows = rows[:size]
    try:
        rows.sort(key=lambda brain: brain.getRID())
        rows.sort(key=lambda brain: keys.get(brain.getRID()), reverse=reverse)
    except TypeError:
        # rows without a sort value cannot be compared; keep the catalog order
        pass
    return SortedWindow(rows, length)


def _group_ecr_content_data(user_ct):
    """Pre-group/sort ECR content for the ecr-collections macro."""
    if not user_ct:
        user_ct = {}
    ct = user_ct.get("ecr", {})
    rw_colls = ct.get("rw", [])
    ro_colls = ct.get("ro", [])
    fgas_audit_envs = ct.get("audit_paths", [])
    audit_colls = user_ct.get("Auditor", [])
    client_colls = user_ct.get("Client", [])

    def _group_by_path(colls, sort_key):
        by_path = OrderedDict()
        for col in sorted(colls, key=sort_key):
            path_key = col.getPhysicalPath()[1]
            by_path.setdefault(path_key, []).append(col)
        return by_path

    # F-Gas: pre-compute company name once per env.
    fgas_with_meta = [(env, env.get_zope_company_meta()[0]) for env in fgas_audit_envs]
    fgas_grouped = {}
    for env, company_name in fgas_with_meta:
        company_key = company_name or "Unknown Company"
        fgas_grouped.setdefault(company_key, []).append(env)

    fgas_by_company = OrderedDict()
    for company_name in sorted(fgas_grouped.keys()):
        envs = fgas_grouped[company_name]
        envs.sort(key=lambda e: e.reportingdate, reverse=True)
        fgas_by_company[company_name] = envs

    return {
        "rw_by_path": _group_by_path(rw_colls, lambda k: k.title_or_id().lower()),
        "ro_by_path": _group_by_path(
            ro_colls,
            lambda k: k.getCountryCode() + k.title_or_id().lower(),
        ),
        "audit_by_path": _group_by_path(audit_colls, lambda k: k.title_or_id().lower()),
        "client_by_path": _group_by_path(
            client_colls, lambda k: k.title_or_id().lower()
        ),
        "fgas_by_company": fgas_by_company,
    }


def _zip_info(name):
    """The entry of a zip like ZipFile.write() makes it, with the current time
    and the mode of a file, as ZipFile.open() sets the time to 1980-01-01.
    """
    info = ZipInfo(name, date_time=localtime()[:6])
    info.compress_type = ZIP_DEFLATED
    info.external_attr = 0o100600 << 16
    return info


def _zip_envelope(outzd, env_ob, with_history):
    """Add to the zip, in a folder named as the envelope's title, the
    envelope's documents the user can view and its metadata, README and,
    ``with_history``, history."""
    from . import zip_content

    env_name = env_ob.title
    for doc in env_ob.objectValues(METATYPE_DOCUMENT):
        if getSecurityManager().checkPermission(view, doc):
            _zip_document(outzd, "%s/%s" % (env_name, str(doc.getId())), doc)
    texts = [
        ("metadata.txt", zip_content.get_metadata_content(env_ob)),
        ("README.txt", zip_content.get_readme_content(env_ob)),
    ]
    if with_history:
        texts.append(("history.txt", zip_content.get_history_content(env_ob)))
    for name, content in texts:
        if isinstance(content, str):
            content = content.encode("utf-8")
        outzd.writestr(_zip_info("%s/%s" % (env_name, name)), content)


def _zip_document(outzd, name, doc):
    """Add the file of ``doc`` to the zip as ``name``, as it is read."""
    with doc.data_file.open() as doc_file:
        with outzd.open(
            _zip_info(name),
            "w",
            force_zip64=doc.data_file.size >= ZIP64_LIMIT,
        ) as zip_entry:
            for chunk in RepUtils.iter_file_data(doc_file):
                zip_entry.write(chunk)


def _picked_uris(form):
    """The obligations picked in a lock form."""
    return [
        uri.strip()
        for uri in RepUtils.utConvertToList(form.get("dataflow_uris", []))
        if uri and uri.strip()
    ]


def _drop_empty_values(kwargs):
    """Remove the search parameters that are None or an empty string."""
    for key in [key for key, value in kwargs.items() if value in [None, ""]]:
        del kwargs[key]


@implementer(IReportekEngine, II18nAware)
class ReportekEngine(Folder, Toolz, DataflowsManager, CountriesManager):
    """Stores generic attributes for Reportek"""

    meta_type = "Reportek Engine"
    icon = "++resource++images/converter.gif"

    security = ClassSecurityInfo()

    manage_options = (
        {"label": "View", "action": "index_html"},
        {"label": "Properties", "action": "manage_properties"},
        {"label": "UNS settings", "action": "uns_settings"},
        {"label": "Migrations", "action": "migration_table"},
        {"label": "Obligation locks", "action": "obligation_locks_table"},
        {"label": "Registry cache", "action": "registry_cache"},
    ) + Folder.manage_options[3:]

    _properties = (
        {"id": "title", "type": "string", "mode": "w", "label": "Title"},
        {"id": "webq_url", "type": "string", "mode": "w"},
        {"id": "webq_envelope_menu", "type": "string", "mode": "w"},
        {"id": "webq_before_edit_page", "type": "string", "mode": "w"},
        {"id": "UNS_server", "type": "string", "mode": "w"},
        {"id": "UNS_username", "type": "string", "mode": "w"},
        {"id": "UNS_channel_id", "type": "string", "mode": "w"},
        {"id": "UNS_notification_types", "type": "lines", "mode": "w"},
        {"id": "QA_application", "type": "string", "mode": "w"},
        {"id": "globally_restricted_site", "type": "tokens", "mode": "w"},
    )

    # The URL to the WebQ XML-RPC server
    # Empty means no WebQ available
    webq_url = "http://cdr.eionet.europa.eu/webq/RpcRouter"
    # The URL to the WebQ page which constructs a menu for a specified envelope
    # called via HTTP GET
    webq_envelope_menu = "http://cdr.eionet.europa.eu/webq/WebQMenu"
    # The URL to the WebQ webpage, before the user starts to use the edit form.
    # The purpose is to ask the capabilities of the user webbrowser
    # and what language the form should be in.
    # called via HTTP GET
    webq_before_edit_page = "http://cdr.eionet.europa.eu/webq/WebQEdit"
    # The default QA application used for manual and automatic triggered
    # QA operation
    # If this is empty, this Reportek instance does not have a QA system
    # linked to it
    QA_application = ""
    qa_httpres = False
    # whether runQAScript may return the output of a QA script itself
    # (return_inline), not the page of its result
    qa_return_inline = False
    # whether users acting on workflow steps directly must hold the step's
    # roles: off, log (only report who would be refused) or enforce, the
    # default (an engine keeps the value saved on its properties page)
    workflow_role_check = constants.WORKFLOW_ROLE_CHECK_ENFORCE
    # the accounts the QA service delivers results with; checked as
    # workflow_role_check says
    qa_service_accounts = ()
    exp_httpres = False
    globally_restricted_site = False
    cr_rmq = False
    env_fwd_rmq = False
    env_fwd_rmq_queue = "fwd_envelopes"
    col_sync_rmq = False
    col_sync_rmq_pub = False
    col_role_sync_rmq = False
    if REPORTEK_DEPLOYMENT == DEPLOYMENT_CDR:
        cr_api_url = "http://cr.eionet.europa.eu/ping"
    else:
        cr_api_url = ""
    auth_middleware_url = ""
    bdr_registry_url = ""
    bdr_registry_token = ""
    bdr_registry_obligations = []
    er_fgas_obligations = []
    er_ods_obligations = []
    preliminary_obligations = []
    _locks = None
    er_url = ""
    er_token = ""
    auth_middleware_recheck_interval = 300
    XLS_max_rows = 1000
    clamav_rest_host = ""
    clamd_host = ""
    clamd_port = 3310
    clamd_timeout = None
    # bytes; bigger files are not scanned (see CLAMAV_FAIL_MODE)
    clam_max_file_size = DEFAULT_CLAM_MAX_FILE_SIZE

    def all_meta_types(self, interfaces=None):
        """
        What can you put inside me? Checks if the legal products are
        actually installed in Zope
        """
        types = [
            "Script (Python)",
            "DTML Method",
            "DTML Document",
            "Page Template",
        ]

        l_result = []
        for l_type in Products.meta_types:
            if l_type["name"] in types:
                l_result.append(l_type)
        return l_result

    def __init__(self, webq_url=""):
        """constructor"""
        DataflowsManager.__init__(self)
        CountriesManager.__init__(self)
        self.id = constants.ENGINE_ID
        # UNS configuration parameters
        self.UNS_server = ""
        self.UNS_username = ""
        self.UNS_password = ""
        self.UNS_channel_id = ""
        self.UNS_notification_types = ["Envelope release", "Envelope revoke"]

    security.declareProtected(view_management_screens, "index_html")
    index_html = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engine_index.zpt")
    )

    # Setters for the Dataflows and Country Manager properties
    @DataflowsManager.dfm_type.setter
    def dfm_type(self, value):
        self._dfm_type = value

    @DataflowsManager.dfm_rest_url.setter
    def dfm_rest_url(self, value):
        self._dfm_rest_url = value

    @DataflowsManager.dfm_obl_url_prefix.setter
    def dfm_obl_url_prefix(self, value):
        self._dfm_obl_url_prefix = value

    @DataflowsManager.dfm_rest_timeout.setter
    def dfm_rest_timeout(self, value):
        self._dfm_rest_timeout = value

    @DataflowsManager.dfm_title.setter
    def dfm_title(self, value):
        xmlrpc_dataflow = getattr(self, "xmlrpc_dataflow", None)
        if xmlrpc_dataflow:
            self.xmlrpc_dataflow.title = value

    @DataflowsManager.dfm_url.setter
    def dfm_url(self, value):
        xmlrpc_dataflow = getattr(self, "xmlrpc_dataflow", None)
        if xmlrpc_dataflow:
            self.xmlrpc_dataflow.url = value

    @DataflowsManager.dfm_method.setter
    def dfm_method(self, value):
        xmlrpc_dataflow = getattr(self, "xmlrpc_dataflow", None)
        if xmlrpc_dataflow:
            self.xmlrpc_dataflow.method_name = value

    @DataflowsManager.dfm_timeout.setter
    def dfm_timeout(self, value):
        xmlrpc_dataflow = getattr(self, "xmlrpc_dataflow", None)
        if xmlrpc_dataflow:
            self.xmlrpc_dataflow.timeout = float(value)

    @CountriesManager.cm_type.setter
    def cm_type(self, value):
        self._cm_type = value

    @CountriesManager.cm_rest_url.setter
    def cm_rest_url(self, value):
        self._cm_rest_url = value

    @CountriesManager.cm_rest_timeout.setter
    def cm_rest_timeout(self, value):
        self._cm_rest_timeout = value

    @CountriesManager.cm_title.setter
    def cm_title(self, value):
        xmlrpc_localities = getattr(self, "xmlrpc_localities", None)
        if xmlrpc_localities:
            self.xmlrpc_localities.title = value

    @CountriesManager.cm_url.setter
    def cm_url(self, value):
        xmlrpc_localities = getattr(self, "xmlrpc_localities", None)
        if xmlrpc_localities:
            self.xmlrpc_localities.url = value

    @CountriesManager.cm_method.setter
    def cm_method(self, value):
        xmlrpc_localities = getattr(self, "xmlrpc_localities", None)
        if xmlrpc_localities:
            self.xmlrpc_localities.method_name = value

    @CountriesManager.cm_timeout.setter
    def cm_timeout(self, value):
        xmlrpc_localities = getattr(self, "xmlrpc_localities", None)
        if xmlrpc_localities:
            self.xmlrpc_localities.timeout = float(value)

    # security stuff
    security.declarePublic("getDeploymentType")

    def getDeploymentType(self):
        return Products.Reportek.REPORTEK_DEPLOYMENT

    security.declareProtected("View", "get_rod_obligations")

    def get_rod_obligations(self):
        """Returns a sorted list of obligations from ROD"""
        obligations = [(o.get("uri"), o.get("TITLE")) for o in self.dataflow_rod()]
        data = []

        if obligations:
            data = sorted(obligations, key=itemgetter(1))

        return data

    @property
    def locks(self):
        """Obligations closed to reporting, as a mapping of uri -> record."""
        return getattr(self, "_locks", None) or OOBTree()

    @staticmethod
    def lock_is_closed(record, now=None):
        """Return True while the obligation is closed to reporting."""
        open_from = record.get("open_from")
        open_until = record.get("open_until")
        if not open_from and not open_until:
            return True
        now = now or DateTime()
        if open_from and now < open_from:
            return True
        # The closing date is a reporting day: it ends when the day does.
        return bool(open_until and now > open_until.latestTime())

    security.declareProtected(view_management_screens, "workflow_role_check_warning")

    @zpublish(False)
    def workflow_role_check_warning(self):
        """What to warn of while the roles of the users acting on workflow
        steps are not enforced, or None."""
        mode = self.workflow_role_check
        if mode == constants.WORKFLOW_ROLE_CHECK_ENFORCE:
            return None
        return (
            "The roles of users acting on workflow steps are not enforced"
            " (workflow role check: %s): a user without a step's roles can"
            " still act on it. Set it to Enforce once the QA service accounts"
            " are listed." % mode
        )

    security.declarePublic("lock_closed_since")

    @staticmethod
    @zpublish(False)
    def lock_closed_since(record, now=None):
        """The day the window shut, blank unless it has actually ended."""
        open_from = record.get("open_from")
        open_until = record.get("open_until")
        if not open_until:
            return ""
        now = now or DateTime()
        # A window that has not opened yet is not closed *since* anything.
        if open_from and now < open_from:
            return ""
        if now <= open_until.latestTime():
            return ""
        return open_until.strftime("%Y-%m-%d")

    security.declarePublic("lock_audience")

    @zpublish(False)
    def lock_audience(self, context):
        """Which of a lock's messages the current user should be shown."""
        if getSecurityManager().checkPermission(view_management_screens, context):
            return "manager"
        if getSecurityManager().getUser().getUserName() == ANONYMOUS_USER:
            return "anonymous"
        return "reporter"

    security.declarePublic("lock_body")

    @staticmethod
    @zpublish(False)
    def lock_body(record, audience):
        """The message a lock shows to that audience, blank for the default.

        A manager's message never falls back to the reporter's: they are
        told different things. The public falls back to the reporter's,
        which is usually close enough to be worth reusing.
        """
        if audience == "manager":
            return record.get("reason_manager") or ""
        if audience == "anonymous":
            return record.get("reason_anonymous") or record.get("reason") or ""
        return record.get("reason") or ""

    security.declarePublic("get_closed_locks")

    @zpublish(False)
    def get_closed_locks(self, dataflow_uris):
        """Return the {uri: record} of the locks closed right now."""
        locks = self.locks
        if not locks:
            return {}
        now = DateTime()
        return {
            uri: dict(locks[uri])
            for uri in RepUtils.utConvertToList(dataflow_uris)
            if uri in locks and self.lock_is_closed(locks[uri], now)
        }

    security.declarePublic("get_lock_notice")

    @zpublish(False)
    def get_lock_notice(
        self, dataflow_uris, collection=None, for_creation=False, context=None
    ):
        """What to tell the viewer about these obligations, or None.

        Nothing when no lock is closed, or when the viewer escapes every
        one of them and cannot manage: they are reporting normally and
        should not be told reporting is closed.
        """
        if context is None:
            context = collection if collection is not None else self
        locks = self.locks
        if not locks:
            return None
        now = DateTime()
        closed = {}
        binding = False
        for uri in RepUtils.utConvertToList(dataflow_uris):
            record = locks.get(uri)
            if record is None or not self.lock_is_closed(record, now):
                continue
            closed[uri] = record
            if not binding and not self._lock_lets_through(
                record, collection, for_creation, context
            ):
                binding = True
        if not closed:
            return None
        audience = self.lock_audience(context)
        if not binding and audience != "manager":
            return None
        # Copies: a PersistentMapping is not traversable from a template.
        return {
            "locks": {uri: dict(record) for uri, record in closed.items()},
            "audience": audience,
        }

    security.declarePublic("get_locks")

    @zpublish(False)
    def get_locks(
        self, dataflow_uris, collection=None, for_creation=False, context=None
    ):
        """Return the {uri: record} of the locks closing these obligations.

        context is what the manager exemption is judged against, and
        defaults to the collection. Permissions are local in Zope, so it
        has to be the object being worked on: asking the engine would miss
        a Manager role granted on one collection or envelope.
        """
        if context is None:
            context = collection if collection is not None else self
        locks = self.locks
        if not locks:
            return {}
        now = DateTime()
        active = {}
        for uri in RepUtils.utConvertToList(dataflow_uris):
            record = locks.get(uri)
            if record is None or not self.lock_is_closed(record, now):
                continue
            if not self._lock_lets_through(record, collection, for_creation, context):
                active[uri] = dict(record)
        return active

    def _lock_lets_through(self, record, collection, for_creation=False, context=None):
        """Return True if this collection escapes an otherwise closed lock"""
        if collection is not None and self._is_exempt_path(record, collection):
            return True
        migrated = record.get("kind") == "migrated"
        if not (migrated and for_creation) and getSecurityManager().checkPermission(
            view_management_screens, context if context is not None else self
        ):
            return True
        if not migrated and record.get("strength") == "soft" and collection is not None:
            return not collection.has_reported(
                record.get("reporting_year"),
                year_basis=record.get("year_basis"),
            )
        return False

    @staticmethod
    def _is_exempt_path(record, collection):
        """Return True if the collection sits under one of the exempt paths"""
        exempt = record.get("exempt_paths") or []
        if not exempt:
            return False
        path = "/".join(collection.getPhysicalPath())
        return any(
            path == prefix or path.startswith(prefix.rstrip("/") + "/")
            for prefix in exempt
            if prefix.strip("/")
        )

    @staticmethod
    def safe_target_url(value):
        """Return the url only if it is one a browser may safely follow."""
        value = (value or "").strip()
        scheme = urlparse(value).scheme.lower()
        return value if scheme in ("http", "https") else ""

    security.declareProtected(view_management_screens, "set_lock")

    def set_lock(self, dataflow_uri, **fields):
        """Close an obligation to reporting.

        Recognised fields: kind, strength, reason, target_url, open_from,
        open_until, reporting_year, year_basis and exempt_paths.
        """
        if getattr(self, "_locks", None) is None:
            self._locks = OOBTree()
        record = PersistentMapping(
            {
                "kind": fields.get("kind") or "seasonal",
                "strength": fields.get("strength") or "hard",
                "reason": fields.get("reason") or "",
                "reason_manager": fields.get("reason_manager") or "",
                "reason_anonymous": fields.get("reason_anonymous") or "",
                "target_url": self.safe_target_url(fields.get("target_url")),
                "open_from": fields.get("open_from"),
                "open_until": fields.get("open_until"),
                "reporting_year": fields.get("reporting_year"),
                "year_basis": fields.get("year_basis") or "years",
                "exempt_paths": PersistentList(fields.get("exempt_paths") or []),
                "set_by": self.REQUEST.AUTHENTICATED_USER.getUserName(),
                "set_on": DateTime(),
            }
        )
        if record["kind"] == "migrated":
            # A migration has no window and no one to let through.
            record.update(
                {
                    "strength": "hard",
                    "open_from": None,
                    "open_until": None,
                    "reporting_year": None,
                }
            )
        self._locks[dataflow_uri] = record

    security.declareProtected(view_management_screens, "unset_locks")

    def unset_locks(self, dataflow_uris):
        """Reopen the given obligations"""
        locks = getattr(self, "_locks", None)
        if locks is None:
            return 0
        removed = 0
        for uri in RepUtils.utConvertToList(dataflow_uris):
            if uri in locks:
                del locks[uri]
                removed += 1
        return removed

    _manage_properties = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engine/prop.zpt")
    )

    security.declareProtected(view_management_screens, "manage_properties")

    def manage_properties(self):
        """Manage the edited values"""
        if self.REQUEST["REQUEST_METHOD"] == "GET":
            return self._manage_properties()

        self.title = self.REQUEST.get("title", self.title)
        self.webq_url = self.REQUEST.get("webq_url", self.webq_url)
        self.webq_envelope_menu = self.REQUEST.get(
            "webq_envelope_menu", self.webq_envelope_menu
        )
        self.webq_before_edit_page = self.REQUEST.get(
            "webq_before_edit_page", self.webq_before_edit_page
        )
        self.QA_application = self.REQUEST.get("QA_application", self.QA_application)
        self.qa_httpres = bool(self.REQUEST.get("qa_httpres", False))
        self.qa_return_inline = bool(self.REQUEST.get("qa_return_inline", False))
        role_check = self.REQUEST.get("workflow_role_check", self.workflow_role_check)
        if role_check in constants.WORKFLOW_ROLE_CHECK_MODES:
            self.workflow_role_check = role_check
        if "qa_service_accounts" in self.REQUEST.form:
            self.qa_service_accounts = tuple(
                account.strip()
                for account in RepUtils.utConvertToList(
                    self.REQUEST.form["qa_service_accounts"]
                )
                if account.strip()
            )
        self.exp_httpres = bool(self.REQUEST.get("exp_httpres", False))
        self.globally_restricted_site = bool(
            self.REQUEST.get("globally_restricted_site", self.globally_restricted_site)
        )
        self.dfm_url = self.REQUEST.get("dfm_url", self.dfm_url)
        self.dfm_type = self.REQUEST.get("dfm_type", self.dfm_type)
        self.dfm_method = self.REQUEST.get("dfm_method", self.dfm_method)
        self.dfm_obl_url_prefix = self.REQUEST.get(
            "dfm_obl_url_prefix", self.dfm_obl_url_prefix
        )
        self.dfm_timeout = self.REQUEST.get("dfm_timeout", self.dfm_timeout)
        self.dfm_rest_url = self.REQUEST.get("dfm_rest_url", self.dfm_rest_url)
        self.dfm_rest_timeout = self.REQUEST.get(
            "dfm_rest_timeout", self.dfm_rest_timeout
        )

        self.cm_type = self.REQUEST.get("cm_type", self.cm_type)
        self.cm_url = self.REQUEST.get("cm_url", self.cm_url)
        self.cm_method = self.REQUEST.get("cm_method", self.cm_method)
        self.cm_timeout = self.REQUEST.get("cm_timeout", self.cm_timeout)
        self.cm_rest_url = self.REQUEST.get("cm_rest_url", self.cm_rest_url)
        self.cm_rest_timeout = self.REQUEST.get("cm_rest_timeout", self.cm_rest_timeout)

        self.cr_api_url = self.REQUEST.get("cr_api_url", self.cr_api_url)
        self.cr_rmq = bool(self.REQUEST.get("cr_rmq", False))
        self.env_fwd_rmq = bool(self.REQUEST.get("env_fwd_rmq", False))
        self.env_fwd_rmq_queue = self.REQUEST.get("env_fwd_rmq_queue", "fwd_envelopes")
        self.col_sync_rmq = bool(self.REQUEST.get("col_sync_rmq", False))
        self.col_sync_rmq_pub = bool(self.REQUEST.get("col_sync_rmq_pub", False))
        self.col_role_sync_rmq = bool(self.REQUEST.get("col_role_sync_rmq", False))
        if self.cr_api_url:
            self.contentRegistryPingger.api_url = self.cr_api_url
            self.contentRegistryPingger.cr_rmq = self.cr_rmq

        self.auth_middleware_url = self.REQUEST.get(
            "auth_middleware_url", self.auth_middleware_url
        )
        if self.auth_middleware_url:
            self.auth_middleware_recheck_interval = int(
                self.REQUEST.get(
                    "auth_middleware_recheck_interval",
                    self.auth_middleware_recheck_interval,
                )
            )
            self.authMiddleware.setServiceRecheckInterval(
                self.auth_middleware_recheck_interval
            )
        self.bdr_registry_url = self.REQUEST.get(
            "bdr_registry_url", self.bdr_registry_url
        )
        self.bdr_registry_token = self.REQUEST.get(
            "bdr_registry_token", self.bdr_registry_token
        )
        self.bdr_registry_obligations = self.REQUEST.get(
            "bdr_registry_obligations", self.bdr_registry_obligations
        )
        self.er_url = self.REQUEST.get("er_url", self.er_url)
        self.er_token = self.REQUEST.get("er_token", self.er_token)
        self.er_fgas_obligations = self.REQUEST.get(
            "er_fgas_obligations", self.er_fgas_obligations
        )
        self.er_ods_obligations = self.REQUEST.get(
            "er_ods_obligations", self.er_ods_obligations
        )
        xls_max_rows = self.REQUEST.get("xls_max_rows", self.XLS_max_rows)
        try:
            self.rdf_export_envs_age = int(
                self.REQUEST.get("rdf_export_envs_age", None)
            )
        except ValueError:
            self.rdf_export_envs_age = None

        try:
            xls_max_rows = int(xls_max_rows)
        except ValueError:
            xls_max_rows = None
        self.XLS_max_rows = xls_max_rows

        self.preliminary_obligations = self.REQUEST.get(
            "preliminary_obligations", self.preliminary_obligations
        )

        self.clamav_rest_host = self.REQUEST.get(
            "clamav_rest_host", self.clamav_rest_host
        )
        self.clamd_host = self.REQUEST.get("clamd_host", self.clamd_host)
        try:
            self.clamd_port = int(self.REQUEST.get("clamd_port", self.clamd_port))
        except ValueError:
            self.clamd_port = 3310
        try:
            self.clamd_timeout = float(
                self.REQUEST.get("clamd_timeout", self.clamd_timeout)
            )
        except (ValueError, TypeError):
            self.clamd_timeout = None
        try:
            self.clam_max_file_size = int(
                self.REQUEST.get("clam_max_file_size", self.clam_max_file_size)
            )
        except (ValueError, TypeError):
            self.clam_max_file_size = None
        self._AVService = AVService(
            self.clamav_rest_host,
            self.clamd_host,
            self.clamd_port,
            self.clamd_timeout,
            self.clam_max_file_size,
        )
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            self.BDRRegistryAPI.set_base_url(self.bdr_registry_url)
            self.FGASRegistryAPI.set_base_url(self.er_url, self.er_token)

        # don't send the completed from back, the values set on self
        # must be used
        return self._manage_properties(manage_tabs_message="Properties changed")

    @zpublish(False)
    def canPingCR(self, envelope):
        """Check if a pingger is or can be created"""
        if getSecurityManager().checkPermission("Release Envelopes", envelope):
            return bool(self.contentRegistryPingger)

    @property
    def contentRegistryPingger(self):
        if not self.cr_api_url and not self.cr_rmq:
            return None
        pingger = getattr(self, "_contentRegistryPingger", None)
        if pingger:
            return pingger
        else:
            self._contentRegistryPingger = ContentRegistryPingger(
                self.cr_api_url, self.cr_rmq
            )
            return self._contentRegistryPingger

    @property
    def authMiddleware(self):
        if not self.auth_middleware_url:
            return None
        api = getattr(self, "_authMiddleware", None)
        if api:
            return api
        else:
            self._authMiddleware = BdrAuthorizationMiddleware(self.auth_middleware_url)
            return self._authMiddleware

    @property
    def FGASRegistryAPI(self):
        if not getattr(self, "_FGASRegistryAPI", None):
            self._FGASRegistryAPI = FGASRegistryAPI(
                "FGAS Registry", self.er_url, self.er_token
            )
        return self._FGASRegistryAPI

    @property
    def BDRRegistryAPI(self):
        if not getattr(self, "_BDRRegistryAPI", None):
            self._BDRRegistryAPI = BDRRegistryAPI("BDR Registry", self.bdr_registry_url)
        return self._BDRRegistryAPI

    @property
    def AVService(self):
        if not getattr(self, "_AVService", None):
            self._AVService = AVService(
                self.clamav_rest_host,
                self.clamd_host,
                self.clamd_port,
                self.clamd_timeout,
                self.clam_max_file_size,
            )
        return self._AVService

    @property
    def cols_sync_history(self):
        return getattr(self, "_cols_sync_history", None)

    def get_col_sync_history(self, path=None):
        hist = self.cols_sync_history
        result = {}
        if not hist:
            self._cols_sync_history = self.init_cols_sync()
            transaction.commit()
            hist = self.cols_sync_history
        if path:
            result[path] = hist[path]
        else:
            result = hist
        return result

    def add_new_col_sync(self, path, m_time):
        if getattr(self, "col_sync_rmq", False):
            self.cols_sync_history[path] = {
                "modified": m_time,
                "ack": PersistentList(),
            }
            self._p_changed = True

    def set_depl_col_synced(self, depl, path, m_time):
        if getattr(self, "col_sync_rmq", False):
            if self.cols_sync_history[path].get("modified") != m_time:
                self.add_new_col_sync(path, m_time)
            if depl not in self.cols_sync_history[path]["ack"]:
                self.cols_sync_history[path]["ack"].append(depl)
                self._p_changed = True

    def get_registry(self, collection):
        registry = ""
        obl = collection.dataflow_uris
        if obl:
            if obl[0] in self.bdr_registry_obligations:
                registry = "BDRRegistryAPI"
            else:
                for obl in self.dataflow_uris:
                    if (
                        obl in self.er_ods_obligations
                        or obl in self.er_fgas_obligations
                    ):
                        registry = "FGASRegistryAPI"
                        break
                if not getattr(collection, "_company_id", None) and getattr(
                    collection, "old_company_id", None
                ):
                    registry = "BDRRegistryAPI"
        return getattr(self, registry, None)

    security.declarePublic("getPartsOfYear")

    def getPartsOfYear(self):
        """ """
        return [""] + self.partofyear_table

    security.declareProtected(view_management_screens, "update_company_collection")

    security.declareProtected(view_management_screens, "change_ownership")

    def change_ownership(self, obj, newuser, deluser):
        """ """
        owner = obj.getOwner()  # get the actual owner
        if str(owner) == deluser.strip():
            owners = RepUtils.utConvertToList(owner.getId())
            user = self.acl_users.getUser(newuser)
            wrapped_user = user.__of__(self.acl_users)
            if wrapped_user:
                obj.changeOwnership(wrapped_user)  # change ownership
                obj.manage_delLocalRoles(owners)  # delete the old owner
                # set local role to the new user
                obj.manage_setLocalRoles(
                    wrapped_user.getId(),
                    [
                        "Owner",
                    ],
                )
                # what is inside no longer lists the old owner as allowed
                notify(LocalRolesChangedEvent(obj, {"Owner"}))

    @zpublish(False)
    def create_subcollection(
        self,
        parent_coll,
        title,
        dataflow_uris,
        company_id=None,
        allow_envelopes=1,
        allow_collections=1,
        suffix=None,
        descr="",
        locality="",
        partofyear="",
        year="",
        endyear="",
    ):
        """Create subcollection in parent_coll"""
        for coll in parent_coll.objectValues(METATYPE_COLLECTION):
            if coll.title == title:
                return coll
        p_allow_c = getattr(parent_coll, "allow_collections", 0)
        if not p_allow_c:
            parent_coll.allow_collections = 1
        sc_id = RepUtils.generate_id("col")
        if suffix:
            sc_id = "".join([sc_id, suffix])
        parent_coll.manage_addCollection(
            dataflow_uris=dataflow_uris,
            country=parent_coll.country,
            id=sc_id,
            title=title,
            allow_collections=allow_collections,
            allow_envelopes=allow_envelopes,
            descr=descr,
            locality=locality,
            partofyear=partofyear,
            year=year,
            endyear=endyear,
        )
        sc = getattr(parent_coll, sc_id)
        if company_id:
            sc = getattr(parent_coll, sc_id)
            sc.company_id = company_id
            sc.reindexObject()
        if not p_allow_c:
            parent_coll.allow_collections = 0
            parent_coll.reindexObject()
        return sc

    @zpublish(False)
    @ram.cache(lambda *args: time() // (60 * 60 * 12))  # 12 hours
    def get_mapped_dfs(self):
        """Return the domain mapped dfs for fgas and ods."""
        domain_dfs = {
            "FGAS": {
                "undertakings": [
                    df
                    for df in self.er_fgas_obligations
                    if "undertakings" in self.getDataflowTitle(df)
                ],
                "verification": [
                    df
                    for df in self.er_fgas_obligations
                    if "verification" in self.getDataflowTitle(df)
                ],
            },
            "ODS": {
                "undertakings": self.er_ods_obligations,
            },
        }
        return domain_dfs

    security.declareProtected("View", "get_dfs")

    def get_dfs(self, domain, df_type="undertakings"):
        """Get the list of dataflows for a given domain."""
        dfs = self.get_mapped_dfs()
        return dfs[domain][df_type]

    security.declareProtected("View", "get_active_df")

    def get_active_df(self, domain, df_type="undertakings"):
        """Return the first active df for domain."""
        return next(
            (
                df
                for df in self.get_dfs(domain, df_type)
                if not self.isDataflowTerminated(df)
            ),
            None,
        )

    security.declareProtected("View", "get_df_domain")

    def get_df_domain(self, dfs, df_type=None):
        """Get the domain of a list of dataflows.

        Args:
            dfs (list): List of dataflow URIs
            df_type (str, optional): Type of dataflow ('undertakings' or
            'verification')

        Returns:
            str: Domain name ('FGAS' or 'ODS') or None if no match found
        """
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            mapped_dfs = self.get_mapped_dfs()
            dfs = set(RepUtils.utConvertToList(dfs))

            for domain, domain_types in list(mapped_dfs.items()):
                if df_type:
                    # If df_type specified, check only that type
                    if set(domain_types.get(df_type, [])).intersection(dfs):
                        return domain
                else:
                    # Check all types for the domain
                    for type_dfs in list(domain_types.values()):
                        if set(type_dfs).intersection(dfs):
                            return domain

        return None

    @zpublish(False)
    def create_fgas_ver_col(self, ctx, company_id, old_company_id=None):
        """Creates verification collections for FGAS.
        We'll look for a verification_metadata_override script in the ctx,
        that could be used to override/append what we have in v_metadata.
        The objective is to be able to disable the creation of Verification
        collections for active obligations if desired.
        """
        v_metadata = {
            "http://rod.eionet.europa.eu/obligations/764": {
                "title": (
                    "Upload of verification documents "
                    "(HFC producers and bulk importers)"
                ),
                "id": "".join([RepUtils.generate_id("col"), "bi"]),
            },
            "http://rod.eionet.europa.eu/obligations/765": {
                "title": ("Upload of verification documents (equipment importers)"),
                "id": "".join([RepUtils.generate_id("col"), "ei"]),
            },
            "http://rod.eionet.europa.eu/obligations/870": {
                "title": (
                    "Verification (bulk and/or equipment/products) "
                    "under Regulation (EU) 2024/573"
                ),
                "id": "col_fgas_ver",
            },
        }

        if hasattr(ctx, "verification_metadata_override"):
            try:
                override = getattr(ctx, "verification_metadata_override")()
                v_metadata = self.merge_dicts_recursive(
                    v_metadata,
                    override,
                )
            except Exception as e:
                logger.exception(
                    "Unable to load verification metadata override: {}".format(str(e))
                )
        ctx.allow_collections = 1
        existing = ctx.objectValues(METATYPE_COLLECTION)
        existing_dataflows = set("".join(vc.dataflow_uris) for vc in existing)
        df_uris = [
            df
            for df in self.get_dfs("FGAS", "verification")
            if not self.isDataflowTerminated(df)
            and not v_metadata.get(df, {}).get("disabled", False)
            and df not in existing_dataflows
        ]
        for df_uri in df_uris:
            try:
                ctx.manage_addCollection(
                    dataflow_uris=[df_uri],
                    country=ctx.country,
                    id=v_metadata.get(df_uri).get("id"),
                    title=v_metadata.get(df_uri).get("title"),
                    allow_collections=0,
                    allow_envelopes=1,
                    descr="",
                    locality="",
                    partofyear="",
                    year="",
                    endyear="",
                    old_company_id=old_company_id,
                )
                col = getattr(ctx, v_metadata.get(df_uri).get("id"))
                col.company_id = company_id
                col.reindexObject()
            except Exception as e:
                logger.warning("Unable to create collection: {}".format(str(e)))
        ctx.allow_collections = 0
        ctx.reindexObject()

    def create_ecr_collections(
        self, ctx, country_uri, company_id, name, domain, old_company_id=None
    ):
        parent_coll_df = self.get_active_df(domain)
        df_uris = (
            parent_coll_df if isinstance(parent_coll_df, list) else [parent_coll_df]
        )
        main_col_id = old_company_id if old_company_id else company_id
        ctx.manage_addCollection(
            dataflow_uris=df_uris,
            country=country_uri,
            id=main_col_id,
            title=name,
            allow_collections=0,
            allow_envelopes=1,
            descr="",
            locality="",
            partofyear="",
            year="",
            endyear="",
            old_company_id=old_company_id,
        )
        if str(domain.lower()) == "fgas":
            c_col = getattr(ctx, main_col_id)
            self.create_fgas_ver_col(c_col, company_id, old_company_id)

    def update_company_collection(
        self, domain, country, company_id, name, old_collection_id=None
    ):
        """Update or create a company collection.

        Args:
            domain (str): The domain name
            country (str): Country code
            company_id (str): Company identifier
            name (str): Company name
            old_collection_id (str, optional): Previous collection ID

        Returns:
            str: JSON response with status and message
        """
        # Disable CSRF protection if available
        if hasattr(plone.protect.interfaces, "IDisableCSRFProtection"):
            alsoProvides(self.REQUEST, plone.protect.interfaces.IDisableCSRFProtection)

        if REPORTEK_DEPLOYMENT != DEPLOYMENT_BDR:
            return

        response = self.REQUEST.RESPONSE
        response.setHeader("Content-Type", CONTENT_TYPE_JSON)

        def create_error_response(message, status_code=404):
            response.setStatus(status_code)
            return json.dumps({"status": "fail", "message": message})

        def create_success_response(message):
            return json.dumps({"status": "success", "message": message})

        # Get collection path
        coll_path = self.FGASRegistryAPI.buildCollectionPath(
            domain, country, company_id, old_collection_id
        )

        if not coll_path:
            error_msg = (
                "Cannot form path to collection with details: "
                "domain: {0}, country: {1}, "
                "company_id: {2}, old_collection_id: {3}"
            ).format(domain, country, company_id, old_collection_id)
            logger.warning(error_msg)
            return create_error_response(error_msg)

        # Parse path
        try:
            path_parts = coll_path.split("/")
            obligation_id = path_parts[0]
            country_id = path_parts[1]
            country_folder_path = "{0}/{1}".format(obligation_id, country_id)
            country_folder = self.restrictedTraverse(country_folder_path)
        except (IndexError, KeyError) as e:
            error_msg = (
                "Cannot update collection {0}. Invalid path structure: {1}".format(
                    coll_path, str(e)
                )
            )
            logger.warning(error_msg)
            return create_error_response(error_msg)

        # Determine collection ID
        collection_id = old_collection_id or company_id
        collection = getattr(country_folder, collection_id, None)

        # Create collection if it doesn't exist
        if not collection:
            try:
                country_uri = getattr(country_folder, "country", "")
                self.create_ecr_collections(
                    country_folder,
                    country_uri,
                    company_id,
                    name,
                    domain,
                    old_company_id=old_collection_id,
                )
                collection = getattr(country_folder, collection_id)
            except Exception as e:
                error_msg = "Cannot create collection {0}: {1}".format(
                    coll_path, str(e)
                )
                logger.warning(error_msg)
                return create_error_response(error_msg)

        # Update collection properties
        collection.company_id = company_id
        if old_collection_id:
            collection.old_company_id = old_collection_id
        collection.reindexObject()

        success_msg = "Collection {0} updated/created successfully".format(coll_path)
        return create_success_response(success_msg)

    if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
        security.declareProtected(audit_envelopes, "globalworklist")
        security.declareProtected(audit_envelopes, "searchfeedbacks")
        security.declareProtected(audit_envelopes, "resultsfeedbacks")
        security.declareProtected(audit_envelopes, "recent")
        security.declareProtected(audit_envelopes, "recent_released")
        security.declareProtected(audit_envelopes, "searchxml")
        security.declareProtected(audit_envelopes, "resultsxml")
        security.declareProtected(audit_envelopes, "search_dataflow")
        security.declareProtected(audit_envelopes, "search_dataflow_url")
        security.declareProtected(audit_envelopes, "lookup_last_delivery")
        security.declareProtected(audit_envelopes, "getEnvelopesInfo")
        security.declareProtected(audit_envelopes, "getSearchResults")
        security.declareProtected(audit_envelopes, "getBatchSearchResults")
        security.declareProtected(audit_envelopes, "getUniqueValuesFor")
    else:
        security.declareProtected("View", "globalworklist")
        security.declareProtected("View", "searchfeedbacks")
        security.declareProtected("View", "resultsfeedbacks")
        security.declareProtected("View", "recent")
        security.declareProtected("View", "recent_released")
        security.declareProtected("View", "searchxml")
        security.declareProtected("View", "resultsxml")
        security.declareProtected("View", "search_dataflow")
        security.declareProtected("View", "search_dataflow_url")
        security.declareProtected("View", "lookup_last_delivery")
        security.declareProtected("View", "getEnvelopesInfo")
        security.declareProtected("View", "getSearchResults")
        security.declareProtected("View", "getBatchSearchResults")
        security.declareProtected("View", "getUniqueValuesFor")

    globalworklist = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engineGlobalWorklist.zpt")
    )
    searchfeedbacks = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engineSearchFeedbacks.zpt")
    )
    resultsfeedbacks = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engineResultsFeedbacks.zpt")
    )
    recent = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engineRecentUploads.zpt")
    )
    recent_released = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engineRecentReleased.zpt")
    )
    searchxml = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engineSearchXml.zpt")
    )
    resultsxml = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engineResultsXml.zpt")
    )

    security.declarePublic("languages_box")
    languages_box = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/languages_box.zpt")
    )

    _searchdataflow = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/searchdataflow.zpt")
    )

    search_dataflow = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/search_dataflow.zpt")
    )

    def get_query_args(self):
        """Make a Catalog query object from the form in the REQUEST"""
        catalog_args = {"meta_type": [METATYPE_ENVELOPE, "Repository Referral"]}

        status = self.REQUEST.get("release_status")
        if status == "anystatus":
            catalog_args.pop("released", None)
        elif status == "released":
            catalog_args["released"] = 1
        elif status == "notreleased":
            catalog_args["released"] = 0
        else:
            return

        if self.REQUEST.get("query_start"):
            catalog_args["start"] = self.REQUEST["query_start"]
        if self.REQUEST.get("sort_on"):
            catalog_args["sort_on"] = self.REQUEST["sort_on"]
        if self.REQUEST.get("sort_order"):
            catalog_args["sort_order"] = self.REQUEST["sort_order"]
        if self.REQUEST.get("dataflow_uris"):
            catalog_args["dataflow_uris"] = self.REQUEST["dataflow_uris"]
        if self.REQUEST.get("country"):
            catalog_args["country"] = self.REQUEST["country"]
        if self.REQUEST.get("years"):
            catalog_args["years"] = self.REQUEST["years"]
        if self.REQUEST.get("partofyear"):
            catalog_args["partofyear"] = self.REQUEST["partofyear"]

        reportingdate_start = self.REQUEST.get("reportingdate_start")
        reportingdate_end = self.REQUEST.get("reportingdate_end")
        dateRangeQuery = {}
        if reportingdate_start and reportingdate_end:
            dateRangeQuery["range"] = "min:max"
            dateRangeQuery["query"] = [reportingdate_start, reportingdate_end]
        elif reportingdate_start:
            dateRangeQuery["range"] = "min"
            dateRangeQuery["query"] = reportingdate_start
        elif reportingdate_end:
            dateRangeQuery["range"] = "max"
            dateRangeQuery["query"] = reportingdate_end
        if dateRangeQuery:
            catalog_args["reportingdate"] = dateRangeQuery

        return catalog_args

    security.declareProtected("View", "searchdataflow")

    def searchdataflow(self, batch_size=None):
        """Search the ZCatalog for Report Envelopes,
        show results and keep displaying the form"""
        # show the initial default populated
        if "sort_on" not in self.REQUEST:
            return self._searchdataflow()

        catalog_args = self.get_query_args()
        if not catalog_args:
            return
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        envelopes = catalog.searchResults(**catalog_args)
        envelopeObjects = []
        for eBrain in envelopes:
            o = eBrain.getObject()
            if getSecurityManager().checkPermission("View", o):
                envelopeObjects.append(o)

        return self._searchdataflow(results=envelopeObjects, **self.REQUEST.form)

    security.declareProtected("View", "get_df_objects")

    def get_df_objects(self, catalog_args):
        """Query the catalog with the provided catalog_args"""
        envelopeObjects = []
        if catalog_args:
            catalog = getToolByName(self, DEFAULT_CATALOG, None)
            envelopes = catalog.searchResults(**catalog_args)

            for eBrain in envelopes:
                obj = eBrain.getObject()
                if getSecurityManager().checkPermission("View", obj):
                    files = []
                    for file_obj in obj.objectValues(METATYPE_DOCUMENT):
                        files.append(
                            {
                                "filename": file_obj.id,
                                "title": str(file_obj.absolute_url_path()),
                                "url": (
                                    str(file_obj.absolute_url_path())
                                    + "/manage_document"
                                ),
                            }
                        )

                    accepted = True
                    for file_obj in obj.objectValues("Report Feedback"):
                        if file_obj.title in (
                            "Data delivery was not acceptable",
                            "Non-acceptance of F-gas report",
                        ):
                            accepted = False

                    obligations = []
                    for uri in obj.dataflow_uris:
                        obligations.append(self.dataflow_lookup(uri)["TITLE"])

                    countryName = ""
                    if obj.meta_type == METATYPE_ENVELOPE:
                        countryName = obj.getCountryName()
                    else:
                        try:
                            countryName = obj.localities_dict()[obj.country]["name"]
                        except KeyError:
                            countryName = "Unknown"

                    reported = obj.bobobase_modification_time()
                    if obj.meta_type == METATYPE_ENVELOPE:
                        reported = obj.reportingdate

                    company_id = "-"
                    if hasattr(obj.aq_parent, "company_id"):
                        company_id = obj.aq_parent.company_id

                    envelopeObjects.append(
                        {
                            "company_id": company_id,
                            "released": obj.released,
                            "path": obj.absolute_url_path(),
                            "country": countryName,
                            "company": obj.aq_parent.title,
                            "userid": obj.aq_parent.id,
                            "title": obj.title,
                            "id": obj.id,
                            "years": {"start": obj.year, "end": obj.endyear},
                            "end_year": obj.endyear,
                            "reportingdate": reported.strftime("%Y-%m-%d"),
                            "files": files,
                            "obligation": (
                                obligations[0] if obligations else "Unknown"
                            ),
                            "accepted": accepted,
                        }
                    )

        return envelopeObjects

    def search_dataflow_url(self):
        """Search the ZCatalog for Report Envelopes,
        show results and keep displaying the form"""

        catalog_args = self.get_query_args()
        if self.REQUEST.get("countries"):
            isos = self.REQUEST.get("countries")
            countries = [c for c in self.localities_rod() if c.get("iso") in isos]
            catalog_args["country"] = [country["uri"] for country in countries]
        if self.REQUEST.get("obligations"):
            obligations = self.REQUEST.get("obligations")
            df_dict = {o["PK_RA_ID"]: o["uri"] for o in self.dataflow_rod()}

            if not isinstance(obligations, list):
                obligations = [obligations]

            df_uris = [df_dict[obl] for obl in obligations]
            catalog_args["dataflow_uris"] = df_uris

        return json.dumps(self.get_df_objects(catalog_args))

    def assign_roles(self, user, role, local_roles, doc):
        local_roles.append(role)
        doc.manage_setLocalRoles(user, local_roles)

    def remove_roles(self, user, role, local_roles, doc):
        doc.manage_delLocalRoles(
            userids=[
                user,
            ]
        )
        if role in local_roles:
            local_roles.remove(role)
        if local_roles:
            doc.manage_setLocalRoles(user, local_roles)

    security.declareProtected(view_management_screens, "show_local_roles")

    def show_local_roles(self, userid=None, REQUEST=None):
        """REST API to get local roles for user id"""

        def filter_objects(root):
            accepted_meta_types = [METATYPE_COLLECTION, METATYPE_ENVELOPE]
            for node in root.objectValues():
                if node.meta_type in accepted_meta_types:
                    yield node
                    if node.meta_type == METATYPE_COLLECTION:
                        for subnode in filter_objects(node):
                            if subnode.meta_type in accepted_meta_types:
                                yield subnode

        userid = userid or REQUEST.get("userid")
        if userid:
            from collections import defaultdict

            resp = defaultdict(list)
            for country in self.getCountriesList():
                for obj in filter_objects(country):
                    role = obj.get_local_roles_for_userid(userid)
                    if role:
                        resp[userid].append(
                            {
                                "roles": role,
                                "ob_url": obj.absolute_url(),
                                "ob_title": obj.title,
                                "extra": {"country": country.title},
                            }
                        )
            try:
                import json
            except ImportError:
                return resp
            REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
            return json.dumps(resp, indent=4)
        return None

    @staticmethod
    def clean_pattern(pattern):
        pattern = pattern.strip()
        pattern = pattern.replace("\\", "/")
        dirs = [item for item in pattern.split("/") if item]
        pattern = "/".join(dirs)
        return pattern

    def response_messages(
        self,
        crole,
        users,
        ccountries,
        dataflow_uris,
        fail_pattern,
        success_pattern,
        modifier,
    ):
        messages = []
        for country in ccountries:
            query = {
                "dataflow_uris": dataflow_uris,
                "meta_type": METATYPE_COLLECTION,
                "country": country,
            }

            catalog = getToolByName(self, DEFAULT_CATALOG, None)
            brains = catalog.searchResults(**query)
            if not brains:
                message = fail_pattern % (
                    crole,
                    ", ".join(users),
                    self.localities_dict().get(country, {"name": "Unknown"})["name"],
                )
                messages.append({"status": "fail", "message": message})
                break
            collections = []
            for brain in brains:
                doc = brain.getObject()
                for user in users:
                    local_roles = [
                        role
                        for role in doc.get_local_roles_for_userid(user)
                        if role != "Client"
                    ]
                    modifier(user, crole, local_roles, doc)
                collections.append("<li>%s</li>" % doc.absolute_url())
            message = success_pattern % (
                crole,
                ", ".join(users),
                "".join(collections),
            )
            messages.append({"status": "success", "message": message})
        return messages

    security.declareProtected("View", "getCountriesList")

    def getCountriesList(self):
        """ """
        l_countries = self.getParentNode().objectValues(METATYPE_COLLECTION)
        return RepUtils.utSortByAttr(l_countries, "title")

    security.declarePrivate("sitemap_filter")

    def sitemap_filter(self, objs):
        return [
            x
            for x in objs
            if x.meta_type
            in [METATYPE_COLLECTION, METATYPE_ENVELOPE, "Repository Referral"]
        ]

    security.declareProtected("View", "getSitemap")

    def getSitemap(self, tree_root=None, tree_pre="tree"):
        from ZTUtils import SimpleTreeMaker

        if tree_root is None:
            tree_root = self.getPhysicalRoot()
        tm = SimpleTreeMaker(tree_pre)
        tm.setChildAccess(filter=self.sitemap_filter)
        tm.setSkip("")
        try:
            tree, rows = tm.cookieTree(tree_root)
        except ValueError:
            # invalid parameter; clear request and try again
            tree_root.REQUEST.form.clear()
            tree, rows = tm.cookieTree(tree_root)
        rows.pop(0)
        return {"root": tree, "rows": rows}

    security.declareProtected("View", "sitemap")
    sitemap = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engine/sitemap.zpt")
    )

    security.declarePublic("getWebQURL")

    def getWebQURL(self):
        """return '' if there's no WebQuestionnaire attached to this
        application
        """
        return self.webq_url

    @zpublish(False)
    def getNotCompletedWorkitems(self, sortby, how, REQUEST=None):
        """Loops for all the workitems that are in the 'active','inactive',
        'fallout' status and returns their list
        """
        catalog = getToolByName(self, DEFAULT_CATALOG, None)

        query = {
            "meta_type": "Workitem",
            "status": ["active", "inactive", "fallout"],
            "sort_on": sortby,
        }

        if how == "desc":
            query["sort_order"] = "reverse"

        if REQUEST is None:
            workitems = catalog.searchResults(**query)
            return [ob.getObject() for ob in workitems]

        else:
            per_page, orphans = 20, 5
            try:
                page = int(REQUEST.get("page", "1"))
            except ValueError:
                page = 1

            window = page * per_page + orphans
            if sortby in WINDOWED_SORT_KEYS and 0 < page and window <= WINDOW_MAX_ROWS:
                workitems = windowed_search(catalog, window, **query)
            else:
                workitems = catalog.searchResults(**query)
            paginator = DiggPaginator(
                workitems, per_page, body=5, padding=2, orphans=orphans
            )

            try:
                workitems = paginator.page(page)
            except (EmptyPage, InvalidPage):
                # the last page is outside of the sorted window
                paginator = DiggPaginator(
                    catalog.searchResults(**query),
                    per_page,
                    body=5,
                    padding=2,
                    orphans=orphans,
                )
                workitems = paginator.page(paginator.num_pages)

            workitems.object_list = [ob.getObject() for ob in workitems.object_list]
            return workitems

    security.declareProtected("View", "zipEnvelopes")

    def zipEnvelopes(self, envelopes=[], REQUEST=None, RESPONSE=None):
        """Zip several envelopes together with the metadata

        Only the released envelopes the user can view are added, and their
        history only for logged in users, as on the envelope.
        """
        envelopes = RepUtils.utConvertToList(envelopes)

        if len(envelopes) == 0:
            return

        # get envelopes
        env_objs = [self.unrestrictedTraverse(env, None) for env in envelopes]
        security_manager = getSecurityManager()
        with_history = security_manager.getUser().getUserName() != ANONYMOUS_USER

        # The zip is built in a file that is removed when it is closed, with
        # the documents added as they are read. The file is the body of the
        # response: the server sends it, without a thread waiting for the
        # client, and closes it.
        temp_dir = RepUtils.get_zip_cache()
        tmpfile = tempfile.TemporaryFile(dir=str(temp_dir))
        try:
            with ZipFile(tmpfile, "w", ZIP_DEFLATED) as outzd:
                for env_ob in env_objs:
                    if (
                        env_ob is not None
                        and security_manager.checkPermission(view, env_ob)
                        and env_ob.released
                    ):
                        _zip_envelope(outzd, env_ob, with_history)

            size = tmpfile.seek(0, os.SEEK_END)
            tmpfile.seek(0)
        except BaseException:
            tmpfile.close()
            raise

        RESPONSE.setHeader("Content-Type", "application/x-zip")
        RESPONSE.setHeader(
            "Content-Disposition",
            'attachment; filename="%s.zip"' % "envelopes",
        )
        RESPONSE.setHeader("Content-Length", size)
        return tmpfile

    def __getObjects(self, p_brains):
        """Get objects from catalog identifiers.
        Skip over the ones that don't really exist.
        """
        l_catalog = getattr(self, constants.DEFAULT_CATALOG)
        records = list(map(getattr, p_brains, ("data_record_id_",) * len(p_brains)))
        objects = []
        for record in records:
            try:
                objects.append(l_catalog.getobject(record))
            except Exception:
                pass
        return objects

    def get_apps_wks(self, apps):
        catalog = self.unrestrictedTraverse(constants.DEFAULT_CATALOG)
        return catalog(meta_type="Workitem", status="active", activity_id=apps)

    def get_running_envelopes(self):
        catalog = self.unrestrictedTraverse(constants.DEFAULT_CATALOG)
        return catalog(meta_type=METATYPE_ENVELOPE, wf_status="forward")

    security.declareProtected(view_management_screens, "get_forward_envelopes")

    def get_forward_envelopes(self):
        """Return a JSON array with envelopes that are in forward wf_status."""
        brains = self.get_running_envelopes()
        result = []
        for brain in brains:
            result.append(brain.getURL())

        return self.jsonify(result)

    security.declareProtected(view_management_screens, "runAutomaticApplications")

    def runAutomaticApplications(self, p_applications, REQUEST=None):
        """Searches for the active workitems of activities that need
        triggering on regular basis and calls triggerApplication for them
        Example of activity that needs further triggering: AutomaticQA

        Note: Since this method is called using a HTTP get,
              the p_applications parameter cannot be a list, but a string.
              To include more than one applications, separate them by ||
        """
        apps = p_applications.split("||")
        result = []
        brains = self.get_apps_wks(apps)

        for brain in brains:
            try:
                wk = brain.getObject()
                result.append(brain.getURL())
                wk.triggerApplication(wk.id, REQUEST)
                if not REQUEST:
                    transaction.commit()
            except Exception as e:
                msg = "Error while triggering application for: {} - ({})".format(
                    brain.getURL(), str(e)
                )
                logger.exception(msg)

        return result

    security.declareProtected(view_management_screens, "getWkAppsActive")

    def getWkAppsActive(self, p_applications, REQUEST=None):
        """Searches for the active workitems of activities that need
        triggering on regular basis.

        Note: Since this method is called using a HTTP get,
              the p_applications parameter cannot be a list, but a string.
              To include more than one applications, separate them by ||
        """
        apps = p_applications.split("||")
        result = []
        brains = self.get_apps_wks(apps)

        for brain in brains:
            result.append(brain.getURL())

        return self.jsonify(result)

    def _xmlrpc_search_delivery(self, dataflow_uris, country):
        """Looks for Report Envelopes with the given attributes"""
        l_catalog = getattr(self, constants.DEFAULT_CATALOG)
        l_result = []
        l_deliveries = l_catalog(meta_type=METATYPE_ENVELOPE, country=country)
        for l_delivery in l_deliveries:
            l_obj = l_delivery.getObject()
            if RepUtils.utIsSubsetOf(l_obj.dataflow_uris, dataflow_uris):
                l_result.append(l_obj)
        return l_result

    def lookup_last_delivery(self, dataflow_uris, country, reporting_period=""):
        """Find the newest delivery with the same location and dataflows,
        but is older than the reporting_period in the argument
        If the reporting_period is not provided, finds them all until today
        """
        if reporting_period:
            l_reporting_period = DateTime(reporting_period)
        else:
            l_reporting_period = DateTime()
        l_deliveries = self._xmlrpc_search_delivery(
            dataflow_uris=dataflow_uris, country=country
        )
        if l_deliveries:
            # order all envelopes by start data in reverse and
            # filter only the ones that have the start date previous than
            # l_reporting_period
            return RepUtils.utSortByMethod(
                l_deliveries, "getStartDate", l_reporting_period, 1
            )
        return []

    security.declareProtected(view_management_screens, "harvestXforms")

    def harvestXforms(self):
        """Deprecated - use (with care) load_from_dd() on each
        DataflowMappingsRecord object for similar result

        calls getXforms from the WebQ, and updates the
        DataflowMappingRecord table for the haswebform attribute
        To be called on regular basis by a cron job
        """
        raise DeprecationWarning(
            """DataflowMappingRecord objects have been deprecated,"""
            """ use DataflowMappingsRecord objects instead"""
        )

    ###########################################################################
    #
    # Interface for the DMM integration
    #
    ###########################################################################

    def getEnvelopesInfo(self, obligation):
        """Returns a list with all information about envelopes for a certain
        obligation, including the XML files inside
        """
        reslist = []
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        l_params = {
            "meta_type": METATYPE_ENVELOPE,
            "dataflow_uris": obligation,
            "released": 1,
        }

        for obj in self.__getObjects(catalog.searchResults(**l_params)):
            res = {
                "url": obj.absolute_url(0),
                "title": obj.title,
                "description": obj.descr,
                "dataflow_uris": obj.dataflow_uris,
                "country": obj.country,
                "country_name": obj.getCountryName(),
                "country_code": obj.getCountryCode(),
                "locality": obj.locality,
                "released": obj.reportingdate.HTML4(),
                "startyear": obj.year,
                "endyear": obj.endyear,
                "partofyear": obj.partofyear,
            }
            filelist = []
            for file in obj.objectValues(METATYPE_DOCUMENT):
                if file.content_type == "text/xml":
                    if file.acquiredRolesAreUsedBy("View"):
                        restricted = 0
                    else:
                        restricted = 1
                    filelist.append(
                        [
                            file.id,
                            file.content_type,
                            file.xml_schema_location,
                            file.title,
                            restricted,
                        ]
                    )
            res["files"] = filelist
            reslist.append(res)
        return reslist

    ###########################################################################
    #
    # Interface for the UNS integration
    #
    ###########################################################################

    security.declareProtected("View", "subscriptions_html")
    subscriptions_html = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engine/subscriptions.zpt")
    )

    # a secret: not readable by URL or restricted code
    security.declarePrivate("UNS_password")

    security.declareProtected(view_management_screens, "uns_settings")
    uns_settings = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engine/unsinterface.zpt")
    )

    _migration_table = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engine/migration_table.zpt")
    )

    security.declareProtected(view_management_screens, "migration_table")

    def migration_table(self):
        """List all migrations applied to this deployment and their details"""
        do_update = self.REQUEST.form.get("update")
        if do_update:
            if self.REQUEST["REQUEST_METHOD"] != "POST":
                raise BadRequest("Updates are applied with POST.")
            CheckAuthenticator(self.REQUEST)
            done_rows, todo_rows = self._migration_rows()
            pending = [row["name"] for row in todo_rows if row["applicable"]]
            if do_update not in pending:
                raise BadRequest("Not an update that can be applied here.")
            upd_module = importlib.import_module(
                ".".join(["Products.Reportek.updates", do_update])
            )
            app = self.unrestrictedTraverse("/")
            upd_module.update(app)

        done_rows, todo_rows = self._migration_rows()
        return self._migration_table(
            todo_migrationRows=todo_rows, done_migrationRows=done_rows
        )

    def _migration_rows(self):
        """The applied updates and the ones not applied yet."""
        migs = getattr(self, constants.MIGRATION_ID)
        migs = sorted(migs.values(), key=lambda o: o.current_ts, reverse=True)
        done_rows = []
        todo_rows = []

        for migrationOb in migs:
            migrationItem = {
                "name": migrationOb.name,
                "version": migrationOb.version,
                "first": migrationOb.toDate(migrationOb.first_ts),
                "current": migrationOb.toDate(migrationOb.current_ts),
            }
            done_rows.append(migrationItem)
        upd_path = os.path.dirname(Products.Reportek.updates.__file__)
        upd_files = [
            f.split(".py")[0]
            for f in os.listdir(upd_path)
            if os.path.isfile("/".join([upd_path, f]))
            and f.startswith("u")
            and len(f.split(".py")) > 1
        ]
        applied = [upd.get("name") for upd in done_rows]
        for f in set(upd_files):
            applicable = False
            if f not in applied:
                upd_module = importlib.import_module(
                    ".".join(["Products.Reportek.updates", f])
                )
                if REPORTEK_DEPLOYMENT in upd_module.APPLIES_TO:
                    applicable = True
                todo_rows.append(
                    {
                        "name": f,
                        "applicable": applicable,
                        "version": upd_module.VERSION,
                    }
                )
        todo_rows = sorted(todo_rows, key=lambda o: o.get("version"), reverse=True)
        return done_rows, todo_rows

    _registry_cache = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engine/registry_cache.zpt")
    )

    security.declareProtected(view_management_screens, "registry_cache")

    def registry_cache(self):
        """The shared cache of the registry answers, and the counters of this pod"""
        return self._registry_cache(
            status=RegistryCache.shared_cache.status(),
            counters=lookup_stats.report(),
            pod=socket.gethostname(),
            now=time(),
            human=RegistryCache.human_size,
        )

    _obligation_locks_table = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/engine/obligation_locks.zpt")
    )

    def _get_processes_by_dataflow(self):
        """Reverse the workflow engine's process mappings.

        Returns (uri -> [process ids], catch-all process ids). Processes
        mapped to '*' match every obligation, so they are reported apart
        instead of being repeated on every row.
        """
        by_dataflow = {}
        catch_all = []
        workflow_engine = getattr(self, constants.WORKFLOW_ENGINE_ID, None)
        if workflow_engine is None:
            return by_dataflow, catch_all
        mappings = workflow_engine.getProcessMappings()
        for process_id, mapping in mappings.items():
            dataflows = mapping.get("dataflows", [])
            if dataflows == ["*"]:
                catch_all.append(process_id)
                continue
            for uri in dataflows:
                by_dataflow.setdefault(uri, []).append(process_id)
        return by_dataflow, sorted(catch_all)

    def _get_mapping_records_by_dataflow(self, dataflow_uris):
        """Return uri -> [mapping record] in a single catalog query"""
        by_dataflow = {}
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        if catalog is None:
            return by_dataflow
        brains = catalog.searchResults(
            meta_type="Dataflow Mappings Record",
            dataflow_uri=dataflow_uris,
            path={
                "query": "/{}".format(constants.DATAFLOW_MAPPINGS),
                "depth": 1,
            },
        )
        for brain in brains:
            by_dataflow.setdefault(brain.dataflow_uri, []).append(
                {
                    "title": brain.title or brain.id,
                    "url": brain.getURL(),
                }
            )
        return by_dataflow

    @staticmethod
    def _get_obligation_id(uri, dataflow):
        """Return the obligation number."""
        oid = dataflow.get("PK_RA_ID")
        if oid in (None, "", "0"):
            oid = uri.rstrip("/").rsplit("/", 1)[-1]
        return oid

    @staticmethod
    def _get_lock_state(record, now):
        """Say where a lock sits relative to its window."""
        if record.get("kind") == "migrated":
            return "closed"
        open_from = record.get("open_from")
        open_until = record.get("open_until")
        if not open_from and not open_until:
            return "closed"
        if open_from and now < open_from:
            return "scheduled"
        if open_until and now > open_until.latestTime():
            return "expired"
        return "open"

    def _get_lock_rows(self):
        """Build the rows of the obligation locks table.

        Returns (rows, catch-all process ids).
        """
        locks = self.locks
        uris = list(locks.keys())
        processes, catch_all = self._get_processes_by_dataflow()
        if not uris:
            return [], catch_all
        records = self._get_mapping_records_by_dataflow(uris)
        now = DateTime()
        rows = []
        for uri in uris:
            record = locks[uri]
            dataflow = self.dataflow_lookup(uri)
            rows.append(
                {
                    "uri": uri,
                    "oid": self._get_obligation_id(uri, dataflow),
                    "title": dataflow.get("TITLE"),
                    "details_url": dataflow.get("details_url"),
                    "terminated": dataflow.get("terminated", "0") == "1",
                    "kind": record.get("kind", "migrated"),
                    "strength": record.get("strength", "hard"),
                    "state": self._get_lock_state(record, now),
                    "reason": record.get("reason"),
                    "reason_manager": record.get("reason_manager"),
                    "reason_anonymous": record.get("reason_anonymous"),
                    "target_url": record.get("target_url"),
                    "open_from": record.get("open_from"),
                    "open_until": record.get("open_until"),
                    "reporting_year": record.get("reporting_year"),
                    "year_basis": record.get("year_basis"),
                    "exempt_paths": list(record.get("exempt_paths") or []),
                    "set_by": record.get("set_by"),
                    "set_on": record.get("set_on"),
                    "processes": sorted(processes.get(uri, [])),
                    "records": records.get(uri, []),
                }
            )
        for row in rows:
            row["payload"] = self._get_lock_payload(row)
        rows = sorted(rows, key=lambda row: (row["title"] or "").lower())
        return rows, catch_all

    @staticmethod
    def _get_lock_payload(row):
        """Serialise a row for the edit dialog to read off the button"""

        def as_date(value):
            return value.strftime("%Y-%m-%d") if value else ""

        return json.dumps(
            {
                "uri": row["uri"],
                "label": "[{}] {}".format(row["oid"], row["title"] or ""),
                "kind": row["kind"],
                "strength": row["strength"],
                "reason": row["reason"] or "",
                "reason_manager": row["reason_manager"] or "",
                "reason_anonymous": row["reason_anonymous"] or "",
                "target_url": row["target_url"] or "",
                "open_from": as_date(row["open_from"]),
                "open_until": as_date(row["open_until"]),
                "reporting_year": row["reporting_year"] or "",
                "year_basis": row["year_basis"] or "years",
                "exempt_paths": row["exempt_paths"],
            }
        )

    def _get_lock_choices(self):
        """Return the obligations available for locking, grouped by source."""
        locks = self.locks
        grouped = {}
        for obligation in self.dataflow_table():
            uri = obligation.get("uri")
            if uri in locks:
                continue
            source = obligation.get("SOURCE_TITLE") or "Unknown obligations"
            grouped.setdefault(source, []).append(
                {
                    "oid": self._get_obligation_id(uri, obligation),
                    "uri": uri,
                    "title": obligation.get("TITLE") or "",
                    "terminated": obligation.get("terminated", "0"),
                }
            )
        for obligations in grouped.values():
            obligations.sort(key=lambda o: (o["title"] or "").lower())
        return grouped

    @staticmethod
    def _parse_lock_date(value):
        """Read a YYYY/MM/DD or YYYY-MM-DD box, empty meaning unset"""
        value = (value or "").strip()
        if not value:
            return None
        try:
            return DateTime(value.replace("-", "/"))
        except Exception:
            raise ValueError("'{}' is not a date".format(value))

    def _add_lock_from_form(self, form, kind):
        """Apply one of the two lock forms, returning the message to show.

        The same form adds and edits: editing carries the obligation in
        edit_uri instead of the picker, and there is only ever one.
        """
        editing = (form.get("edit_uri") or "").strip()
        uris = [editing] if editing else _picked_uris(form)
        if not uris:
            return "Please select at least one obligation."
        fields = {
            "kind": kind,
            "reason": form.get("reason", "").strip(),
            "reason_manager": form.get("reason_manager", "").strip(),
            "reason_anonymous": form.get("reason_anonymous", "").strip(),
            "exempt_paths": [
                path.strip()
                for path in (form.get("exempt_paths", "") or "").splitlines()
                if path.strip().strip("/")
            ],
        }
        if kind == "migrated":
            refused = self._migrated_lock_fields(form, fields)
        else:
            refused = self._window_lock_fields(form, fields)
        if refused is not None:
            return refused
        for uri in uris:
            self.set_lock(uri, **fields)
        if editing:
            return "Lock updated."
        return "Locked {} obligation(s).".format(len(uris))

    def _migrated_lock_fields(self, form, fields):
        """Add the platform address of a migrated lock to ``fields``; return
        why the form is refused, if it is."""
        target_url = form.get("target_url", "").strip()
        if target_url and not self.safe_target_url(target_url):
            return "The platform address has to start with http:// or https://."
        fields["target_url"] = target_url
        return None

    def _window_lock_fields(self, form, fields):
        """Add the window, strength and reporting year of a seasonal lock to
        ``fields``; return why the form is refused, if it is."""
        try:
            fields["open_from"] = self._parse_lock_date(form.get("open_from"))
            fields["open_until"] = self._parse_lock_date(form.get("open_until"))
        except ValueError as err:
            return str(err)
        if not fields["open_from"] and not fields["open_until"]:
            return (
                "A reporting window needs at least one date. To close an"
                " obligation for good, flag it as migrated instead."
            )
        if (
            fields["open_from"]
            and fields["open_until"]
            and fields["open_from"] > fields["open_until"]
        ):
            return "The window has to open before it closes."
        fields["strength"] = "soft" if form.get("strength") == "soft" else "hard"
        fields["year_basis"] = (
            "reportingdate" if form.get("year_basis") == "reportingdate" else "years"
        )
        try:
            fields["reporting_year"] = int(form.get("reporting_year") or 0) or None
        except ValueError:
            return "The reporting year has to be a number."
        if fields["strength"] == "soft" and not fields["reporting_year"]:
            return "A soft lock needs the reporting year it lets through."
        return None

    security.declareProtected(view_management_screens, "obligation_locks_table")

    def obligation_locks_table(self):
        """Manage the obligations closed to reporting"""
        message = ""
        if self.REQUEST["REQUEST_METHOD"] == "POST":
            CheckAuthenticator(self.REQUEST)
            form = self.REQUEST.form
            if form.get("add_migrated"):
                message = self._add_lock_from_form(form, "migrated")
            elif form.get("add_seasonal"):
                message = self._add_lock_from_form(form, "seasonal")
            elif form.get("remove"):
                removed = self.unset_locks(form.get("uris", []))
                message = (
                    "Reopened {} obligation(s).".format(removed)
                    if removed
                    else "Please select the obligations to reopen."
                )

        rows, catch_all = self._get_lock_rows()
        workflow_engine = getattr(self, constants.WORKFLOW_ENGINE_ID, None)
        return self._obligation_locks_table(
            rows=rows,
            obligations=self._get_lock_choices(),
            catch_all_processes=catch_all,
            workflow_engine_url=(
                workflow_engine.absolute_url() if workflow_engine else ""
            ),
            message_dialog=message,
        )

    security.declareProtected(view_management_screens, "manage_editUNSInterface")

    def manage_editUNSInterface(
        self,
        UNS_server,
        UNS_username,
        UNS_password,
        UNS_password_confirmation,
        UNS_channel_id,
        UNS_notification_types,
        UNS_password_clear=False,
        REQUEST=None,
    ):
        """Edit the UNS related properties

        The form never shows the stored password. It is kept when both
        password fields are left empty and removed with UNS_password_clear.
        Emptying the server URL stops the calls to UNS.
        """
        if UNS_password != UNS_password_confirmation:
            if REQUEST is not None:
                REQUEST.RESPONSE.redirect(
                    """uns_settings?manage_tabs_message="""
                    """Password and confirmation do not match!"""
                )
            return 0
        self.UNS_server = UNS_server
        self.UNS_username = UNS_username
        if UNS_password_clear:
            self.UNS_password = ""
        elif UNS_password:
            self.UNS_password = UNS_password  # betterleaks:allow (attribute assignment)
        self.UNS_channel_id = UNS_channel_id
        self.UNS_notification_types = [x for x in UNS_notification_types if x != ""]
        if REQUEST is not None:
            REQUEST.RESPONSE.redirect("uns_settings?manage_tabs_message=Saved changes")
        return 1

    def uns_notifications_enabled(self):
        return bool(os.environ.get("UNS_NOTIFICATIONS", "off") == "on")

    def rmq_connector_enabled(self):
        return bool(os.environ.get("RABBITMQ_ENABLED", "off") == "on")

    security.declarePrivate("get_uns_xmlrpc_server")

    def get_uns_xmlrpc_server(self):
        if self.uns_notifications_enabled():
            url = self.UNS_server + "/rpcrouter"
            if not self.UNS_username:
                return xmlrpc.client.Server(url)
            # the credentials go in a header: xmlrpc.client shows the URL,
            # with any user:password in it, in its errors and repr
            credentials = "%s:%s" % (self.UNS_username, self.UNS_password)
            authorization = "Basic " + base64.b64encode(
                credentials.encode("utf-8")
            ).decode("ascii")
            if url.lower().startswith("https://"):
                transport_class = xmlrpc.client.SafeTransport
            else:
                transport_class = xmlrpc.client.Transport
            transport = transport_class(headers=[("Authorization", authorization)])
            return xmlrpc.client.Server(url, transport=transport)

    def get_ecas_userid(self, username):
        ecas_path = "/acl_users/" + ECAS_ID
        try:
            ecas = self.unrestrictedTraverse(ecas_path, None)
            if ecas:
                return ecas.getEcasUserId(username)
        except Exception:
            logger.info("Unable to get ecas info")

    def get_ecas_user(self, username):
        ecas_path = "/acl_users/" + ECAS_ID
        try:
            ecas = self.unrestrictedTraverse(ecas_path, None)
            if ecas:
                return ecas.getEcasUser(username)
        except Exception:
            logger.info("Unable to get ecas info")

    security.declareProtected("View", "canUserSubscribeToUNS")

    def canUserSubscribeToUNS(self, user_id="", REQUEST=None):
        """Indicates if the user given as parameter or authenticated
        is allowed to subscribe to UNS for this channel
        """
        if not user_id:
            user_id = self.REQUEST["AUTHENTICATED_USER"].getUserName()
            if user_id == ANONYMOUS_USER:
                return 0
        # TODO: cache results for a few minutes
        try:
            l_server = self.get_uns_xmlrpc_server()
            if l_server is not None:
                if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
                    if self.get_ecas_userid(user_id):
                        user_id = self.get_ecas_userid(user_id)
                l_ret = l_server.UNSService.canSubscribe(self.UNS_channel_id, user_id)
                return l_ret
        except Exception as e:
            logger.warning(
                "Unable to contact UNS to check if {0} can subscribe: {1}".format(
                    user_id, e
                )
            )
            return 0

    def _require_login(self):
        """Refuse a request without login: these endpoints act as a user."""
        request = getattr(self, "REQUEST", None)
        # a web request always has its user; outside of a request, or in one made
        # by a script, there may be none (REQUEST is then a string or has no user)
        user = request.get("AUTHENTICATED_USER") if hasattr(request, "get") else None
        if user is not None and user.getUserName() == ANONYMOUS_USER:
            raise Unauthorized("You must log in to do this")

    security.declareProtected("View", "subscribeToUNS")

    def subscribeToUNS(
        self,
        filter_country="",
        dataflow_uris=[],
        filter_event_types=[],
        REQUEST=None,
    ):
        """Creates new or updates existing subscription to the specified
        If there is a request, returns a message, otherwise, returns
        (1, '') for success
        (0, error_description) for failure
        """
        self._require_login()
        l_filters = []
        if dataflow_uris not in [[], [""]]:
            for df_uri in dataflow_uris:
                df_title = self.dataflow_lookup(df_uri)["TITLE"]
                if filter_country:
                    l_filters.append(
                        {
                            """http://rod.eionet.europa.eu/schema.rdf"""
                            """#obligation""": df_title,
                            """http://rod.eionet.europa.eu/schema.rdf"""
                            """#locality""": filter_country,
                        }
                    )
                else:
                    l_filters.append(
                        {
                            """http://rod.eionet.europa.eu/schema.rdf"""
                            """#obligation""": df_title
                        }
                    )
        elif filter_country:
            l_filters.append(
                {
                    """http://rod.eionet.europa.eu/schema.rdf"""
                    """#locality""": filter_country
                }
            )

        l_filters_final = []
        if l_filters != []:
            for l_filter_event_type in filter_event_types:
                for l_filter in l_filters:
                    l_tmp = copy(l_filter)
                    l_tmp[
                        """http://rod.eionet.europa.eu/schema.rdf"""
                        """#event_type"""
                    ] = l_filter_event_type
                    l_filters_final.append(l_tmp)
        else:
            for l_filter_event_type in filter_event_types:
                l_filters_final.append(
                    {
                        """http://rod.eionet.europa.eu/schema.rdf"""
                        """#event_type""": l_filter_event_type
                    }
                )

        try:
            l_server = self.get_uns_xmlrpc_server()
            if l_server is not None:
                user_id = self.REQUEST["AUTHENTICATED_USER"].getUserName()
                if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
                    if self.get_ecas_userid(user_id):
                        user_id = self.get_ecas_userid(user_id)
                l_server.UNSService.makeSubscription(
                    self.UNS_channel_id, user_id, l_filters_final
                )
                if REQUEST is not None:
                    REQUEST.RESPONSE.redirect(
                        """subscriptions_html?info_title=Information"""
                        """&info_msg=Subscription made successfully"""
                    )
                return (1, "")
        except Exception as err:
            logger.warning("Unable to make the UNS subscription: %s", err)
            if REQUEST is not None:
                if isinstance(err, XMLRPCFault):
                    # UNS refused it and says why
                    message = (
                        "Your subscription could not be made: %s" % err.faultString
                    )
                else:
                    # the details stay in the log
                    message = (
                        "Your subscription could not be made. Please try again later."
                    )
                REQUEST.RESPONSE.redirect(
                    "subscriptions_html?"
                    + urlencode({"info_title": "Error", "info_msg": message})
                )
            return (0, str(err))

    security.declareProtected("View", "sendNotificationToUNS")

    @zpublish(False)
    def sendNotificationToUNS(
        self,
        envelope,
        notification_type,
        notification_label,
        actor="system",
        description="",
    ):
        """Sends events data to the specified UNS's push channel"""
        res = 0
        try:
            l_server = self.get_uns_xmlrpc_server()
            # create unique notification identifier
            # Envelope URL + time + notification_type
            if l_server is not None and not envelope.restricted:
                l_time = str(time())
                l_id = "%s/events#ts%s" % (envelope.absolute_url(), l_time)
                l_res = []
                l_res.append(
                    [
                        l_id,
                        "http://www.w3.org/1999/02/22-rdf-syntax-ns#type",
                        "http://rod.eionet.europa.eu/schema.rdf#Workflowevent",
                    ]
                )
                l_res.append(
                    [
                        l_id,
                        "http://purl.org/dc/elements/1.1/title",
                        notification_label,
                    ]
                )
                if description:
                    l_res.append(
                        [
                            l_id,
                            "http://purl.org/dc/elements/1.1/description",
                            description,
                        ]
                    )
                l_res.append(
                    [
                        l_id,
                        "http://purl.org/dc/elements/1.1/identifier",
                        envelope.absolute_url(),
                    ]
                )
                l_res.append(
                    [
                        l_id,
                        "http://purl.org/dc/elements/1.1/date",
                        strftime("%Y-%b-%d %H:%M:%S"),
                    ]
                )
                # l_res.append(
                # [l_id, 'http://rod.eionet.europa.eu/schema.rdf#label',
                #  notification_label])
                l_dataflows = [
                    self.dataflow_lookup(x)["TITLE"] for x in envelope.dataflow_uris
                ]
                for l_dataflow in l_dataflows:
                    l_res.append(
                        [
                            l_id,
                            "http://rod.eionet.europa.eu/schema.rdf#obligation",  # noqa
                            str(l_dataflow),
                        ]
                    )
                l_res.append(
                    [
                        l_id,
                        "http://rod.eionet.europa.eu/schema.rdf#locality",
                        str(envelope.getCountryName()),
                    ]
                )
                l_res.append(
                    [
                        l_id,
                        "http://rod.eionet.europa.eu/schema.rdf#actor",
                        actor,
                    ]
                )
                l_res.append(
                    [
                        l_id,
                        "http://rod.eionet.europa.eu/schema.rdf#event_type",
                        notification_type,
                    ]
                )
                l_server.UNSService.sendNotification(self.UNS_channel_id, l_res)
                res = 1
        except Exception as e:
            logger.warning(
                "Unable to send UNS notification for: {0}: {1}".format(
                    envelope.absolute_url(), e
                )
            )
            res = 0
        return res

    security.declarePrivate("uns_subscribe_actors")

    def uns_subscribe_actors(self, actors, filters):
        l_server = self.get_uns_xmlrpc_server()
        for act in actors:
            try:
                if l_server is not None:
                    if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
                        if self.get_ecas_userid(act):
                            act = self.get_ecas_userid(act)
                    l_server.UNSService.makeSubscription(
                        self.UNS_channel_id, act, filters
                    )
                    return 1
            except Exception as e:
                logger.warning(
                    "Unable to subscribe actors: {0} to UNS: {1}".format(actors, e)
                )
                return 0

    ###########################################################################
    #
    # Utils
    #
    ###########################################################################

    def getListAsDict(self, ob_list=[], key=""):
        """Get a list of dictionaries and return a tuple of (key, value)"""
        groups = list(set([x.get(key, "") for x in ob_list]))
        groups.sort()
        for group in groups:
            yield group, [x for x in ob_list if x.get(key, "") == group]

    security.declareProtected("View", "messageDialog")

    def messageDialog(self, message="", action="", params=None, REQUEST=None):
        """displays a message dialog"""
        if action:
            # the dialog's OK goes there: only on this site
            action = RepUtils.safe_redirect_url(action, self)
        return self.message_dialog(message=message, action=action, params=params)

    message_dialog = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/message_dialog.zpt")
    )

    security.declarePublic("getEnvelopeByURL")

    def getEnvelopeByURL(self, file_url, REQUEST=None):
        """return the URL of an envelope based on a contained object URL"""
        REQUEST.RESPONSE.setHeader("Content-type", "text/xml")
        parsde_url = urlparse(file_url)
        file_obj = self.unrestrictedTraverse(parsde_url[2], None)
        return """<envelope>
            <rel_uri>/%s</rel_uri>
        </envelope>""" % file_obj.getMySelf().absolute_url(1)

    security.declareProtected(view_management_screens, "manage_raise_exception")

    def manage_raise_exception(self):
        """Generate exception to check that it's handled properly"""
        raise ValueError("hello world")

    def getSearchResults(self, **kwargs):
        _drop_empty_values(kwargs)
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        return catalog.searchResults(**kwargs)

    @zpublish(False)
    def getBatchSearchResults(self, b_start, b_size, orphan=0, **kwargs):
        """Same as getSearchResults, for listings showing one batch of rows.

        When sorting on reportingdate only the rows up to the end of the batch
        are sorted, which is much cheaper than sorting every match. The number
        of rows is the same as with getSearchResults, and rows sharing a date
        are ordered by their record id.
        """
        _drop_empty_values(kwargs)
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        if kwargs.get("sort_on") in WINDOWED_SORT_KEYS:
            # a Batch looks at the row after its last row and its orphans
            window = max(int(b_start), 0) + int(b_size) + int(orphan) + 1
            if window <= WINDOW_MAX_ROWS:
                return windowed_search(catalog, window, **kwargs)
        return catalog.searchResults(**kwargs)

    def getUniqueValuesFor(self, value):
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        return catalog.uniqueValuesFor(value)

    security.declarePublic("getAvailableLanguages")

    @ram.cache(lambda *args: time() // (60 * 60 * 12))  # 12 hours
    def getAvailableLanguages(self):
        """Get avalilable languages as their .mo files are found in
        locales/<ln_code> folders map them to their localized name.
        """
        negociator = getUtility(INegotiator)
        return negociator.getAvailableLanguages()

    security.declarePublic("getSelectedLanguage")

    def getSelectedLanguage(self):
        """Get selected language for this requester. The lang is selected by
        HTTP headers, cookie or stored default"""
        negociator = getUtility(INegotiator)
        return negociator.getSelectedLanguage(self.REQUEST)

    # public access
    # security.declarePublic('setCookieLanguage')
    def setCookieLanguage(self):
        """Sets the language of the site by cookie.
        negotiator will read this pref from cookie on every request
        """
        new_lang = self.REQUEST.get("chlang")
        if new_lang:
            new_lang = normalize_lang(new_lang)
            self.REQUEST.RESPONSE.setCookie("reportek_language", new_lang, path="/")
            self.REQUEST.RESPONSE.redirect(
                safe_redirect_url(self.REQUEST.get("HTTP_REFERER", ""), self)
            )

    if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
        # called by the envelope methods, which check the permissions
        security.declarePrivate("validate_auditor")

        def validate_auditor(self, **kwargs):
            """Validate auditor."""
            self._require_login()
            if not getattr(self, "REQUEST", None):
                return []
            data = json.loads(self.REQUEST.get("BODY") or "{}")
            data.update(kwargs)
            return json.dumps(self.FGASRegistryAPI.check_auditor(**data))

        # called by the envelope methods, which check the permissions
        security.declarePrivate("assign_for_audit")

        def assign_for_audit(self, data):
            """Assign envelope for audit."""
            self._require_login()
            if not getattr(self, "REQUEST", None):
                return []
            self.REQUEST.RESPONSE.setStatus(200)
            return json.dumps(self.FGASRegistryAPI.assign(data))

        # called by the envelope methods, which check the permissions
        security.declarePrivate("unassign_for_audit")

        def unassign_for_audit(self, data):
            """Unassign envelope for audit."""
            self._require_login()
            if not getattr(self, "REQUEST", None):
                return []
            self.REQUEST.RESPONSE.setStatus(200)
            return json.dumps(self.FGASRegistryAPI.unassign(data))

        # called by the envelope methods, which check the permissions
        security.declarePrivate("get_ecr_audit_envelopes")

        def get_ecr_audit_envelopes(self, src_env):
            """Get audit envelopes for ECR."""
            if not getattr(self, "REQUEST", None):
                return {}
            return self.FGASRegistryAPI.get_audit_envelopes(src_env)

        security.declareProtected("View", "get_collection_mappings")

        @ram.cache(lambda *args: time() // (60 * 60 * 12))
        def get_collection_mappings(self):
            """Cache collection groups mapping for 12 hours"""

            site_root = self.restrictedTraverse("/")
            collections = site_root.objectValues(METATYPE_COLLECTION)
            col_tmap = {
                "fgases": ("Fluorinated gases (F-gases) reporting by undertakings"),
                "ods": ("Ozone depleting substances (ODS) reporting by undertakings"),
                "col_fgas_ver": (
                    "Fluorinated gases (F-gases) verification "
                    "(bulk and/or equipment/products)"
                ),
            }
            groups = {
                col.getPhysicalPath()[-1]: col_tmap.get(
                    col.getPhysicalPath()[-1], col.title
                )
                for col in collections
            }
            return {"groups": groups, "col_tmap": col_tmap}

        security.declareProtected("View", "group_collections_by_path")

        def group_collections_by_path(self, collections):
            """Group and sort collections by path"""
            by_path = {}
            for col in sorted(collections, key=lambda k: k.title_or_id().lower()):
                path_key = col.getPhysicalPath()[1]
                by_path.setdefault(path_key, []).append(col)
            return by_path

        security.declarePublic("group_ecr_content")

        def group_ecr_content(self, user_ct):
            """Group/sort ECR content for the ecr-collections macro."""
            return _group_ecr_content_data(user_ct)

        security.declarePublic("get_ecr_content")

        def get_ecr_content(self):
            """Get content accessible to the user organized by role type."""
            if not getattr(self, "REQUEST", None):
                return {}

            self._disable_csrf()

            username = self.REQUEST["AUTHENTICATED_USER"].getUserName()
            catalog = getToolByName(self, DEFAULT_CATALOG, None)
            local_role_collections = self._get_local_role_collection_brains(
                username, catalog
            )

            return {
                "ecr": self._get_ecr_collections(username, catalog),
                "Auditor": self._get_auditor_collections(
                    username, local_role_collections
                ),
                "Client": self._get_client_collections(
                    username, local_role_collections
                ),
            }

        security.declarePrivate("_disable_csrf")

        def _disable_csrf(self):
            """Disable CSRF protection if the interface is available."""
            if "IDisableCSRFProtection" in dir(plone.protect.interfaces):
                alsoProvides(
                    self.REQUEST,
                    plone.protect.interfaces.IDisableCSRFProtection,
                )

        security.declarePrivate("_get_ecr_collections")

        def _get_ecr_collections(self, username, catalog):
            """Get collections where the user has Reporter access."""
            middleware_collections = {"rw": [], "ro": [], "audit_paths": []}

            ecas = self.unrestrictedTraverse("/acl_users/%s" % constants.ECAS_ID)
            ecas_user_id = ecas.getEcasUserId(username)

            self._prefetch_registry_lookups(username, ecas_user_id)

            if ecas_user_id:
                self._add_auth_middleware_collections(
                    username, ecas_user_id, middleware_collections
                )

            self._add_personal_collections(username, catalog, middleware_collections)
            self._add_bdr_registry_collections(username, middleware_collections)

            return middleware_collections

        security.declarePrivate("_prefetch_registry_lookups")

        def _prefetch_registry_lookups(self, username, ecas_user_id):
            """Send the registry requests that both miss at the same time.

            The paths of the middleware and the details of the user of the BDR
            registry do not depend on each other: when neither is kept, the
            requests are sent together instead of one after the other. The
            lookups that follow decide as always, with their caches.
            """
            if not ecas_user_id:
                return
            userdata = {"username": username, "ecas_id": ecas_user_id}
            middleware = self.authMiddleware
            pending = [
                middleware.paths_request(
                    ecas_user_id,
                    userdata=userdata,
                    recheck_interval=middleware.recheck_interval,
                ),
                self.BDRRegistryAPI.user_details_request(username),
            ]
            if all(pending):
                prefetch_requests(pending)

        security.declarePrivate("_add_auth_middleware_collections")

        def _add_auth_middleware_collections(self, username, ecas_user_id, collections):
            """Add collections from authentication middleware."""
            userdata = {"username": username, "ecas_id": ecas_user_id}
            user_paths = self.authMiddleware.getUserCollectionPaths(
                ecas_user_id,
                userdata=userdata,
                recheck_interval=self.authMiddleware.recheck_interval,
            )

            new_collections = self._get_collections_from_paths(user_paths)

            for access_type in ("rw", "ro", "audit_paths"):
                existing = collections[access_type]
                new_items = new_collections.get(access_type, [])
                collections[access_type].extend(
                    [col for col in new_items if col not in existing]
                )

        security.declarePrivate("_get_collections_from_paths")

        def _get_collections_from_paths(self, paths):
            """Convert paths to collection objects."""
            acc_paths = list(
                set(
                    paths.get("paths", [])
                    + paths.get("prev_paths", [])
                    + paths.get("audit_paths", [])
                )
            )

            collections = {"rw": [], "ro": [], "audit_paths": []}

            for path in acc_paths:
                normalized_path = str(path)
                if not normalized_path.startswith("/"):
                    normalized_path = "/%s" % normalized_path

                try:
                    obj = self.unrestrictedTraverse(normalized_path)
                    if path in paths.get("paths", []):
                        collections["rw"].append(obj)
                    elif path in paths.get("prev_paths", []):
                        collections["ro"].append(obj)
                    else:
                        collections["audit_paths"].append(obj)
                except Exception:
                    logger.warning("Cannot traverse path: %s", normalized_path)

            return collections

        security.declarePrivate("_add_personal_collections")

        def _add_personal_collections(self, username, catalog, collections):
            """Add user's personal collections."""
            query = {"meta_type": METATYPE_COLLECTION, "id": username}
            brains = catalog.searchResults(**query)

            for brain in brains:
                obj = brain.getObject()
                if obj not in collections["rw"]:
                    collections["rw"].append(obj)

        security.declarePrivate("_add_bdr_registry_collections")

        def _add_bdr_registry_collections(self, username, collections):
            """Add collections from the BDR registry."""
            user_paths = self.BDRRegistryAPI.getCollectionPaths(username)
            new_collections = self._get_collections_from_paths(user_paths)

            for access_type in ("rw", "ro"):
                existing = collections[access_type]
                new_items = new_collections.get(access_type, [])
                collections[access_type].extend(
                    [col for col in new_items if col not in existing]
                )

        security.declarePrivate("_get_local_role_collection_brains")

        def _get_local_role_collection_brains(self, username, catalog):
            """Get collection brain objects where the user has local roles.

            The candidates are limited to the collections listing the user in
            their local roles. This only narrows the candidates: callers still
            check the user's roles on every brain, and a user is only ever
            listed in a collection's local_defined_users when they have an
            entry in its local roles.
            """
            query = {
                "meta_type": METATYPE_COLLECTION,
                "local_unique_roles": list(BDR_LOCAL_ROLES),
                "local_defined_users": [username],
            }
            return catalog.searchResults(**query)

        security.declarePrivate("_get_auditor_collections")

        def _get_auditor_collections(self, username, local_r_col):
            """Get collections where the user has Auditor role."""
            result = []
            for brain in local_r_col:
                if (
                    BDR_ROLE_AUDITOR in brain.local_defined_roles.get(username, [])
                    and len(brain.getPath().split("/")) == 3
                ):
                    result.append(brain.getObject())
            return result

        security.declarePrivate("_get_client_collections")

        def _get_client_collections(self, username, local_r_col):
            """Get collections where the user has Client roles."""

            def is_client(l_roles):
                """Exactly matching the original is_client function."""
                return [role for role in l_roles if role in BDR_CLIENT_ROLES]

            return [
                br.getObject()
                for br in local_r_col
                if is_client(br.local_defined_roles.get(username, []))
                and len(br.getPath().split("/")) == 3
            ]

    else:
        security.declarePublic("validate_auditor")

        def validate_auditor(self):
            raise RuntimeError("Method not allowed on this distribution.")

        security.declarePublic("assign_for_audit")

        def assign_for_audit(self):
            raise RuntimeError("Method not allowed on this distribution.")

        security.declarePublic("get_ecr_content")

        def get_ecr_content(self):
            raise RuntimeError("Method not allowed on this distribution.")

        security.declarePublic("group_ecr_content")

        def group_ecr_content(self, user_ct):
            raise RuntimeError("Method not allowed on this distribution.")

    security.declareProtected("View", "xls_export")

    def xls_export(self, envelopes=None, catalog_args=None):
        """XLS Export for catalog results"""
        env_objs = []
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        if envelopes:
            envelopes = RepUtils.utConvertToList(envelopes)
            env_objs = [self.unrestrictedTraverse(env, None) for env in envelopes]
        else:
            if not catalog_args:
                catalog_args = self.get_query_args()

                if self.REQUEST.get("sort_on"):
                    catalog_args["sort_on"] = self.REQUEST["sort_on"]
                if self.REQUEST.get("sort_order"):
                    catalog_args["sort_order"] = self.REQUEST["sort_order"]
            if catalog_args:
                brains = catalog.searchResults(**catalog_args)
                if brains:
                    env_objs = [brain.getObject() for brain in brains]

        # only the envelopes the user can view
        security_manager = getSecurityManager()
        env_objs = [
            obj
            for obj in env_objs
            if obj is not None and security_manager.checkPermission(view, obj)
        ]

        wb = xlwt.Workbook()
        sheet = wb.add_sheet("Results")
        header = dict(RepUtils.write_xls_header(sheet))
        idx = 1  # Start from row 1

        for obj in env_objs:
            data = obj.get_export_data()
            if data:
                RepUtils.write_xls_data(data, sheet, header, idx)
                idx += 1
            # break if more than defined self.XLS_max_rows
            if self.XLS_max_rows:
                if idx > self.XLS_max_rows:
                    break

        return self.download_xls(wb, "searchresults.xls")

    security.declareProtected("View", "download_xls")

    def download_xls(self, wb, filename):
        """Return an .xls file"""
        # xlwt writes the BIFF/OLE2 container as bytes, so this must be a
        # BytesIO: on Python 3 a StringIO raises "string argument expected,
        # got 'bytes'".
        xls = BytesIO()
        wb.save(xls)
        xls.seek(0)

        self.REQUEST.response.setHeader(
            "Content-type", "application/vnd.ms-excel; charset=utf-8"
        )
        self.REQUEST.response.setHeader(
            "Content-Disposition", "attachment; filename={0}".format(filename)
        )

        return xls.read()

    security.declareProtected(view_management_screens, "zip_cache_cleanup")

    def zip_cache_cleanup(self, days=7):
        """Deletes files older than days."""
        return RepUtils.cleanup_zip_cache(days=days)

    security.declareProtected("View", "jsonify")

    def jsonify(self, value, ensure_ascii=False):
        """Return the value as JSON"""
        self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        return json.dumps(value, indent=4, ensure_ascii=ensure_ascii)

    security.declareProtected(view_management_screens, "get_left_menu_tmpl")

    def get_left_menu_tmpl(self, username=None):
        """Get the left menu template for username."""
        sm = getSecurityManager()
        nobody = SpecialUsers.nobody
        left_hand_tmpl = self.unrestrictedTraverse("/left_menu_buttons")
        root = self.unrestrictedTraverse("/")
        tmp_user = None
        try:
            try:
                if username:
                    # Get the user with roles populated
                    tmp_user = root.acl_users.getUserById(username)
                    # If the user can't be found, use a nobody account
                if not tmp_user:
                    tmp_user = nobody

                newSecurityManager(None, tmp_user)
                # Get the template rendered for the username
                return left_hand_tmpl(context=root)
            except Exception:
                # If special exception handlers are needed, run them here
                raise
        finally:
            # Restore the old security manager
            setSecurityManager(sm)

    @ram.cache(lambda *args: time() // (60 * 60 * 12))  # 12 hours
    def get_main_cols(self):
        root = self.getPhysicalRoot()
        collections = root.objectValues(METATYPE_COLLECTION)
        collections.sort(key=lambda x: x.title_or_id().lower())

        return collections

    @zpublish(False)
    def find_col_with_different_id(self, parent, metadata):
        """Find collection that may have a different id in the parent coll"""
        relevant = ["country", "dataflow_uris", "locality", "parent"]
        result = None
        # Verify that we have metadata and that we have dataflow_uris in it
        if metadata:
            for coll in parent.objectValues(METATYPE_COLLECTION):
                if coll.title == metadata.get("title"):
                    result = coll
                    break
                # Run check only if the collection id is auto-generated
                if (
                    coll.id.startswith("col")
                    and len(coll.id) == 9
                    and metadata.get("dataflow_uris")
                ):
                    differs = []
                    for attr in relevant:
                        if attr == "parent":
                            coll_attr = "/".join(coll.getParentNode().getPhysicalPath())
                        else:
                            coll_attr = getattr(coll, attr, None)
                        if coll_attr != metadata.get(attr, None):
                            differs.append(True)
                            break
                    if not differs:
                        result = coll
                        break

        return result

    @staticmethod
    def _sync_local_roles(local_c, local_roles):
        """Give each entity of local_roles its roles on local_c; return the
        ones that changed. Roles are only replaced, never all removed."""
        roles_info = {}
        revoked = set()
        for entity, roles in local_roles:
            cur_roles = local_c.get_local_roles_for_userid(entity)
            if tuple(roles) != cur_roles:
                # We're not removing roles from clients
                # local_c.manage_delLocalRoles([entity])
                if roles:
                    roles_info[entity] = roles
                    local_c.manage_setLocalRoles(entity, roles)
                    revoked |= set(cur_roles or ()) - set(roles)
                    logger.info("[SYNC] Setting roles: {} for {}".format(roles, entity))
        if revoked:
            # what is inside no longer lists them as allowed: once for all
            notify(LocalRolesChangedEvent(local_c, revoked))
        return roles_info

    security.declareProtected(view_management_screens, "sync_collection")

    def sync_collection(self):
        """Sync local collection from remote collection"""
        collection = self.REQUEST.form.get("collection")
        auth = (
            os.environ.get("COLLECTION_SYNC_USER", ""),
            os.environ.get("COLLECTION_SYNC_PASS", ""),
        )
        results = []
        remote_depl = "://".join(
            [
                collection.split("://")[0],
                collection.split("://")[-1].split("/")[0],
            ]
        )
        collections = collection.split("://")[-1].split("/")[1:]
        collection = ""
        for coll in collections:
            if coll:
                metadata = None
                collection = "/".join([collection, coll])
                result = {
                    "action": None,
                }
                try:
                    url = "/".join([remote_depl, collection, "metadata"])
                    headers = {"Accept": CONTENT_TYPE_JSON}
                    depl = self.REQUEST.SERVER_URL.split("://")[-1].split(".")[0]
                    data = {"deployment": depl}
                    res = requests.post(url, auth=auth, headers=headers, data=data)
                    if res.ok:
                        metadata = RepUtils.encode_dict(res.json())
                    elif res.status_code == 404:
                        # If the metadata can't be found, it means it has been
                        #  deleted, but we're not deleting it from the clients
                        pass
                    else:
                        msg = (
                            "[SYNC] Unable to retrieve remote collection "
                            "metadata: {}".format(res.status_code)
                        )
                        logger.error(msg)
                        return self.jsonify({"error": msg})
                except Exception as e:
                    msg = (
                        "[SYNC] Unable to retrieve remote collection "
                        "metadata: {}".format(str(e))
                    )
                    logger.exception(msg)
                    return self.jsonify({"error": msg})
                if metadata:
                    local_c = self.unrestrictedTraverse(collection, None)
                    if not local_c:
                        pcpath = "/".join(collection.split("/")[:-1])
                        local_diff_id = None
                        if pcpath:
                            parent = self.unrestrictedTraverse(pcpath)
                            local_diff_id = self.find_col_with_different_id(
                                parent, metadata
                            )
                        else:
                            continue
                    col_args = deepcopy(metadata)
                    for arg in [
                        "local_roles",
                        "modification_time",
                        "parent",
                        "restricted",
                    ]:
                        del col_args[arg]
                    if not local_c:
                        if not local_diff_id:
                            allow_colls = getattr(parent, "allow_collections", None)
                            chg_allow_colls = False
                            if not allow_colls:
                                parent.allow_collections = 1
                                chg_allow_colls = True
                            parent.manage_addCollection(**col_args)
                            if chg_allow_colls:
                                parent.allow_collections = 0
                            local_c = self.unrestrictedTraverse(collection)
                            logger.info(
                                "[SYNC] Created collection: {}".format(
                                    local_c.absolute_url()
                                )
                            )
                            result["action"] = "created"
                        else:
                            # Check if can_move_released prevents renaming
                            can_move = getattr(parent, "can_move_released", False)
                            chg_can_move = False
                            if not can_move:
                                chg_can_move = True
                                parent.can_move_released = True
                            # Rename existing collection with different id
                            parent.manage_renameObject(
                                local_diff_id.id, metadata.get("id")
                            )
                            local_c = self.unrestrictedTraverse(collection)
                            if chg_can_move:
                                del parent.can_move_released
                            logger.info(
                                "[SYNC] Renamed collection: {}".format(
                                    local_c.absolute_url()
                                )
                            )
                            result["action"] = "modified"
                        logger.info(
                            "[SYNC] Created collection: {}".format(
                                local_c.absolute_url()
                            )
                        )

                        result["collection"] = local_c.absolute_url()
                        result["metadata"] = col_args
                    else:
                        changed = False
                        for key in col_args:
                            if key == "allow_referrals":
                                if local_c.are_referrals_allowed() != col_args[key]:
                                    changed = True
                                    break
                            elif getattr(local_c, key) != col_args[key]:
                                changed = True
                                break
                        if changed:
                            del col_args["id"]
                            result["action"] = "modified"
                            result["collection"] = local_c.absolute_url()
                            result["metadata"] = col_args
                            local_c.manage_editCollection(**col_args)
                            logger.info(
                                "[SYNC] Updated collection: {} - {}".format(
                                    local_c.absolute_url(), col_args
                                )
                            )
                    roles_info = self._sync_local_roles(
                        local_c, metadata.get("local_roles")
                    )
                    if roles_info:
                        result["action"] = "modified"
                        result["collection"] = local_c.absolute_url()
                        result["roles"] = roles_info
                    local_c.reindexObject()
                    results.append(result)
        return self.jsonify(results)

    def init_cols_sync(self):
        query = {"meta_type": METATYPE_COLLECTION}
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        brains = catalog.searchResults(**query)
        data = PersistentMapping()
        for brain in brains:
            data[brain.getPath()] = {
                "modified": brain.bobobase_modification_time.HTML4(),
                "ack": PersistentList(),
            }

        return data


InitializeClass(ReportekEngine)


class EngineMacrosView(BrowserView):
    """View that exposes template macros without rendering the template."""

    # Zope 5 verbose security can deny access to attributes on browser view
    # instances used only as macro containers unless the class explicitly allows
    # traversal to its public attributes.
    __allow_access_to_unprotected_subobjects__ = {"macros": True}

    _template = ViewPageTemplateFile("zpt/engineMacros.zpt")

    @property
    def macros(self):
        return self._template.macros
