import base64
import binascii
import html
import logging
import re
from io import StringIO
from pathlib import Path

import requests

# Zope imports
from AccessControl import ClassSecurityInfo
from AccessControl.class_init import InitializeClass
from App.Dialogs import MessageDialog
from DateTime import DateTime
from OFS.Folder import Folder
from zope.interface import implementer
from ZPublisher import zpublish

from Products.PageTemplates.PageTemplateFile import PageTemplateFile
from Products.Reportek import constants
from Products.Reportek.CatalogAware import CatalogAware
from Products.Reportek.constants import (
    METATYPE_ACTIVITY,
    METATYPE_PROCESS,
    METATYPE_TRANSITION,
)
from Products.Reportek.interfaces import IProcess
from Products.Reportek.permissions import manage_openflow
from Products.Reportek.RepUtils import getToolByName, safe_redirect_url

# Product imports
from .activity import activity
from .transition import transition

CycleError = "CycleError"  # For _topsort()

logger = logging.getLogger("Reportek")
# seconds to wait for the converters to draw a workflow graph
GRAPHVIZ_TIMEOUT = 60
# a name graphviz takes as it is; any other is written as a quoted string
DOT_ID = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*$")
DOT_KEYWORDS = {"node", "edge", "graph", "digraph", "subgraph", "strict"}

manage_addProcessForm = PageTemplateFile("zpt/Workflow/process_add.zpt", globals())


def manage_addProcess(
    self,
    id,
    title="",
    description="",
    BeginEnd=None,
    priority=0,
    begin=None,
    end=None,
    REQUEST=None,
    app_folder=None,
    restricted=False,
):
    """ """
    p = process(
        id,
        title,
        description,
        BeginEnd,
        priority,
        begin,
        end,
        restricted=restricted,
    )
    self._setObject(id, p)
    if app_folder:
        app_folder_path = "/" + constants.APPLICATIONS_FOLDER_ID
        app_folder = self.restrictedTraverse(app_folder_path)
        app_folder.manage_addFolder(id=id, title=title)

    if REQUEST:
        REQUEST.RESPONSE.redirect("manage_main")


