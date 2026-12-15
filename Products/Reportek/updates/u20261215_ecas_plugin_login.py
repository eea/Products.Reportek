"""The EU Login scripts of /Login call the eCas plugin, which builds the EU
Login URL (with the plugin's minimum authentication level) and keeps the page
to go back to on this site.

/Login/ecas_login and /Login/ecas_logout keep their URLs, which the front
page and the login buttons link to; their old code is logged. Apply it from
ReportekEngine's Migrations tab. If a script is missing, nothing is changed
or recorded, and it can be applied again.
"""

import logging

import transaction

from Products.Reportek.config import DEPLOYMENT_BDR
from Products.Reportek.constants import ECAS_ID
from Products.Reportek.updates import MigrationBase

logger = logging.getLogger(__name__)

VERSION = 28
APPLIES_TO = [DEPLOYMENT_BDR]

SCRIPTS = {
    "ecas_login": (
        "came_from='/'",
        "return container.acl_users.%s.login(came_from)\n" % ECAS_ID,
    ),
    "ecas_logout": (
        "",
        "return container.acl_users.%s.logout()\n" % ECAS_ID,
    ),
}


def log_msg(msg, level="INFO"):
    logger.log(logging.getLevelName(level), msg)
    print(msg)


def use_ecas_plugin_login(app):
    folder = app.unrestrictedTraverse("/Login", None)
    if folder is None:
        log_msg("/Login not found", "WARNING")
        return False
    if app.unrestrictedTraverse("/acl_users/%s" % ECAS_ID, None) is None:
        log_msg("/acl_users/%s not found" % ECAS_ID, "WARNING")
        return False
    scripts = {}
    for script_id in SCRIPTS:
        script = folder._getOb(script_id, None)
        if getattr(script, "meta_type", None) != "Script (Python)":
            log_msg("/Login/%s is not a Python script" % script_id, "WARNING")
            return False
        scripts[script_id] = script
    for script_id, (params, body) in SCRIPTS.items():
        script = scripts[script_id]
        if script.params() == params and script.body() == body:
            log_msg("/Login/%s already calls the plugin" % script_id)
            continue
        log_msg(
            "/Login/%s: replacing (params %r):\n%s"
            % (script_id, script.params(), script.body())
        )
        script.ZPythonScript_edit(params, body)
    transaction.commit()
    return True


@MigrationBase.checkMigration(__name__)
def update(app, skipMigrationCheck=False):
    return use_ecas_plugin_login(app)
