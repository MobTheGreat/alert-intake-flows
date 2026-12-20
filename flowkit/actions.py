"""Small helpers that write the action JSON of a flow definition."""

SCHEMA = "https://schema.management.azure.com/providers/Microsoft.Logic/schemas/2016-06-01/workflowdefinition.json#"
EXCEL = {"apiId": "/providers/Microsoft.PowerApps/apis/shared_excelonlinebusiness",
         "connectionName": "shared_excelonlinebusiness"}
SHAREPOINT = {"apiId": "/providers/Microsoft.PowerApps/apis/shared_sharepointonline",
              "connectionName": "shared_sharepointonline"}
TEAMS = {"apiId": "/providers/Microsoft.PowerApps/apis/shared_teams", "connectionName": "shared_teams"}
OUTLOOK = {"apiId": "/providers/Microsoft.PowerApps/apis/shared_office365", "connectionName": "shared_office365"}
PARAMS = {"$authentication": {"defaultValue": {}, "type": "SecureObject"},
          "$connections": {"defaultValue": {}, "type": "Object"}}
# Excel can be busy or the workbook locked for a few seconds: try again before the step fails
EXCEL_RETRY = {"type": "exponential", "count": 4, "interval": "PT10S", "minimumInterval": "PT5S",
               "maximumInterval": "PT1M"}
ONE_AT_A_TIME = {"concurrency": {"repetitions": 1}}


def after(*names, status=("Succeeded",)):
    return {n: list(status) for n in names}


def op(host, operation_id, params, run_after=None, retry=None, paginate=None):
    a = {"type": "OpenApiConnection", "runAfter": run_after or {},
         "inputs": {"parameters": params, "host": {**host, "operationId": operation_id}}}
    if retry:
        a["inputs"]["retryPolicy"] = retry
    if paginate:
        a["runtimeConfiguration"] = {"paginationPolicy": {"minimumItemCount": paginate}}
    return a


def compose(value, run_after=None):
    return {"type": "Compose", "inputs": value, "runAfter": run_after or {}}


def query(frm, where, run_after=None):
    """Filter array."""
    return {"type": "Query", "inputs": {"from": frm, "where": where}, "runAfter": run_after or {}}


def select(frm, sel, run_after=None):
    return {"type": "Select", "inputs": {"from": frm, "select": sel}, "runAfter": run_after or {}}


def cond(bool_expr, true_actions, false_actions=None, run_after=None):
    """Condition, in the designer's own 'expression is equal to true' form."""
    return {"type": "If", "expression": {"and": [{"equals": [f"@{bool_expr}", True]}]},
            "actions": true_actions, "else": {"actions": false_actions or {}}, "runAfter": run_after or {}}


def foreach(items, actions, run_after=None):
    """Apply to each, one item at a time (the loops here set variables or add rows in order)."""
    return {"type": "Foreach", "foreach": items, "actions": actions, "runAfter": run_after or {},
            "runtimeConfiguration": ONE_AT_A_TIME}


def until(expr, actions, run_after=None, count=60, timeout="PT30M"):
    return {"type": "Until", "expression": expr, "limit": {"count": count, "timeout": timeout},
            "actions": actions, "runAfter": run_after or {}}


def terminate(status, message=None, run_after=None):
    t = {"type": "Terminate", "inputs": {"runStatus": status}, "runAfter": run_after or {}}
    if message:
        t["inputs"]["runError"] = {"code": "AlertFlow", "message": message}
    return t


def var(name, typ, value, run_after=None):
    return {"type": "InitializeVariable", "runAfter": run_after or {},
            "inputs": {"variables": [{"name": name, "type": typ, "value": value}]}}


def setvar(name, value, run_after=None):
    return {"type": "SetVariable", "inputs": {"name": name, "value": value}, "runAfter": run_after or {}}


def append(name, value, run_after=None):
    """Append to array variable."""
    return {"type": "AppendToArrayVariable", "inputs": {"name": name, "value": value}, "runAfter": run_after or {}}


def increment(name, value=1, run_after=None):
    return {"type": "IncrementVariable", "inputs": {"name": name, "value": value}, "runAfter": run_after or {}}


def definition(triggers, actions):
    return {"$schema": SCHEMA, "contentVersion": "1.0.0.0", "parameters": PARAMS, "triggers": triggers,
            "actions": actions}