@implementer(IProcess)
class process(CatalogAware, Folder):
    """A process is a collection of activities and transitions.
    The process map is given by the linking of activities by transitions.
    Each process instance is described by a instance"""

    meta_type = METATYPE_PROCESS

    security = ClassSecurityInfo()
    icon = "++resource++images/Process.gif"

    _properties = (
        {"id": "title", "type": "string", "mode": "w"},
        {"id": "description", "type": "text", "mode": "w"},
        {
            "id": "begin",
            "type": "selection",
            "mode": "w",
            "select_variable": "listActivities",
        },
        {
            "id": "end",
            "type": "selection",
            "mode": "w",
            "select_variable": "listActivities",
        },
        {"id": "priority", "type": "int", "mode": "w"},
        {"id": "restricted", "type": "boolean", "mode": "w"},
    )

    manage_options = (
        (
            {"label": "Map", "action": "index_html"},
            {"label": "Roles", "action": "manage_role_table"},
            {"label": "Restrictions", "action": "manage_process_restrictions"},
        )
        + Folder.manage_options[0:1]
        + Folder.manage_options[2:]
    )

    def __init__(
        self,
        id,
        title,
        description,
        BeginEnd,
        priority,
        begin,
        end,
        restricted=False,
    ):
        self.id = id
        self.title = title
        self.description = description
        self.created = DateTime()
        self.priority = priority
        self._restricted = restricted
        if BeginEnd:
            self.addActivity("Begin")
            self.addActivity("End")
            self.begin = "Begin"
            self.end = "End"
        else:
            if begin:
                self.begin = begin
            else:
                self.begin = ""
            if end:
                self.end = end
            else:
                self.end = ""

    @property
    def restricted(self):
        return getattr(self, "_restricted", False)

    @restricted.setter
    def restricted(self, value):
        self._restricted = value

    security.declareProtected(manage_openflow, "manage_addActivityForm")
    manage_addActivityForm = PageTemplateFile(
        "zpt/Workflow/activity_add.zpt", globals()
    )

    security.declareProtected(manage_openflow, "manage_addTransitionForm")
    manage_addTransitionForm = PageTemplateFile(
        "zpt/Workflow/transition_add.zpt", globals()
    )

    security.declareProtected(manage_openflow, "index_html")
    index_html = PageTemplateFile("zpt/Workflow/process_map.zpt", globals())

    security.declareProtected(manage_openflow, "jsIeSupport")

    def jsIeSupport(self):
        return """<!--[if IE]>
    <script>
        var png = $('<img src="%s/workflow_graph">');
        $('.workflow-graph #process_graph').replaceWith(png);
        $('#legend').css({'display': 'inline'});
    </script>
<![endif]-->""" % self.absolute_url()

    security.declareProtected(manage_openflow, "manage_process_restrictions")
    manage_process_restrictions = PageTemplateFile(
        "zpt/Workflow/process_restrictions.zpt", globals()
    )

    security.declareProtected(manage_openflow, "manage_role_table")
    manage_role_table = PageTemplateFile(
        "zpt/Workflow/manage_role_table.zpt", globals()
    )

    def manage_role_table_submit(self, REQUEST):
        """Modify roles for activities in this process"""
        for role in self.valid_roles():
            activities = REQUEST.form.get("activities-" + role, [])
            self.aq_parent.editActivitiesPullableOnRole(role, self.getId(), activities)
        return self.manage_role_table(manage_tabs_message="Roles updated")

    def get_process_restrictions(self):
        restrictions = self.getRestrictionsOnRole()
        return restrictions.get(self.getId(), {})

    def role_has_permission(self, role, permission):
        p_restrictions = self.get_process_restrictions()
        if role in p_restrictions.get(permission, []):
            return True

    def permissions_acquired(self):
        p_restrictions = self.get_process_restrictions()
        return p_restrictions.get("Acquire", False)

    security.declareProtected(manage_openflow, "manage_restrictions_table_submit")

    def manage_restrictions_table_submit(self):
        """Modify View permission role assignment for collections with
        mapped dataflow
        """
        roles = ["Manager"]
        permission = "View"
        acquire = 0
        fails = []
        self.restricted = True
        for role in self.valid_roles():
            if "viewp-{}".format(role) in self.REQUEST.form:
                roles.append(role)
        if self.REQUEST.form.get("acquire", "off") == "on":
            acquire = 1
        brains = self.get_process_colls(self.getId())
        for brain in brains:
            col = brain.getObject()
            try:
                col.set_restricted(permission, roles, acquire=acquire)
            except Exception:
                fails.append(col.absolute_url())

        if fails:
            return MessageDialog(
                title="Warning!",
                message="Unable to set restrictions for: " + str(",".join(fails)),
                action="manage_process_restrictions",
            )
        else:
            self.setRestrictionsOnRole(self.getId(), permission, roles, acquire=acquire)

        return self.manage_process_restrictions(
            manage_tabs_message="Restrictions updated"
        )

    def listActivities(self):
        return sorted(self.objectIds(METATYPE_ACTIVITY))

    @zpublish(False)
    def listUnreferedActivities(self):
        """Return a list of activities with no transitions going to them."""
        activities = {}  # use dict in order to avoid duplicates
        for t in self.objectValues(METATYPE_TRANSITION):
            activities[t.From] = ""
            activities[t.To] = ""
        return list(activities.keys())

    def _topsort(self, pairlist):
        numpreds = {}  # elt -> # of predecessors
        successors = {}  # elt -> list of successors
        for first, second in pairlist:
            # make sure every elt is a key in numpreds
            if first not in numpreds:
                numpreds[first] = 0
            if second not in numpreds:
                numpreds[second] = 0

            # since first < second, second gains a pred ...
            numpreds[second] = numpreds[second] + 1

            # ... and first gains a succ
            if first in successors:
                successors[first].append(second)
            else:
                successors[first] = [second]

        # suck up everything without a predecessor
        answer = list(
            filter(
                lambda x, numpreds=numpreds: numpreds[x] == 0,
                list(numpreds.keys()),
            )
        )

        # for everything in answer, knock down the pred count on
        # its successors; note that answer grows *in* the loop
        for x in answer:
            del numpreds[x]
            if x in successors:
                for y in successors[x]:
                    numpreds[y] = numpreds[y] - 1
                    if numpreds[y] == 0:
                        answer.append(y)
                # following "del" isn't needed; just makes
                # CycleError details easier to grasp
                del successors[x]

        if numpreds:
            # everything in numpreds has at least one successor ->
            # there's a cycle
            raise CycleError(answer, numpreds, successors)
        return answer

    security.declarePublic("listActivitiesSorted")

    def listActivitiesSorted(self):
        """This is a method to sort the activities topologically
        Only those that have transitions
        Beware of loops
        Just for fun
        """
        transpairs = []
        froms = [self.begin]
        for t in self.objectValues(METATYPE_TRANSITION):
            if t.To != self.begin:
                transpairs.append((self.begin, t.To))
            if t.From != self.end:
                transpairs.append((t.From, self.end))
            if t.To not in froms:
                transpairs.append((t.From, t.To))
            froms.append(t.From)
        return self._topsort(transpairs)

    security.declareProtected(manage_openflow, "addActivity")

    def addActivity(
        self,
        id,
        split_mode="and",
        join_mode="and",
        self_assignable=1,
        start_mode=0,
        finish_mode=0,
        subflow="",
        push_application="",
        application="",
        title="",
        parameters="",
        description="",
        kind="standard",
        complete_automatically=1,
        REQUEST=None,
    ):
        """adds the activity and eventually sets the process begin and
        end activity
        """
        a = activity(
            id=id,
            join_mode=join_mode,
            split_mode=split_mode,
            self_assignable=self_assignable,
            start_mode=start_mode,
            finish_mode=finish_mode,
            subflow=subflow,
            push_application=push_application,
            application=application,
            title=title,
            parameters=parameters,
            description=description,
            complete_automatically=complete_automatically,
            kind=kind,
        )
        self._setObject(id, a)
        if REQUEST:
            REQUEST.RESPONSE.redirect("index_html")

    security.declareProtected(manage_openflow, "addTransition")

    def addTransition(self, id, From, To, condition=None, description="", REQUEST=None):
        """adds a transition"""
        t = transition(id, From, To, condition, description)
        self._setObject(t.id, t)
        if REQUEST:
            REQUEST.RESPONSE.redirect(
                safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
            )

    security.declareProtected(manage_openflow, "manage_delObjects")

    def manage_delObjects(self, ids=[], REQUEST=None):
        """override default method to handle better the redirection"""
        catalog = getToolByName(self, constants.DEFAULT_CATALOG, None)
        for activity_id in [
            id for id in ids if id in self.objectIds(METATYPE_ACTIVITY)
        ]:
            # fallout all the workitems that have this activity id
            for wi in catalog.searchResults(
                **dict(
                    meta_type="Workitem",
                    process_path=self.absolute_url(1),
                    activity_id=activity_id,
                    status=["active", "inactive"],
                )
            ):
                wi_obj = self.Catalog.getobject(wi.data_record_id_)
                wi_obj.aq_parent.falloutWorkitem(wi.id)
        Folder.manage_delObjects(self, ids)
        if REQUEST:
            REQUEST.RESPONSE.redirect(
                safe_redirect_url(REQUEST.get("HTTP_REFERER", ""), self)
            )

    security.declarePublic("workflow_graph_help")

    def workflow_graph_help(self, REQUEST, RESPONSE):
        """Workflow graph description"""
        dot = Path(__file__).parent / "www" / "workflow_graph_description.dot"
        out, content_type = self._graphviz(dot.read_bytes())
        RESPONSE.setHeader("Content-Type", content_type)
        return out

    security.declarePublic("workflow_graph_legend")

    def workflow_graph_legend(self):
        """legend for the workflow graph"""
        shorts = process_to_dot(self)["shorts"]
        slist = [{"short_name": shorts[s], "long_name": s} for s in shorts]
        return sorted(slist, key=lambda i: i["short_name"])

    security.declarePublic("workflow_graph")

    def workflow_graph(self, REQUEST, RESPONSE, output="png"):
        """graphical representation of the workflow state machine"""
        graph_data = process_to_dot(self)
        out, content_type = self._graphviz(graph_data["dot"], svg=output == "svg")
        RESPONSE.setHeader("Content-Type", content_type)
        return out

    def _graphviz(self, dot, svg=False):
        """The graph drawn by the converters, as PNG (or SVG), and its
        content type; the error image when they cannot draw it."""
        converter_path = "convert/graphviz_svg" if svg else "convert/graphviz"
        url = self.Converters.get_local_http_converters_url() + converter_path
        try:
            resp = requests.post(url, files={"file": dot}, timeout=GRAPHVIZ_TIMEOUT)
        except requests.RequestException as err:
            logger.warning("Workflow graph: the converter at %s failed: %s", url, err)
        else:
            if resp.status_code == 200:
                return resp.content, "image/svg+xml" if svg else "image/png"
            logger.warning(
                "Workflow graph: the converter at %s answered %s: %s",
                url,
                resp.status_code,
                _converter_error(resp)[:500],
            )
        www = Path(__file__).parent / "www"
        return (www / "images" / "graphviz-error.png").read_bytes(), "image/png"


