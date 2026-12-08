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


"""Collection object
Collections are the basic container objects and are analogous to directories.
$Id$"""

import json
import logging
import numbers
import operator
import os
from datetime import datetime
from decimal import Decimal, InvalidOperation

import requests
from AccessControl import ClassSecurityInfo, getSecurityManager
from AccessControl.class_init import InitializeClass
from AccessControl.Permissions import (
    change_permissions,
    manage_users,
    view_management_screens,
)
from AccessControl.requestmethod import requestmethod
from App.Common import package_home
from DateTime import DateTime
from OFS.Folder import Folder
from zope.event import notify
from zope.interface import implementer
from zope.lifecycleevent import ObjectModifiedEvent
from ZPublisher.BaseRequest import BaseRequest

import Products
from Products.PageTemplates.PageTemplateFile import PageTemplateFile
from Products.Reportek.CatalogAware import CatalogAware
from Products.Reportek import config
from Products.Reportek.config import (
    DEPLOYMENT_BDR,
    REPORTEK_DEPLOYMENT,
    permission_manage_properties_collections,
)
from Products.Reportek.constants import (
    CONTENT_TYPE_JSON,
    DEFAULT_CATALOG,
    METATYPE_COLLECTION,
    METATYPE_ENVELOPE,
)
from Products.Reportek.events import LocalRolesChangedEvent
from Products.Reportek.interfaces import ICollection
from Products.Reportek.modification_date import set_reportek_modification_date
from Products.Reportek.paginator import DiggPaginator, EmptyPage, InvalidPage
from Products.Reportek.rabbitmq import queue_msg
from Products.Reportek.RepUtils import DFlowCatalogAware, getToolByName
from Products.Reportek.permissions import (
    add_collections,
    add_envelopes,
    change_collections,
)
from ZPublisher import zpublish

# import constants
from . import Envelope, Referral, RepUtils, constants
from .reportekcontent import ReportekContent
from .Toolz import Toolz

logger = logging.getLogger(__name__)
__version__ = "$Revision$"[11:-2]

manage_addCollectionForm = PageTemplateFile(
    os.path.join(package_home(globals()), "zpt/collection/add.zpt")
)

security = ClassSecurityInfo()


def manage_addCollection(
    self,
    title,
    descr,
    year,
    endyear,
    partofyear,
    country,
    locality,
    dataflow_uris,
    allow_collections=0,
    allow_envelopes=0,
    allow_referrals=0,
    id="",
    REQUEST=None,
    old_company_id=None,
):
    """Add a new Collection object"""
    if isinstance(self, Collection) and not self.allow_collections:
        raise ValueError(
            "The collection does not allow child collections to be created."
        )
    if id == "":
        id = RepUtils.generate_id("col")
    ob = Collection(
        id,
        title,
        year,
        endyear,
        partofyear,
        country,
        locality,
        descr,
        dataflow_uris,
        allow_collections,
        allow_envelopes,
    )
    if old_company_id:
        ob.old_company_id = old_company_id

    if isinstance(self, Collection):
        if allow_referrals != self.are_referrals_allowed():
            ob.prop_allowed_referrals = allow_referrals
        # If parent collection is restricted, set the child restricted
        if self.restricted:
            ob.restricted = True

    self._setObject(id, ob)

    if REQUEST is not None:
        # Return to containers's view
        return REQUEST.RESPONSE.redirect(self.absolute_url())


def _is_numeric(val):
    """True for real numbers, excluding booleans."""
    return isinstance(val, numbers.Real) and not isinstance(val, bool)


def _raw_sort_value(ob, sort_on, getter):
    """Extract the raw sort value of `ob` for `get_children`.

    `sort_on` is either a callable applied to `ob`, or an attribute name;
    `getter` is a precomputed ``operator.attrgetter(sort_on)`` (or None).
    Bound methods are called with no arguments. Any failure yields None.
    """
    if callable(sort_on):
        try:
            return sort_on(ob)
        except Exception:
            return None

    if getter is not None:
        try:
            val = getter(ob)
        except Exception:
            val = getattr(ob, sort_on, None)
    else:
        val = getattr(ob, sort_on, None)

    # If it's a bound method, call it (no args)
    if callable(val):
        try:
            return val()
        except Exception:
            return None
    return val


def _normalize_sort_value(val):
    """Map a raw value to a (type_rank, comparable) pair for sorting.

    The type rank groups values by kind so heterogeneous values order
    deterministically: numbers, dates, strings, None, then everything else.
    """
    if val is None:
        return (3, None)  # None last
    if _is_numeric(val):
        return (0, val)
    if isinstance(val, str):
        try:
            return (2, val.lower())
        except Exception:
            return (2, str(val).lower())
    try:
        if hasattr(val, "ISO8601"):
            try:
                return (1, val.ISO8601())
            except Exception:
                return (4, repr(val))
        if hasattr(val, "isoformat"):
            try:
                return (1, val.isoformat())
            except Exception:
                return (4, repr(val))
    except Exception:
        return (4, repr(val))
    return (4, repr(val))


def _tie_breaker(ob):
    """Stable tie-breaker for equal sort keys: the object id."""
    try:
        if hasattr(ob, "getId"):
            tid = ob.getId()
            if tid is not None:
                return tid
    except Exception:
        pass
    return "id-%s" % (id(ob),)


@implementer(ICollection)
class BaseCollection(ReportekContent):
    """BaseCollection class."""