InitializeClass(process)


def _converter_error(resp):
    """The error the converters answered with: graphviz's, which they send
    base64 encoded, or their answer as it is."""
    try:
        return base64.b64decode(resp.content, validate=True).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        return resp.text


def _dot_string(text):
    """``text`` as a quoted graphviz string."""
    escaped = str(text).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _dot_id(name):
    """``name`` as a graphviz id: as it is when graphviz takes it so,
    otherwise quoted."""
    if DOT_ID.match(name) and name.lower() not in DOT_KEYWORDS:
        return name
    return _dot_string(name)


def process_to_dot(process):
    def make_acronym(name):
        return "".join(ch for ch in name if ch.isupper())

    shorts = {"-": "cond"}

    def namify(name, acronym=None):
        if name not in shorts:
            if acronym is None:
                if len(name) < 10:
                    return name
                acronym = make_acronym(name)
            sh0 = sh = acronym
            n = 0
            while sh in list(shorts.values()):
                n += 1
                sh = "%s%d" % (sh0, n)
            shorts[name] = sh
        return shorts[name]

    def node(name):
        return _dot_id(namify(name))

    cond_prefix = "python:"
    link_lines = []
    for t in process.objectValues(METATYPE_TRANSITION):
        short_tr_from = node(t.From)
        short_tr_to = node(t.To)
        # addTransition without a condition stores None
        condition = (t.condition or "").strip()
        cond_desc = condition
        tooltip = "{0} -> {1}".format(t.From, t.To)
        if condition.startswith(cond_prefix):
            condition = condition[len(cond_prefix) :]
        if condition:
            condition = namify(condition, "cond")
        line = "{short_tr_from} -> {short_tr_to}".format(**locals())
        if condition:
            line += ' [ label = "{condition}" fontsize="40.0"] '.format(**locals())
            line += f" [ labeltooltip = {_dot_string(cond_desc)}] "
            url = _dot_string(t.absolute_url(1) + "/manage_workspace")
            line += f' [ URL = {url} target="_top"] '

        link_lines.append(line)

    dot = StringIO()
    dot.write(f"digraph {_dot_string(f'{process.id} workflow')}{{\n")
    dot.write("  rankdir=LR;\n")
    dot.write('  size="10,5"\n')
    # a process made without them has no begin and end activities
    if process.begin:
        dot.write(f"  node [shape = doublecircle]; {node(process.begin)};\n")
    if process.end:
        dot.write(f"  node [shape = doubleoctagon]; {node(process.end)};\n")
    dot.write("  node [shape = circle];\n")

    for line in link_lines:
        dot.write("  " + line + ";\n")

    for act in process.objectValues(METATYPE_ACTIVITY):
        app_details = act.mapped_application_details()
        color = "white"
        if app_details["mapped_by_path"]:
            color = "green"
        elif not app_details["mapped_by_path"] and app_details["path"]:
            color = "orange"
        if app_details["missing"]:
            color = "red"

        label_table = """
            <TABLE BORDER="0" CELLBORDER="1" CELLSPACING="0" CELLPADDING="0">
                <TR>
                    <TD BGCOLOR="{1}"
                        HREF="{2}"
                        HEIGHT="30"
                        TOOLTIP="{3}"><FONT POINT-SIZE="20.0">{4}</FONT></TD>
                </TR>
                <TR>
                    <TD HEIGHT="60"
                        BGCOLOR="{5}"
                    ><FONT POINT-SIZE="50.0">{0}</FONT></TD>
                </TR>
            </TABLE>
        """
        mapping_tooltip = "Not mapped to any application"
        if act.mapped_application_details()["path"]:
            mapping_tooltip = "{0} mapped to {1} {2}".format(
                (
                    "Automatically"
                    if act.mapped_application_details()["mapped_by_path"]
                    else "Manually"
                ),
                ("missing" if act.mapped_application_details()["missing"] else ""),
                act.mapped_application_details()["path"],
            )

        application_url = "/%s/%s/manage_main" % (
            constants.APPLICATIONS_FOLDER_ID,
            process.id,
        )
        if act.mapped_application_details()["path"]:
            application_url = (
                "/" + act.mapped_application_details()["path"] + "/manage_workspace"
            )

        act_color = "white"
        if act.id == process.begin:
            act_color = "lightblue"
        if act.id == process.end:
            act_color = "pink"

        dot.write(
            " {} [shape=none, margin=0, label = <{}> ]; ".format(
                node(act.id),
                label_table.format(
                    # graphviz takes no empty label (a long id without
                    # capitals has an empty short name): a blank one
                    html.escape(namify(act.id)) or " ",
                    color,
                    html.escape(application_url),
                    html.escape(mapping_tooltip),
                    (
                        "AUTO"
                        if act.mapped_application_details()["mapped_by_path"]
                        else "MISS"
                        if act.mapped_application_details()["missing"]
                        else "MAN"
                        if act.mapped_application_details()["path"]
                        else " "
                    ),
                    act_color,
                ),
            )
        )

        dot.write(
            f' {node(act.id)} [ tooltip = {_dot_string(act.id)}, labelfontsize="12"] '
        )
        edit_url = _dot_string(act.id + "/manage_editForm")
        dot.write(f' {node(act.id)} [ URL = {edit_url} target="_top" ] ')

    dot.write("}\n")
    del shorts["-"]

    return {
        "dot": dot.getvalue(),
        "shorts": shorts,
    }