class Collection(CatalogAware, Folder, Toolz, DFlowCatalogAware, BaseCollection):
    """
    Collections are basic container objects that provide a standard
    interface for object management. Collection objects also implement
    a management interface and can have arbitrary properties.
    """

    meta_type = METATYPE_COLLECTION
    icon = "++resource++images/collection.gif"
    security = ClassSecurityInfo()

    manage_options = (
        Folder.manage_options[:3]
        + (
            {
                "label": "Settings",
                "action": "manage_prop",
                "help": ("Reportek", "Collection_Properties.stx"),
            },
            {"label": "List of reporters", "action": "get_users_list"},
            {"label": "Company details", "action": "company_details"},
        )
        + Folder.manage_options[3:]
    )

    def __init__(
        self,
        id,
        title="",
        year="",
        endyear="",
        partofyear="",
        country="",
        locality="",
        descr="",
        dataflow_uris=[],
        allow_collections=0,
        allow_envelopes=0,
    ):
        """constructor"""
        set_reportek_modification_date(self)
        self.id = id
        self.title = title
        try:
            self.year = int(year)
        except Exception:
            self.year = ""
        try:
            self.endyear = int(endyear)
        except Exception:
            self.endyear = ""
        if self.year == "" and self.endyear != "":
            self.year = self.endyear
        self.partofyear = partofyear
        self.country = country
        self.locality = locality
        self.descr = descr
        self.released = 0
        self.dataflow_uris = dataflow_uris
        self.allow_collections = allow_collections
        self.allow_envelopes = allow_envelopes

    security.declareProtected(change_collections, "manage_cutObjects")
    security.declareProtected(change_collections, "manage_copyObjects")
    security.declareProtected(change_collections, "manage_pasteObjects")
    security.declareProtected(change_collections, "manage_renameForm")
    security.declareProtected(change_collections, "manage_renameObject")
    security.declareProtected(change_collections, "manage_renameObjects")

    def all_meta_types(self, interfaces=None):
        """
        What can you put inside me? Checks if the legal products are
        actually installed in Zope
        """
        types = [
            "LDAPUserFolder",
            "User Folder",
            "Script (Python)",
            "DTML Method",
            "DTML Document",
            "XMLRPC Method",
        ]
        y = []

        if self.allow_collections:
            y.append(
                {
                    "name": METATYPE_COLLECTION,
                    "action": "manage_addCollectionForm",
                    "permission": add_collections,
                }
            )
            types.append("Repository Referral")
        if self.allow_envelopes:
            y.append(
                {
                    "name": METATYPE_ENVELOPE,
                    "action": "manage_addEnvelopeForm",
                    "permission": add_envelopes,
                }
            )
            if not self.allow_collections:
                types.append("Repository Referral")

        for x in Products.meta_types:
            if x["name"] in types:
                y.append(x)
        return y

    security.declareProtected(view_management_screens, "manage_main_inh")

    def manage_main_inh(self, *args, **kw):
        """Inherited manage_main from Folder."""
        return Folder.manage_main.__of__(self)(*args, **kw)

    security.declareProtected("View", "manage_main")

    def manage_main(self, *args, **kw):
        """Define manage main to be context aware"""
        if getSecurityManager().checkPermission(view_management_screens, self):
            return self.manage_main_inh(*args, **kw)
        else:
            return self.index_html(*args, **kw)

    security.declareProtected(add_collections, "manage_addCollectionForm")
    manage_addCollectionForm = manage_addCollectionForm

    security.declareProtected(add_collections, "manage_addCollection")
    manage_addCollection = manage_addCollection

    security.declareProtected(add_envelopes, "manage_addEnvelopeForm")
    manage_addEnvelopeForm = Envelope.manage_addEnvelopeForm

    security.declareProtected(add_envelopes, "manage_addEnvelope")
    manage_addEnvelope = Envelope.manage_addEnvelope

    security.declareProtected(add_envelopes, "manage_addReferralForm")
    manage_addReferralForm = Referral.manage_addReferralForm

    security.declareProtected(add_envelopes, "manage_addReferral")
    manage_addReferral = Referral.manage_addReferral

    security.declareProtected("View", "index_html")
    index_html = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/collection/index.zpt")
    )

    security.declareProtected(change_collections, "manage_prop")
    manage_prop = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/collection/prop.zpt")
    )

    _get_users_list = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/collection/users.zpt")
    )

    security.declareProtected("View", "company_details")
    company_details = PageTemplateFile("zpt/collection/company_details.zpt", globals())

    security.declareProtected("View", "other_reports")
    other_reports = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/collection/other_reports.zpt")
    )

    def local_defined_roles(self):
        return self.__ac_local_roles__

    def local_defined_users(self):
        if isinstance(self.__ac_local_roles__, dict):
            return list(self.__ac_local_roles__.keys())

    def local_unique_roles(self):
        return set(role for roles in self.__ac_local_roles__.values() for role in roles)

    security.declareProtected(manage_users, "get_users_list")

    def get_users_list(self, REQUEST):
        """List accounts with the reporter and client roles for current
        folder and subfolders
        """
        role_param = REQUEST.get("role", "")
        members = {}
        global_members = {}
        catalog = getattr(self, constants.DEFAULT_CATALOG)
        ldap_groups = self.getLDAPGroups()
        # retrieve the global accounts from PAS role assignments
        roles_plugin = getattr(self.acl_users, "roles", None)
        if roles_plugin is not None:
            for role in ["Reporter", "Client"]:
                if (
                    role_param
                    and role_param in ["Reporter", "Client"]
                    and role != role_param
                ):
                    continue
                for member, title in roles_plugin.listAssignedPrincipals(role):
                    if member in global_members:
                        global_members[member]["roles"].append(role)
                    else:
                        global_members[member] = {
                            "type": "group" if member in ldap_groups else "user",
                            "roles": [role],
                        }
        # retrieve the local accounts
        folders = catalog.searchResults(
            **dict(meta_type=[METATYPE_COLLECTION], path=self.absolute_url(1))
        )
        for folder in folders:
            context = catalog.getobject(folder.data_record_id_)
            for member, roles in context.get_local_roles():
                for role in list(roles):
                    if role_param and role_param in ["Reporter", "Client"]:
                        if role == role_param:
                            if member in members:
                                members[member]["roles"].append([context, [role]])
                            else:
                                u_type = "user"
                                if member in ldap_groups:
                                    u_type = "group"
                                members[member] = {
                                    "type": u_type,
                                    "roles": [[context, [role]]],
                                }
                    else:
                        if role in ["Reporter", "Client"]:
                            if member in members:
                                members[member]["roles"].append([context, list(roles)])
                            else:
                                u_type = "user"
                                if member in ldap_groups:
                                    u_type = "group"
                                members[member] = {
                                    "type": u_type,
                                    "roles": [[context, list(roles)]],
                                }

        return self._get_users_list(
            REQUEST,
            members=members,
            global_members=global_members,
            groups=bool(ldap_groups),
        )

    security.declarePublic("years")

    def years(self):
        """Return the range of years the object pertains to"""
        if self.year == "":
            return ""
        if self.endyear == "":
            return [self.year]
        if int(self.year) > int(self.endyear):
            return list(range(int(self.endyear), int(self.year) + 1))
        else:
            return list(range(int(self.year), int(self.endyear) + 1))

    def getEngine(self):
        """Returns the Reportek engine object"""
        return getattr(self, constants.ENGINE_ID)

    @zpublish(False)
    def getDataflowMappingsContainer(self):
        """ """
        return getattr(self, constants.DATAFLOW_MAPPINGS, None)

    @zpublish(False)
    def getCountryName(self, country_uri=None):
        """Return country name from the country uri."""
        dummycounty = {"name": "Unknown", "iso": "xx"}
        engine = self.getEngine()
        if country_uri:
            try:
                return next(
                    x["name"]
                    for x in engine.localities_table()
                    if x["uri"] == country_uri
                )
            except Exception:
                return dummycounty["name"]
        return engine.localities_dict().get(self.country, dummycounty)["name"]

    @zpublish(False)
    def getCountryCode(self, country_uri=None):
        """Return country ISO code from the country uri."""
        dummycounty = {"name": "Unknown", "iso": "xx"}
        engine = self.getEngine()
        if country_uri:
            try:
                return next(
                    x["iso"]
                    for x in engine.localities_table()
                    if x["uri"] == country_uri
                )
            except Exception:
                return dummycounty["iso"]
        return engine.localities_dict().get(self.country, dummycounty)["iso"]

    security.declareProtected("View", "get_dataflow_uris")

    def get_dataflow_uris(self):
        """Return a list of dataflow URIs for the collection.

        Returns:
            list: A list of dataflow URIs. For FGAS or ODS collections with
                terminated dataflows, returns only the active
                dataflow URI if present in collection's dataflows.
                Otherwise returns all collection's dataflow URIs.
        """
        try:
            # Get dataflow URIs with a default empty list
            dataflow_uris = getattr(self, "dataflow_uris", [])

            # If no terminated dataflows, return all dataflow URIs
            if not self.num_terminated_dataflows():
                return dataflow_uris

            # Special handling for FGAS/ODS collections
            if self.is_fgas() or self.is_ods():
                domain = "FGAS" if self.is_fgas() else "ODS"
                try:
                    engine = self.getEngine()
                    active_dataflow = engine.get_active_df(domain)

                    # Return active dataflow if it's in collection's dataflows
                    if active_dataflow in dataflow_uris:
                        return [active_dataflow]
                except AttributeError as e:
                    logger.exception(
                        "Failed to get active FGAS dataflow: {}".format(str(e))
                    )

            return dataflow_uris

        except Exception as e:
            logger.exception("Error retrieving dataflow URIs: {}".format(str(e)))
            return []

    security.declarePublic("num_terminated_dataflows")

    def num_terminated_dataflows(self):
        """Returns the number of terminated dataflows"""
        amount = 0
        engine = self.getEngine()
        for df in self.dataflow_uris:
            dfobj = engine.dataflow_lookup(df)
            if dfobj.get("terminated", "0") == "1":
                amount += 1
        return amount

    security.declarePublic("active_locks")

    @zpublish(False)
    def active_locks(self, for_creation=True):
        """Return {uri: record} for the locks closing this collection."""
        return self.getEngine().get_locks(
            self.get_dataflow_uris(),
            collection=self,
            for_creation=for_creation,
            context=self,
        )

    security.declarePublic("lock_notice")

    @zpublish(False)
    def lock_notice(self):
        """What to tell the viewer about the locks on this collection."""
        return self.getEngine().get_lock_notice(
            self.get_dataflow_uris(),
            collection=self,
            for_creation=True,
            context=self,
        )

    security.declarePublic("has_reported")

    @zpublish(False)
    def has_reported(self, reporting_year, year_basis="years"):
        """Return True if a delivery for that year has been completed here.

        Completed means released and completed its workflow.
        """
        if not reporting_year:
            return False
        cache_key = (self.getPhysicalPath(), reporting_year, year_basis)
        cache = getattr(self.REQUEST, "_reportek_has_reported", None)
        if cache is None:
            cache = {}
            try:
                self.REQUEST._reportek_has_reported = cache
            except AttributeError:
                cache = None
        if cache is not None and cache_key in cache:
            return cache[cache_key]

        catalog = getToolByName(self, constants.DEFAULT_CATALOG, None)
        reported = False
        if catalog is not None:
            query = {
                "meta_type": METATYPE_ENVELOPE,
                "path": "/".join(self.getPhysicalPath()),
                "released": 1,
                "status": "complete",
            }
            if year_basis == "reportingdate":
                year = int(reporting_year)
                query["reportingdate"] = {
                    "query": (
                        DateTime("{}/01/01".format(year)),
                        DateTime("{}/12/31 23:59:59".format(year)),
                    ),
                    "range": "min:max",
                }
            else:
                query["years"] = int(reporting_year)
            reported = bool(catalog.searchResults(**query))
        if cache is not None:
            cache[cache_key] = reported
        return reported

    security.declareProtected(
        permission_manage_properties_collections, "manage_editCollection"
    )

    def manage_editCollection(
        self,
        title,
        descr,
        year,
        endyear,
        partofyear,
        locality,
        country="",
        allow_collections=0,
        allow_envelopes=0,
        allow_referrals=0,
        dataflow_uris=[],
        REQUEST=None,
    ):
        """Manage the edited values"""
        self.title = title
        try:
            self.year = int(year)
        except Exception:
            self.year = ""
        try:
            self.endyear = int(endyear)
        except Exception:
            self.endyear = ""
        self.partofyear = partofyear
        self.country = country
        self.locality = locality
        self.descr = descr
        self.allow_collections = allow_collections
        self.allow_envelopes = allow_envelopes
        if allow_referrals != self.are_referrals_allowed():
            self.prop_allowed_referrals = allow_referrals

        self.dataflow_uris = dataflow_uris
        # update ZCatalog
        self.reindexObject()
        notify(ObjectModifiedEvent(self))
        if REQUEST is not None:
            return self.messageDialog(
                message="The properties of %s have been changed!" % self.id,
                action="",
            )

    security.declareProtected(change_collections, "manage_editCategories")

    def manage_editCategories(self, REQUEST=None):
        """Manage the edited values"""
        # update ZCatalog
        self.reindexObject()
        if REQUEST is not None:
            return self.messageDialog(
                message="The categories of %s have been changed!" % self.id,
                action="",
            )

    security.declareProtected(
        permission_manage_properties_collections, "manage_changeCollection"
    )

    def manage_changeCollection(
        self,
        title=None,
        year=None,
        endyear=None,
        partofyear=None,
        country=None,
        locality=None,
        descr=None,
        allow_collections=None,
        allow_envelopes=None,
        dataflow_uris=None,
        REQUEST=None,
    ):
        """Manage the edited values"""
        if title is not None:
            self.title = title
        if year is not None:
            self.year = int(year)
        if endyear is not None:
            self.endyear = int(endyear)
        if partofyear is not None:
            self.partofyear = partofyear
        if country is not None:
            self.country = country
        if locality is not None:
            self.locality = locality
        if descr is not None:
            self.descr = descr
        if allow_collections is not None:
            self.allow_collections = allow_collections
        if allow_envelopes is not None:
            self.allow_envelopes = allow_envelopes
        if dataflow_uris is not None:
            self.dataflow_uris = dataflow_uris
        # update ZCatalog
        self.reindexObject()
        notify(ObjectModifiedEvent(self))
        if REQUEST is not None:
            return self.messageDialog(
                message="The properties of %s have been changed!" % self.id,
                action="",
            )

    security.declareProtected("Use OpenFlow", "worklist")
    worklist = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/collection/worklist.zpt")
    )

    security.declareProtected("View", "collection_tabs")
    collection_tabs = PageTemplateFile(
        os.path.join(package_home(globals()), "zpt/collection/tabs.zpt")
    )

    security.declarePublic("getWorkitemsForWorklist")

    @zpublish(False)
    def getWorkitemsForWorklist(self, p_ret=None):
        """Returns active and inactive workitems from all child envelopes"""
        if p_ret is None:
            p_ret = []
        # loop the envelopes
        for l_env in self.objectValues(METATYPE_ENVELOPE):
            p_ret.extend(l_env.getListOfWorkitems(["active", "inactive"]))
        # loop the subcollections
        for l_coll in self.objectValues(METATYPE_COLLECTION):
            l_coll.getWorkitemsForWorklist(p_ret)
        return p_ret

    def changeQueryString(self, p_query_string, p_parameter, p_value):
        """given the QUERY_STRING part of an URL, the function searches for
        the parameter p_parameter and gives it the value p_value
        """
        l_ret = ""
        try:
            l_encountered = 0
            for l_item in p_query_string.split("&"):
                l_param, l_value = l_item.split("=")
                if l_param == p_parameter:
                    l_ret = p_query_string.replace(
                        p_parameter + "=" + l_value,
                        p_parameter + "=" + str(p_value),
                    )
                    l_encountered = 1
            if l_encountered == 0:
                l_ret = p_query_string + "&" + p_parameter + "=" + p_value
        except Exception:
            l_ret = p_parameter + "=" + str(p_value)
        return l_ret

    def changeQueryString2(self, p_query_string, p_parameter=None, p_value=None):
        """given the QUERY_STRING part of an URL, the function does the
        following:
        - if type(p_parameter) is str  searches for the parameter
            p_parameter and gives it the value p_value
        - if type(p_parameter) is dict searches for all the keys
            in ditionary and gives them the values from the dictionary
        - if the p_value is in None the key is removed (works the same
            with dictionary)
        """
        l_query_array = self.changeQueryString2Dict(
            p_query_string, p_parameter, p_value
        )
        return "&".join(str(x) + "=" + str(l_query_array[x]) for x in l_query_array)

    def changeQueryString2Dict(self, p_query_string, p_parameter=None, p_value=None):
        """returns the array for changeQueryString2"""
        # store the {key,value} pair in a dictionary
        l_query_array = {}
        l_items = p_query_string.split("&")
        for i in l_items:
            l_temp = i.split("=")
            l_key = l_temp[0]
            l_value = "=".join(l_temp[1:])
            l_query_array[l_key] = l_value

        if isinstance(p_parameter, dict):
            # if p_parameter is a dictionary pass through every element
            l_input_array = p_parameter
            for i in list(l_input_array.keys()):
                if l_input_array[i] is None:
                    try:
                        del l_query_array[i]
                    except Exception:
                        pass
                else:
                    l_query_array[i] = l_input_array[i]
        else:
            if p_value is None:
                try:
                    del l_query_array[p_parameter]
                except Exception:
                    pass
            else:
                l_query_array[p_parameter] = p_value
        return l_query_array

    def localities_rod(self):
        engine = self.getEngine()
        if engine:
            return engine.localities_rod()

    def dataflow_rod(self):
        engine = self.getEngine()
        if engine:
            return engine.dataflow_rod()

    @property
    def company_id(self):
        company_id = getattr(self, "_company_id", None)
        if not company_id:
            company_id = getattr(self, "old_company_id", None)
        return company_id

    @company_id.setter
    def company_id(self, value):
        self._company_id = value

    @zpublish(False)
    def get_zope_company_meta(self):
        """Return the company meta attached to the collection"""

        def cname(obj):
            try:
                parent = obj.getParentNode()
            except Exception:
                return (None, None)
            if hasattr(obj, "_company_id") and not hasattr(parent, "_company_id"):
                return (obj.title, obj.getId())
            else:
                return cname(parent)

        return cname(self)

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

    security.declareProtected(change_permissions, "manage_addLocalRoles")

    @requestmethod("POST")
    def manage_addLocalRoles(self, userid, roles, REQUEST=None):
        super(Collection, self).manage_addLocalRoles(userid, roles)
        if REQUEST is not None:
            if hasattr(self, "reindexObject"):
                self.reindexObject()
            stat = "Your changes have been saved."
            return self.manage_listLocalRoles(self, REQUEST, stat=stat)

    security.declareProtected(change_permissions, "manage_setLocalRoles")

    @requestmethod("POST")
    def manage_setLocalRoles(self, userid, roles, REQUEST=None):
        previous = set(self.get_local_roles_for_userid(userid) or ())
        super(Collection, self).manage_setLocalRoles(userid, roles)
        if REQUEST is not None:
            if hasattr(self, "reindexObject"):
                self.reindexObject()
            if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
                changed = previous | set(roles or ())
                notify(LocalRolesChangedEvent(self, changed))
            stat = "Your changes have been saved."
            return self.manage_listLocalRoles(self, REQUEST, stat=stat)

    security.declareProtected(change_permissions, "manage_delLocalRoles")

    def manage_delLocalRoles(self, userids, REQUEST=None):
        """Remove all local roles for a user."""
        previous = set()
        for uid in userids or ():
            previous.update(self.get_local_roles_for_userid(uid) or ())
        super(Collection, self).manage_delLocalRoles(userids)
        if REQUEST is not None:
            if hasattr(self, "reindexObject"):
                self.reindexObject()
            if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
                notify(LocalRolesChangedEvent(self, previous))
            stat = "Your changes have been saved."
            return self.manage_listLocalRoles(self, REQUEST, stat=stat)

    security.declareProtected(add_envelopes, "get_company_data")

    def get_company_data(self):
        """Retrieve company data by interrogating the appropriate registry
        based on the collection's obligations.

        Results are cached on the REQUEST for the duration of a single
        request so that company_status(), portal_registration_date(),
        company_types(), etc. don't each make a separate HTTP call.
        """
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            try:
                request = getattr(self, "REQUEST", None)
                if not isinstance(request, BaseRequest):
                    request = None
            except AttributeError:
                request = None

            if request is not None:
                cache_key = "_get_company_data_{}".format(self.absolute_url_path())
                cached = request.get(cache_key)
                if cached is not None:
                    return cached

            engine = self.getEngine()
            registry = engine.get_registry(self)
            if self.company_id and registry:
                registry_name = getattr(registry, "registry_name", None)
                if registry_name == "FGAS Registry":
                    domain = "FGAS"
                    for obl in self.dataflow_uris:
                        if obl in engine.er_ods_obligations:
                            domain = "ODS"
                            break
                    data = registry.get_company_details(self.company_id, domain=domain)
                else:
                    # For BDR-Registry, get the domain from the top-level path
                    domain = (
                        self.getPhysicalPath()[1]
                        if len(self.getPhysicalPath()) > 1
                        else None
                    )
                    data = registry.get_company_details(self.company_id, domain=domain)
                if data:
                    data["registry"] = registry_name

                if request is not None:
                    request.set(cache_key, data)

                return data

    security.declareProtected("View", "company_status")

    def company_status(self):
        """Retrieve the status of the collection's associated company"""
        status = "DISABLED"
        data = self.get_company_data()
        if data:
            if not data.get("status"):
                if data.get("active"):
                    status = "VALID"
            else:
                return data.get("status", "N/A")

        return status

    def _get_licences_data(self, registry_method, all_years=False):
        """Helper method to fetch licence data from registry"""
        res = {"licences": [], "result": "Ok", "message": ""}

        if REPORTEK_DEPLOYMENT != DEPLOYMENT_BDR:
            return res

        if not registry_method:
            return res

        engine = self.getEngine()
        registry = engine.get_registry(self)

        if not (self.company_id and registry):
            return res

        registry_name = getattr(registry, "registry_name", None)
        if registry_name != "FGAS Registry":
            return res

        domain = "FGAS"
        for obl in self.dataflow_uris:
            if obl in engine.er_ods_obligations:
                domain = "ODS"
                break

        data = json.loads(self.REQUEST.get("BODY") or "{}")
        if not isinstance(data, dict):
            res["result"] = "Fail"
            res["message"] = "Malformed body"
            return res

        year = self.REQUEST.get("year")
        if not year:
            if all_years:
                year = ""
            elif "year" in data:
                year = str(data.get("year"))
                del data["year"]
            else:
                # Default to the previous year
                year = str(DateTime().year() - 1)

        response = registry_method(
            self.company_id,
            domain=domain,
            year=year,
            data=json.dumps(data),
        )

        if response is not None:
            if response.status_code != requests.codes.ok:
                res["result"] = "Fail"
                res["message"] = response.reason
            else:
                response_data = response.json()
                # Handle both dict and list responses
                if isinstance(response_data, dict):
                    res.update(response_data)
                elif isinstance(response_data, list):
                    res["licences"] = response_data
                else:
                    res["licences"] = response_data
                res["result"] = "Ok"
                res["message"] = ""
        else:
            res["result"] = "Fail"
            res["message"] = None

        return res

    security.declareProtected("View", "aggregated_multi_year_licences")

    def aggregated_multi_year_licences(self, all_years=False):
        """Return the ODS multi year licences for the company"""
        self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        engine = self.getEngine()
        registry = engine.get_registry(self)
        res = self._get_licences_data(
            registry.get_aggregated_multi_year_licences if registry else None,
            all_years=all_years,
        )

        return json.dumps(res, indent=4)

    security.declareProtected("View", "aggregated_licences")

    def aggregated_licences(self, all_years=False):
        """Return the ODS licences for the company"""
        self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        engine = self.getEngine()
        registry = engine.get_registry(self)
        res = self._get_licences_data(
            registry.get_company_licences if registry else None,
            all_years=all_years,
        )

        return json.dumps(res, indent=4)

    security.declareProtected("View", "aggregated_licences_listing")

    def aggregated_licences_listing(self):
        """Licence list for use in the company detail view"""
        data = []
        raw_data = self.aggregated_multi_year_licences(all_years=True)
        if raw_data:
            raw_data = json.loads(raw_data)
            data = raw_data["licences"]
        return json.dumps(data, indent=4)

    security.declareProtected("View", "process_agent_uses")

    def process_agent_uses(self):
        """Return the ODS process agent uses for the company"""
        res = {"result": "Ok", "message": ""}
        self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            engine = self.getEngine()
            registry = engine.get_registry(self)

            if self.company_id and registry:
                registry_name = getattr(registry, "registry_name", None)
                if registry_name == "FGAS Registry":
                    domain = "FGAS"
                    for obl in self.dataflow_uris:
                        if obl in engine.er_ods_obligations:
                            domain = "ODS"
                            break

                    data = json.loads(self.REQUEST.get("BODY") or "{}")
                    if not isinstance(data, dict):
                        res["result"] = "Fail"
                        res["message"] = "Malformed body"
                    response = registry.get_company_paus(self.company_id, domain=domain)
                    if response is not None:
                        if response.status_code != requests.codes.ok:
                            res["result"] = "Fail"
                            res["message"] = response.reason
                        else:
                            res.update(response.json())
                            res["result"] = "Ok"
                            res["message"] = ""
                    else:
                        res["result"] = "Fail"
                        res["message"] = None

            return json.dumps(res, indent=4)

    security.declareProtected("View", "process_agent_uses_listing")

    def process_agent_uses_listing(self):
        """PAU listing used in company detail view"""
        data = []
        raw_data = self.process_agent_uses()
        if raw_data:
            raw_data = json.loads(raw_data)
            paus_per_year = raw_data.get(self.company_id)
            for year, paus in list(paus_per_year.items()):
                for pau in paus:
                    pau["year"] = year
                    data.append(pau)
        return json.dumps(data, indent=4)

    security.declareProtected("View", "stocks")

    def stocks(self):
        """Return the ODS stocks for the company"""
        res = {"result": "Ok", "message": ""}
        self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            engine = self.getEngine()
            registry = engine.get_registry(self)

            if self.company_id and registry:
                registry_name = getattr(registry, "registry_name", None)
                if registry_name == "FGAS Registry":
                    response = registry.get_company_stocks(self.company_id)
                    if response is not None:
                        if response.status_code != requests.codes.ok:
                            res["result"] = "Fail"
                            res["message"] = response.reason
                        else:
                            res.update(response.json())
                            res["result"] = "Ok"
                            res["message"] = ""
                    else:
                        res["result"] = "Fail"
                        res["message"] = None

        return json.dumps(res, indent=4)

    security.declareProtected("View", "stock_listing")

    def stock_listing(self):
        """Stock listing used in company detail view"""
        data = []
        raw_data = self.stocks()
        if raw_data:
            raw_data = json.loads(raw_data)
            stocks_per_year = raw_data.get(self.company_id)
            for year, stocks in list(stocks_per_year.items()):
                for stock in stocks:
                    stock["year"] = year
                    data.append(stock)
        return json.dumps(data, indent=4)

    security.declareProtected("View", "company_ids_match")

    def company_ids_match(self):
        """Return the ODS stocks for the company"""
        res = {
            "match": 0,
        }
        self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            new_id = self.REQUEST.get("new_id", "")
            old_id = self.REQUEST.get("old_id", "")
            new_company_id = getattr(self, "_company_id", "")
            old_company_id = getattr(self, "old_company_id", "")
            if new_id and new_company_id and old_id and old_company_id:
                if new_id == new_company_id and old_id == old_company_id:
                    res["match"] = 1

        return json.dumps(res, indent=4)

    def get_company_details_short(self):
        res = {}
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            engine = self.getEngine()
            registry = engine.get_registry(self)

            if self.company_id and registry:
                registry_name = getattr(registry, "registry_name", None)
                if registry_name == "FGAS Registry":
                    domain = "FGAS"
                    for obl in self.dataflow_uris:
                        if obl in engine.er_ods_obligations:
                            domain = "ODS"
                            break

                    res = registry.get_company_details_short(
                        self.company_id, domain=domain
                    )
        return res

    security.declareProtected("View", "company_details_short")

    def company_details_short(self):
        """Return the short company details"""
        self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
        res = self.get_company_details_short()
        return json.dumps(res, indent=4)

    security.declareProtected("View", "company_types")

    def company_types(self):
        """Retrieve the types of the collection's associated company"""
        c_types = []
        data = self.get_company_data()
        if data:
            for c_type in data.get("types", "").split(","):
                if c_type:
                    c_types.append(c_type)

        return c_types

    security.declareProtected("View", "portal_registration_date")

    def portal_registration_date(self):
        """Retrieve the portal_registration_date of the collection's
        associated company
        """
        data = self.get_company_data()

        if data:
            reg_date = data.get("date_registered")
            strftime = "%Y-%m-%d %H:%M:%S"
            if not reg_date:
                reg_date = data.get("date_created")
                strftime = "%d/%m/%Y"

            try:
                pr_date = DateTime(datetime.strptime(reg_date, strftime))
            except ValueError:
                pr_date = None

            return pr_date

    @zpublish(False)
    def is_valid(self):
        """Return False if BDR deployment and associated company status is
        disabled, otherwise True
        """
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            company_status = self.company_status()

            if company_status:
                if company_status != "VALID":
                    return False

        return True

    @zpublish(False)
    def has_company_checks_failed(self):
        """Return True if BDR deployment and company checks failed"""
        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            raw_data = self.get_company_data()
            if raw_data:
                checks_passed = raw_data.get("check_passed", False)
                registry = raw_data.get("registry")
                if not checks_passed and registry == "FGAS Registry":
                    return True
        return False

    @zpublish(False)
    def allowed_envelopes(self):
        """Return False if the collection's associated company is disabled"""
        if self.has_company_checks_failed():
            return False

        return self.allow_envelopes

    @zpublish(False)
    def are_referrals_allowed(self):
        """Check through aquisition if referrals are allowed"""
        return getattr(self, "prop_allowed_referrals", 1)

    security.declareProtected(view_management_screens, "metadata")

    def metadata(self):
        """Collection metadata in JSON"""

        depl = self.REQUEST.form.get("deployment", None)
        if depl:
            engine = self.unrestrictedTraverse("ReportekEngine", None)
            engine.set_depl_col_synced(
                depl,
                "/".join(self.getPhysicalPath()),
                self.bobobase_modification_time().HTML4(),
            )

        result = {
            "id": self.id,
            "title": self.title,
            "descr": self.descr,
            "year": self.year,
            "endyear": self.endyear,
            "partofyear": self.partofyear,
            "country": self.country,
            "locality": self.locality,
            "dataflow_uris": list(self.dataflow_uris),
            "allow_collections": self.allow_collections,
            "allow_envelopes": self.allow_envelopes,
            "allow_referrals": self.are_referrals_allowed(),
            "restricted": self.restricted,
            "parent": "/".join(self.getParentNode().getPhysicalPath()),
            "modification_time": self.bobobase_modification_time().HTML4(),
            "local_roles": self.get_local_roles(),
        }
        accept = self.REQUEST.environ.get("HTTP_ACCEPT")
        if accept == CONTENT_TYPE_JSON:
            self.REQUEST.RESPONSE.setHeader("Content-Type", CONTENT_TYPE_JSON)
            return json.dumps(result, indent=4)

        return result

    def notify_sync(self):
        engine = self.getEngine()
        if getattr(engine, "col_sync_rmq", False):
            queue_msg(RepUtils.service_url(self), queue="collections_sync")

    security.declareProtected(add_envelopes, "get_company_details")

    def get_company_details(self):
        """Company details tab view"""
        data = {}
        raw_data = self.get_company_data()
        if raw_data:
            alt_address = raw_data.get("address", {})
            alt_street_name = alt_address.get("street", "")
            alt_street_no = alt_address.get("number", "")
            alt_street = ""
            if alt_street_name:
                alt_street += alt_street_name
            if alt_street_no:
                alt_street = alt_street + " " + alt_street_no

            street = raw_data.get("addr_street", alt_street)
            city = raw_data.get("addr_place1", raw_data.get("address", {}).get("city"))
            country = raw_data.get("country", raw_data.get("country_code"))
            data = {
                "name": raw_data.get("name"),
                "status": self.company_status(),
                "address": {"city": city, "street": street},
                "country": country.upper(),
                "vat": raw_data.get("vat_number", raw_data.get("vat")),
                "portal_registration_date": self.portal_registration_date(),
                "registry": {"FGAS Registry": "European Registry"}.get(
                    raw_data.get("registry"), raw_data.get("registry")
                ),
                "businessprofile": raw_data.get("businessprofile", []),
                "domain": raw_data.get("domain", ""),
            }

        return data

    @zpublish(False)
    def get_company_collections(self):
        """Get the company collections, to be used by other_reports for
        Managers
        """

        def get_colls(paths):
            """Paths is a dictionary {'paths': [], 'prev_paths': []}"""
            acc_paths = list(set(paths.get("paths") + paths.get("prev_paths")))
            colls = {"rw": [], "ro": []}
            for colPath in acc_paths:
                path = (
                    str(colPath)
                    if colPath.startswith("/")
                    else "/{}".format(str(colPath))
                )
                try:
                    if colPath in paths.get("paths"):
                        colls["rw"].append(self.unrestrictedTraverse(path))
                    else:
                        colls["ro"].append(self.unrestrictedTraverse(path))
                except Exception:
                    pass

            return colls

        if REPORTEK_DEPLOYMENT == DEPLOYMENT_BDR:
            engine = self.getEngine()
            registry = engine.get_registry(self)
            if self.company_id and registry:
                registry_name = getattr(registry, "registry_name", None)
                if registry_name == "FGAS Registry":
                    domain = "FGAS"
                    for obl in self.dataflow_uris:
                        if obl in engine.er_ods_obligations:
                            domain = "ODS"
                            break
                    c_data = registry.getCompanyDetailsById(
                        self.company_id, domain=domain
                    )
                    if c_data:
                        path = c_data.get("path", None)
                        paths = [path] if path else []
                        data = get_colls(
                            {
                                "paths": paths,
                                "prev_paths": c_data.get("previous_paths"),
                            }
                        )
                        return data

    def get_released_envelopes(self):
        path = "/".join(self.getPhysicalPath())
        query = {
            "meta_type": METATYPE_ENVELOPE,
            "released": 1,
            "sort_on": "reportingdate",
            "sort_order": "reverse",
            "path": {"query": path, "depth": 1},
        }
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        envs = catalog.searchResults(**query)

        return envs

    def get_latest_env_reportingdate(self):
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        if catalog is not None:
            path = "/".join(self.getPhysicalPath())
            brains = catalog.searchResults(
                meta_type=METATYPE_ENVELOPE,
                sort_on="reportingdate",
                sort_order="reverse",
                sort_limit=1,
                path={"query": path, "depth": 1},
            )
            if brains:
                obj = brains[0].getObject()
                if obj is not None:
                    return obj.reportingdate
            return None
        envs = self.get_children(METATYPE_ENVELOPE, "reportingdate")
        if envs:
            return envs[0].reportingdate

    @zpublish(False)
    def get_children(self, m_types, sort_on, desc=1):
        """Return sorted children."""
        objs = self.objectValues(m_types)

        getter = None
        if not callable(sort_on):
            try:
                getter = operator.attrgetter(sort_on)
            except Exception:
                getter = None

        def key_for(ob):
            raw = _raw_sort_value(ob, sort_on, getter)
            typ, norm = _normalize_sort_value(raw)
            return (typ, norm, _tie_breaker(ob))

        return sorted(objs, key=key_for, reverse=bool(desc))

    security.declareProtected("View", "get_envelopes_listing_page_size")

    @zpublish(False)
    def get_envelopes_listing_page_size(self):
        """Return the number of envelopes per page of the listing, or 0 if all
        of them are listed."""
        return config.ENVELOPES_LISTING_PAGE_SIZE

    security.declareProtected("View", "get_envelopes_pager")

    @zpublish(False)
    def get_envelopes_pager(self, envelopes, REQUEST=None):
        """Return the page of `envelopes` to list, or None to list them all.

        A collection with more envelopes than ENVELOPES_LISTING_PAGE_SIZE is
        listed in pages (the `page` request parameter), unless all of them are
        asked for with `show=all`.
        """
        size = self.get_envelopes_listing_page_size()
        if not size or len(envelopes) <= size:
            return None
        request = REQUEST if REQUEST is not None else getattr(self, "REQUEST", {})
        if request.get("show") == "all":
            return None
        paginator = DiggPaginator(envelopes, size, body=5, padding=2)
        try:
            page = int(request.get("page", "1"))
        except (TypeError, ValueError):
            page = 1
        try:
            return paginator.page(page)
        except (EmptyPage, InvalidPage):
            return paginator.page(paginator.num_pages)

    @zpublish(False)
    def get_catalog_children(self, m_types, sort_on, sort_order="reverse"):
        path = "/".join(self.getPhysicalPath())
        query = {
            "meta_type": m_types,
            "sort_on": sort_on,
            "sort_order": sort_order,
            "path": {"query": path, "depth": 1},
        }
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        return catalog.searchResults(**query)

    security.declareProtected("View", "get_domain")

    def get_domain(self, df_type=None):
        """Return the domain type (FGAS or ODS).

        Results are cached on the REQUEST for the duration of a single
        request so that repeated is_fgas/is_ods/is_fgas_verification
        calls don't re-compute.
        """
        try:
            request = getattr(self, "REQUEST", None)
            if not isinstance(request, BaseRequest):
                request = None
        except AttributeError:
            request = None

        if request is not None:
            cache_key = "_get_domain_{}_{}".format(self.absolute_url_path(), df_type)
            cached = request.get(cache_key)
            if cached is not None:
                return cached

        engine = self.getEngine()
        if engine:
            result = engine.get_df_domain(self.dataflow_uris, df_type)
        else:
            result = False

        if request is not None:
            request.set(cache_key, result)

        return result

    security.declareProtected("View", "is_fgas")

    def is_fgas(self):
        """Return True if the collection is a FGAS collection."""

        return self.get_domain(df_type="undertakings") == "FGAS"

    security.declareProtected("View", "is_fgas_verification")

    def is_fgas_verification(self):
        """Return True if the collection is a FGAS verification collection."""

        return self.get_domain(df_type="verification") == "FGAS"

    security.declareProtected("View", "is_ods")

    def is_ods(self):
        """Return True if the collection is an ODS collection."""
        return self.get_domain(df_type="undertakings") == "ODS"

    security.declareProtected("View", "get_audit_collection")

    def get_audit_collection(self):
        """Return the audit subcollection."""
        if not self.is_fgas():
            return None
        try:
            return self.restrictedTraverse("col_fgas_ver")
        except AttributeError:
            return None

    security.declareProtected("View", "get_auditable_data_reports")

    def get_auditable_data_reports(self):
        """Return the auditable data reports."""
        if not self.is_fgas_verification():
            return []
        import plone.protect.interfaces
        from zope.interface import alsoProvides

        if hasattr(plone.protect.interfaces, "IDisableCSRFProtection"):
            alsoProvides(self.REQUEST, plone.protect.interfaces.IDisableCSRFProtection)
        # This is a bit weird here, since we expect this to be called
        # from envelopes from audit collection, which is a
        # subcollection of the FGAS collection.
        res = []
        rep_coll = self.getParentNode()
        envs = rep_coll.objectValues(METATYPE_ENVELOPE)
        envs = [env for env in envs if env.is_auditable()]
        MKEYS = [
            "tr_09C",
            "tr_09F",
            "tr_13Bb",
            "tr_13D",
            "tr_5C_exempted_CO2e",
        ]
        for env in envs:
            docs = [
                r
                for r in env.objectValues("Report Document")
                if r.content_type == "text/xml"
            ]

            if not docs:
                continue

            # asume that there's only one element here
            doc = docs[0]
            metadata = doc.metadata

            mdata = {
                "id": env.id,
                "url": env.absolute_url(),
                "title": env.title,
                "year": env.year,
                "reportingdate": env.reportingdate.HTML4(),
            }
            for key in MKEYS:
                try:
                    if key in metadata:
                        amount = metadata.get(key, {}).get("Amount")
                        try:
                            mdata[key] = Decimal(amount) if amount is not None else None
                        except (
                            InvalidOperation,
                            ValueError,
                            KeyError,
                            TypeError,
                        ):
                            mdata[key] = None
                    else:
                        mdata[key] = None
                except (ValueError, KeyError, TypeError):
                    mdata[key] = None
            res.append(mdata)
        return res

    security.declareProtected("View", "is_newest_released")

    def is_newest_released(self, env_id):
        """Return True if it's the newest released envelope in context."""
        envs = self.get_released_envelopes()
        if envs and envs[0].id == env_id:
            return True
        return False

    @property
    def Description(self):
        if isinstance(self.descr, bytes):
            return self.descr.decode("utf-8", errors="replace")

        return self.descr

    def add_envelope(self, **kwargs):
        # Add envelope with the Manager role. To be called by Applications.
        RepUtils.execute_under_special_role(
            self, "Manager", self.manage_addEnvelope, **kwargs
        )

    security.declareProtected(view_management_screens, "set_restricted")

    def set_restricted(self, permission, roles, acquire=0, REQUEST=None):
        """
        Restrict access to the named objects.
        Figure out what roles exist, but don't give access to
        anonymous and authenticated
        """
        self.manage_permission(
            permission_to_manage=permission, roles=roles, acquire=acquire
        )
        self.restricted = True
        self.reindexObject()

    @property
    def restricted(self):
        return getattr(self, "_restricted", False)

    @restricted.setter
    def restricted(self, value):
        self._restricted = bool(value)

    @property
    def macros(self):
        """return the template macros"""
        return RepUtils.load_template("zpt/collection/macros.zpt", self).macros


InitializeClass(Collection)
