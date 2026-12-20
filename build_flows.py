"""Build the two flow definitions from a config file.

    python build_flows.py [config.json]      (default: sample_data/config.sample.json)

Writes one definition per flow to build/.

Alert intake runs for every new email in a shared mailbox. It reads the alert lines from the email's results table and
adds one row per High or Critical alert to that unit's table in a workbook, never the same alert twice.

Backlog check runs every two hours. It reads the mailbox again for the last hours, works out the rows the same way,
and adds any row a table is missing. It is the safety net for an intake run that failed or never started.

Daily report emails each unit its alerts of the last 24 hours and adds each alert to the unit's answer list in
SharePoint. Answers summary emails how many of them were answered. Weekly report counts the week's alerts by rule
and answer. Shift email sends the alerts new since the last one to the team on shift. Integrity audit counts
duplicates and unreadable rows in every table and list. Health check emails whether every scheduled flow ran on time.
The problem emails (backlog check, integrity audit, health check) are posted to a Teams channel when the mail
connector cannot send them. Each scheduled flow writes one row about its last run in a flow health list, which the health check reads.
"""
import json
import sys
from pathlib import Path

from flowkit import actions as A
from flowkit import expressions as X

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
SETTINGS = "outputs('Settings')"


def load_config(path):
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("timeZone", "mailApiBase", "adminEmail", "reportTo", "shiftTo", "teams", "site",
                "recipientsList", "healthList", "lookbackHours", "minimumAgeMinutes", "workbook", "units", "monitoring"):
        if key not in cfg:
            raise SystemExit(f"{path}: '{key}' is missing")
    for u in cfg["units"]:
        if not (u.get("key") and u.get("sheet") and u.get("table") and u.get("answerList")):
            raise SystemExit(f"{path}: every unit needs key, sheet, table and answerList")
        u["key"] = u["key"].lower()
    return cfg


def settings(cfg):
    """The flow's Settings step: the only place a value is typed in."""
    return A.compose({k: cfg[k] for k in ("timeZone", "mailApiBase", "adminEmail", "reportTo", "shiftTo", "teams", "site",
                                          "recipientsList", "healthList", "lookbackHours", "minimumAgeMinutes",
                                          "units", "monitoring")})


def excel(cfg, operation, params, **kw):
    wb = cfg["workbook"]
    return A.op(A.EXCEL, operation, {"source": wb["source"], "drive": wb["drive"], "file": wb["file"], **params},
                retry=A.EXCEL_RETRY, **kw)


def list_rows(cfg, table, run_after=None):
    """List rows present in a table: every row (pagination on), dates as ISO 8601 text."""
    return excel(cfg, "GetItems", {"table": table, "dateTimeFormat": "ISO 8601"}, run_after=run_after, paginate=5000)


def add_row(cfg, table, row, run_after=None):
    return excel(cfg, "AddRowV2", {"table": table, "item": row}, run_after=run_after)


def sheet_keys(rows_body, run_after):
    """The alert key of every row already in a table."""
    it = "item()"
    event_id = "trim(" + X.text(it + "?['Event ID']") + ")"
    key = X.alert_key(event_id, X.text(it + "?['Rule ID']"), X.text(it + "?['Rule Name']"),
                      X.sheet_time(it + "?['Alert Time']"))
    return A.select(f"@coalesce({rows_body}?['value'],json('[]'))", f"@{key}", run_after)


def parse_actions(cfg, body, subject, sender, received_utc):
    """The steps that turn one email into rows. Each argument is an expression for that part of the email.

    Returns (actions, last step name). The last step, Rows_to_check, holds the rows this email stands for, each with
    a Key that is not written to the workbook."""
    zone = cfg["timeZone"]
    rows = "outputs('Result_rows')"
    cols = "outputs('Columns')"
    cells = X.table_cells("item()")
    it = "item()"
    a_time = X.alert_time(f"{it}?['t']", "outputs('Received')")
    acts = {
        "Text": A.compose("@" + X.capped(f"toLower(concat({X.text(subject)},' ',{X.capped(body)}))")),
        "Units_matched": A.query(f"@{SETTINGS}?['units']", "@contains(outputs('Text'),item()?['key'])",
                                 A.after("Text")),
        "Unit": A.compose("@first(body('Units_matched'))", A.after("Units_matched")),
    }
    inner = {
        "Received": A.compose("@" + X.local_time(received_utc, zone)),
        "Result_table": A.compose("@" + X.results_table(X.capped(body)), A.after("Received")),
        "Result_rows": A.compose("@skip(split(outputs('Result_table'),'<tr'),1)", A.after("Result_table")),
        "Header_cells": A.select("@" + X.table_cells(f"first({rows})"), "@toLower(" + X.cell_text("item()") + ")",
                                 A.after("Result_rows")),
        "Headers": A.compose("@concat('|',join(body('Header_cells'),'|'),'|')", A.after("Header_cells")),
        "Columns": A.compose({k: "@" + X.col_index("outputs('Headers')", names)
                              for k, names in X.RESULT_COLUMNS.items()}, A.after("Headers")),
        # one object per data row of the table, whatever order its columns are in
        "Lines": A.select(f"@skip({rows},min(1,length({rows})))",
                          {k: "@" + X.result_value(cells, f"{cols}?['{k}']") for k in X.RESULT_COLUMNS},
                          A.after("Columns")),
        "Rows": A.select("@body('Lines')", {
            "Email Received": "@outputs('Received')",
            "Alert Time": "@" + a_time,
            "Severity": "@" + X.severity(f"{it}?['s']"),
            "Rule ID": "@" + X.rule_id(f"{it}?['r']"),
            "Rule Name": "@" + X.rule_name(f"{it}?['r']"),
            "Description": "@" + X.capped(X.one_line(f"{it}?['d']"), X.DESCRIPTION_CAP),
            "Unit": "@outputs('Unit')?['sheet']",
            "Sender": "@" + X.text(sender),
            "Email Subject": "@" + X.text(subject),
            "Event ID": f"@trim({it}?['ev'])",
            "Key": "@" + X.alert_key(f"trim({it}?['ev'])", X.rule_id(f"{it}?['r']"), X.rule_name(f"{it}?['r']"),
                                     a_time),
        }, A.after("Lines")),
        "High_rows": A.query("@body('Rows')", "@contains(createArray('High','Critical'),item()?['Severity'])",
                             A.after("Rows")),
        # an alert email with no line that could be read is never dropped silently: it gets a row that says so
        "Parse_check_row": A.compose({
            "Email Received": "@outputs('Received')", "Alert Time": "@outputs('Received')", "Severity": "",
            "Rule ID": "", "Rule Name": "", "Description": X.PARSE_CHECK, "Unit": "@outputs('Unit')?['sheet']",
            "Sender": "@" + X.text(sender), "Email Subject": "@" + X.text(subject), "Event ID": "",
            "Key": "@concat('||',outputs('Received'))"}, A.after("High_rows")),
        "Rows_to_check": A.compose("@if(equals(length(body('Lines')),0),createArray(outputs('Parse_check_row')),"
                                   "body('High_rows'))", A.after("Parse_check_row")),
    }
    return acts, inner


def new_positions(candidates, keys, on_sheet, run_after):
    """Positions in `candidates` of the rows to add: not on the sheet, and the first with their key. Only run when
    there is at least one candidate, because range() needs a count of 1 or more."""
    where = (f"@and(not(contains({on_sheet},{keys}[item()])),"
             f"not(contains(take({keys},item()),{keys}[item()])))")
    return A.query(f"@range(0,length({candidates}))", where, run_after)


def alert_intake(cfg):
    t = "triggerBody()"
    acts, inner = parse_actions(cfg, f"{t}?['body']", f"{t}?['subject']", f"{t}?['from']",
                                f"{t}?['receivedDateTime']")
    table = "@outputs('Unit')?['table']"
    inner["If_rows"] = A.cond("greater(length(outputs('Rows_to_check')),0)", {
        "List_rows": list_rows(cfg, table),
        "Sheet_keys": sheet_keys("body('List_rows')", A.after("List_rows")),
        "Keys": A.select("@outputs('Rows_to_check')", "@item()?['Key']", A.after("Sheet_keys")),
        "New_positions": new_positions("outputs('Rows_to_check')", "body('Keys')", "body('Sheet_keys')",
                                       A.after("Keys")),
        "For_each_new_row": A.foreach("@body('New_positions')", {
            "Add_row": add_row(cfg, table, "@removeProperty(outputs('Rows_to_check')[items('For_each_new_row')],'Key')"),
        }, A.after("New_positions")),
    }, run_after=A.after("Rows_to_check"))
    actions = {
        "Settings": settings(cfg),
        **{k: dict(v, runAfter=v["runAfter"] or A.after("Settings")) for k, v in acts.items()},
        "If_alert_for_a_unit": A.cond("not(empty(outputs('Unit')))", inner, run_after=A.after("Unit")),
        "Result": A.compose({
            "unit": "@coalesce(outputs('Unit')?['sheet'],'(no unit)')",
            "added": "@length(coalesce(actions('New_positions')?['outputs']?['body'],json('[]')))",
        }, A.after("If_alert_for_a_unit")),
    }
    trigger = {"When_a_new_email_arrives": {
        "type": "OpenApiConnectionNotification",
        "inputs": {"host": {**A.OUTLOOK, "operationId": "SharedMailboxOnNewEmailV2"},
                   "parameters": {"folderId": "Inbox", "hasAttachments": False, "importance": "Any"}}}}
    return A.definition(trigger, actions)


def backlog_check(cfg):
    em = "items('For_each_email')"
    acts, inner = parse_actions(cfg, f"{em}?['body']?['content']", f"{em}?['subject']",
                                f"{em}?['from']?['emailAddress']?['address']", f"{em}?['receivedDateTime']")
    inner["Candidates_joined"] = A.compose("@union(variables('Candidates'),outputs('Rows_to_check'))",
                                           A.after("Rows_to_check"))
    inner["Set_Candidates"] = A.setvar("Candidates", "@outputs('Candidates_joined')", A.after("Candidates_joined"))
    unit = "items('For_each_unit')"
    first_uri = ("@concat(" + SETTINGS + "?['mailApiBase'],'/me/mailFolders/inbox/messages"
                 "?$select=id,subject,from,receivedDateTime,body&$orderby=receivedDateTime asc&$top=50"
                 "&$filter=receivedDateTime ge ',outputs('Window')?['from'],' and receivedDateTime lt ',"
                 "outputs('Window')?['to'])")
    actions = {
        "Settings": settings(cfg),
        # only emails older than minimumAgeMinutes: a younger one still belongs to its own intake run
        "Window": A.compose({
            "from": "@concat(addHours(utcNow(),mul(-1," + SETTINGS + "?['lookbackHours']),'s'),'Z')",
            "to": "@concat(addMinutes(utcNow(),mul(-1," + SETTINGS + "?['minimumAgeMinutes']),'s'),'Z')",
        }, A.after("Settings")),
        "Init_Uri": A.var("Uri", "string", first_uri, A.after("Window")),
        "Init_Emails": A.var("Emails", "array", [], A.after("Init_Uri")),
        "Init_Candidates": A.var("Candidates", "array", [], A.after("Init_Emails")),
        "Init_ReadError": A.var("ReadError", "string", "", A.after("Init_Candidates")),
        "Init_Added": A.var("Added", "integer", 0, A.after("Init_ReadError")),
        # the mailbox is read a page at a time, following the next link until there is none
        "Read_inbox": A.until("@or(equals(variables('Uri'),''),not(equals(variables('ReadError'),'')))", {
            "Get_page": A.op(A.OUTLOOK, "HttpRequest", {"Uri": "@variables('Uri')", "Method": "GET",
                                                         "ContentType": "application/json"}),
            # a variable cannot be set from itself, so the joined pages go through a Compose step first
            "Emails_joined": A.compose("@union(variables('Emails'),coalesce(body('Get_page')?['value'],json('[]')))",
                                       A.after("Get_page")),
            "Set_Emails": A.setvar("Emails", "@outputs('Emails_joined')", A.after("Emails_joined")),
            "Set_Uri": A.setvar("Uri", "@coalesce(body('Get_page')?['@odata.nextLink'],'')", A.after("Set_Emails")),
            "Note_read_error": A.setvar("ReadError", "The mailbox could not be read.",
                                        A.after("Get_page", status=("Failed", "TimedOut"))),
        }, A.after("Init_Added")),
        "If_not_read": A.cond("not(equals(variables('ReadError'),''))", {
            "Stop_not_read": A.terminate("Failed", "The mailbox could not be read. Nothing was added. The next run "
                                                   "reads the same hours again."),
        }, run_after=A.after("Read_inbox", status=("Succeeded", "Failed", "TimedOut"))),
        "For_each_email": A.foreach("@variables('Emails')", {
            **acts,
            "If_alert_for_a_unit": A.cond("not(empty(outputs('Unit')))", inner, run_after=A.after("Unit")),
        }, A.after("If_not_read")),
        "For_each_unit": A.foreach("@" + SETTINGS + "?['units']", {
            "Unit_candidates": A.query("@variables('Candidates')", f"@equals(item()?['Unit'],{unit}?['sheet'])"),
            "If_candidates": A.cond("greater(length(body('Unit_candidates')),0)", {
                "List_rows": list_rows(cfg, f"@{unit}?['table']"),
                "Sheet_keys": sheet_keys("body('List_rows')", A.after("List_rows")),
                "Keys": A.select("@body('Unit_candidates')", "@item()?['Key']", A.after("Sheet_keys")),
                "Missing_positions": new_positions("body('Unit_candidates')", "body('Keys')", "body('Sheet_keys')",
                                                   A.after("Keys")),
                "For_each_missing_row": A.foreach("@body('Missing_positions')", {
                    "Add_row": add_row(cfg, f"@{unit}?['table']",
                                       "@removeProperty(body('Unit_candidates')[items('For_each_missing_row')],'Key')"),
                    "Count_added": A.increment("Added", 1, A.after("Add_row")),
                }, A.after("Missing_positions")),
            }, run_after=A.after("Unit_candidates")),
        }, A.after("For_each_email")),
        "Result": A.compose({"read": "@length(variables('Emails'))", "candidates": "@length(variables('Candidates'))",
                             "added": "@variables('Added')"}, A.after("For_each_unit")),
        # the admin hears from this flow only when it had to add something
        "If_added": A.cond("greater(variables('Added'),0)", {
            **send_email("Send_summary", "@" + SETTINGS + "?['adminEmail']",
                         "@concat('Backlog check added ',string(variables('Added')),' alert row(s)')",
                         "@concat('<p>The backlog check read ',string(length(variables('Emails'))),"
                         "' email(s) and added ',string(variables('Added')),' row(s) that were missing."
                         "</p><p>Open the alert intake run history to see which run did not finish.</p>')"),
        }, run_after=A.after("Result")),
        **heartbeat("backlog-check", "if(equals(actions('If_added')?['status'],'Succeeded'),'OK','Failed')",
                    "concat('Read ',string(length(variables('Emails'))),' email(s), added ',"
                    "string(variables('Added')),' row(s)')", ["If_added"]),
        "If_failed": fail_if("If_added", ["Health_write"]),
    }
    trigger = {"Every_2_hours": {"type": "Recurrence", "recurrence": {"frequency": "Hour", "interval": 2}}}
    return A.definition(trigger, actions)


# ---- SharePoint lists, report emails and monitoring ----------------------------------------------------------------
TD = "padding:4px 8px;border-bottom:1px solid #ddd;text-align:left;vertical-align:top"
TABLE = "<table style=\"border-collapse:collapse;font-family:Segoe UI,Arial,sans-serif;font-size:13px\">"


def sp(operation, lst, run_after=None, **params):
    """One call to a list on the site in Settings."""
    return A.op(A.SHAREPOINT, operation, {"dataset": "@" + SETTINGS + "?['site']", "table": lst, **params},
                run_after=run_after)


def local_now(fmt="yyyy-MM-dd HH:mm:ss"):
    return f"convertTimeZone(utcNow(),'UTC',{SETTINGS}?['timeZone'],'{fmt}')"


def local_ago(hours, fmt="yyyy-MM-dd HH:mm:ss"):
    """The local time `hours` (an expression or a number) ago. addHours() with the 's' format, then 'Z', gives a
    time convertTimeZone() accepts."""
    return f"convertTimeZone(concat(addHours(utcNow(),mul(-1,{hours}),'s'),'Z'),'UTC',{SETTINGS}?['timeZone'],'{fmt}')"


def row_html(cells, header=False):
    tag = "th" if header else "td"
    parts = []
    for c in cells:
        parts += [X.lit(f"<{tag} style=\"{TD}\">"), c, X.lit(f"</{tag}>")]
    return "concat('<tr>'," + ",".join(parts) + ",'</tr>')"


def header_html(names):
    return "<tr>" + "".join(f"<th style=\"{TD};background:#eef1f5\">{n}</th>" for n in names) + "</tr>"


def heartbeat(key, status, details, run_after):
    """The last steps of a scheduled flow: write its row in the flow health list (one row per flow, by key). The row
    is what the health check reads. Runs whatever happened before it, so a failed run still says so."""
    any_end = {n: ["Succeeded", "Failed", "Skipped", "TimedOut"] for n in run_after}
    lst = "@" + SETTINGS + "?['healthList']"
    return {
        "Health_row": sp("GetItems", lst, any_end, **{"$filter": f"Title eq '{key}'", "$top": 1}),
        "Health_fields": A.compose({"Title": key, "LastRun": "@" + local_now(), "Status": "@" + status,
                                    "Details": "@" + X.capped(details, 255)}, A.after("Health_row")),
        "Health_write": A.cond("empty(body('Health_row')?['value'])", {
            "Health_add": sp("PostItem", lst, item="@outputs('Health_fields')"),
        }, {
            "Health_update": sp("PatchItem", lst, id="@first(body('Health_row')?['value'])?['ID']",
                                item="@outputs('Health_fields')"),
        }, run_after=A.after("Health_fields")),
    }


def fail_if(step, run_after):
    """End the run as Failed when `step` did not succeed. Without this the run would end Succeeded, because the
    health steps ran after the failure."""
    return A.cond(f"not(equals(actions('{step}')?['status'],'Succeeded'))", {
        "Stop_failed": A.terminate("Failed", f"The step '{step}' did not finish. See its error in this run."),
    }, run_after=A.after(*run_after))


def daily_report(cfg):
    """Every morning: each unit's alerts of the last 24 hours go to that unit's people in one email, and each alert
    becomes an item in the unit's answer list, where it is answered. Who gets the email is read from a list."""
    unit, it = "items('For_each_unit')", "item()"
    alert = "items('For_each_alert')"
    key = X.alert_key("trim(" + X.text(alert + "?['Event ID']") + ")", X.text(alert + "?['Rule ID']"),
                      X.text(alert + "?['Rule Name']"), X.sheet_time(alert + "?['Alert Time']"))
    link = (f"concat({SETTINGS}?['site'],'/Lists/',encodeUriComponent({unit}?['answerList']))")
    body = ("concat('<p>',string(length(body('Window_rows'))),' alert(s) for ',{u},' from ',outputs('Window')?['from'],"
            "' to ',outputs('Window')?['to'],'.</p>',{table},{head},join(body('Rows_html'),''),'</table><p><a href=\"',"
            "{link},'\">Answer each alert in the list</a></p>')").format(
        u=X.encode(unit + "?['sheet']"), table=X.lit(TABLE),
        head=X.lit(header_html(["Alert Time", "Severity", "Rule ID", "Rule Name", "Description"])), link=link)
    per_unit = {
        "List_rows": list_rows(cfg, f"@{unit}?['table']"),
        "Window_rows": A.query("@coalesce(body('List_rows')?['value'],json('[]'))",
                               "@and(greaterOrEquals(" + X.sheet_time(it + "?['Email Received']")
                               + ",outputs('Window')?['from']),less(" + X.sheet_time(it + "?['Email Received']")
                               + ",outputs('Window')?['to']))", A.after("List_rows")),
        "To": A.query("@body('Recipients')?['value']",
                      f"@and(equals(item()?['Unit'],{unit}?['sheet']),equals(item()?['Role'],'To'))",
                      A.after("Window_rows")),
        "Cc": A.query("@body('Recipients')?['value']",
                      f"@and(equals(item()?['Unit'],{unit}?['sheet']),equals(item()?['Role'],'Cc'))", A.after("To")),
        "To_addresses": A.select("@body('To')", "@item()?['Email']", A.after("Cc")),
        "Cc_addresses": A.select("@body('Cc')", "@item()?['Email']", A.after("To_addresses")),
        "If_alerts": A.cond("greater(length(body('Window_rows')),0)", {
            "On_the_list": sp("GetItems", f"@{unit}?['answerList']",
                              **{"$filter": "@concat('ReportDay eq ''',outputs('Window')?['day'],'''')", "$top": 5000}),
            "Listed_keys": A.select("@body('On_the_list')?['value']", "@item()?['AlertKey']", A.after("On_the_list")),
            "For_each_alert": A.foreach("@body('Window_rows')", {
                "Alert_key": A.compose("@" + key),
                "If_not_on_the_list": A.cond("not(contains(body('Listed_keys'),outputs('Alert_key')))", {
                    "Add_answer_item": sp("PostItem", f"@{unit}?['answerList']", item={
                        "Title": "@" + X.capped(X.text(alert + "?['Rule Name']"), 255),
                        "AlertTime": "@" + X.sheet_time(alert + "?['Alert Time']"),
                        "Severity": "@" + X.text(alert + "?['Severity']"),
                        "RuleID": "@" + X.text(alert + "?['Rule ID']"),
                        "Description": "@" + X.text(alert + "?['Description']"),
                        "EventID": "@" + X.text(alert + "?['Event ID']"),
                        "AlertKey": "@outputs('Alert_key')", "ReportDay": "@outputs('Window')?['day']",
                        "Answer": "", "AnsweredBy": ""}),
                    "Count_item": A.increment("Items", 1, A.after("Add_answer_item")),
                }, run_after=A.after("Alert_key")),
            }, A.after("Listed_keys")),
            "Rows_html": A.select("@body('Window_rows')", "@" + row_html([
                X.encode(X.sheet_time(it + "?['Alert Time']")), X.encode(it + "?['Severity']"),
                X.encode(it + "?['Rule ID']"), X.encode(it + "?['Rule Name']"), X.encode(it + "?['Description']")]),
                A.after("For_each_alert")),
            "If_someone_to_send_to": A.cond("greater(length(body('To_addresses')),0)", {
                "Send_report": A.op(A.OUTLOOK, "SendEmailV2", {
                    "emailMessage/To": "@join(body('To_addresses'),';')",
                    "emailMessage/Cc": "@join(body('Cc_addresses'),';')",
                    "emailMessage/Subject": f"@concat('Daily alert report | ',{unit}?['sheet'],' | ',"
                                            "string(length(body('Window_rows'))),' alert(s) | ',outputs('Window')?['day'])",
                    "emailMessage/Body": "@" + body, "emailMessage/Importance": "Normal"}),
                "Count_email": A.increment("Emails", 1, A.after("Send_report")),
            }, {
                "Note_no_recipients": A.append("Problems", f"@concat('No recipients for ',{unit}?['sheet'])"),
            }, run_after=A.after("Rows_html")),
        }, run_after=A.after("Cc_addresses")),
    }
    status = "if(equals(actions('For_each_unit')?['status'],'Succeeded'),if(empty(variables('Problems')),'OK','Problem'),'Failed')"
    details = ("concat('Report of ',outputs('Window')?['day'],': sent ',string(variables('Emails')),' email(s), added ',"
               "string(variables('Items')),' answer item(s)',if(empty(variables('Problems')),'',concat('. ',"
               "join(variables('Problems'),'. '))))")
    actions = {
        "Settings": settings(cfg),
        "Window": A.compose({"from": "@" + local_ago(24), "to": "@" + local_now(), "day": "@" + local_now("yyyy-MM-dd")},
                            A.after("Settings")),
        "Init_Emails": A.var("Emails", "integer", 0, A.after("Window")),
        "Init_Items": A.var("Items", "integer", 0, A.after("Init_Emails")),
        "Init_Problems": A.var("Problems", "array", [], A.after("Init_Items")),
        "Recipients": sp("GetItems", "@" + SETTINGS + "?['recipientsList']", A.after("Init_Problems"), **{"$top": 5000}),
        "For_each_unit": A.foreach("@" + SETTINGS + "?['units']", per_unit, A.after("Recipients")),
        **heartbeat("daily-report", status, details, ["For_each_unit"]),
        "Result": A.compose({"emails": "@variables('Emails')", "items": "@variables('Items')",
                             "problems": "@variables('Problems')"}, A.after("Health_write")),
        "If_failed": fail_if("For_each_unit", ["Result"]),
    }
    trigger = {"Every_morning": {"type": "Recurrence", "recurrence": {
        "frequency": "Day", "interval": 1, "schedule": {"hours": ["7"], "minutes": [5]}, "timeZone": cfg["timeZone"]}}}
    return A.definition(trigger, actions)


def answers_summary(cfg):
    """Every morning: how many alerts of the last 7 days each unit has answered, in one email to the team that owns
    the alerts. An open item's oldest day shows where a unit has fallen behind."""
    unit = "items('For_each_unit')"
    line = {"unit": f"@{unit}?['sheet']", "total": "@length(body('Items')?['value'])",
            "answered": "@length(body('Answered'))", "open": "@length(body('Open'))",
            "oldest": "@if(empty(body('Open_days')),'',first(sort(body('Open_days'))))"}
    it = "item()"
    body = ("concat('<p>Answers for the alerts reported since ',outputs('Since'),'.</p>',{table},{head},"
            "join(body('Rows_html'),''),'</table>')").format(
        table=X.lit(TABLE), head=X.lit(header_html(["Unit", "Alerts", "Answered", "Open", "Oldest open report"])))
    status = "if(equals(actions('For_each_unit')?['status'],'Succeeded'),'OK','Failed')"
    details = ("concat(string(variables('Answered')),' of ',string(variables('Total')),' answered since ',"
               "outputs('Since'))")
    actions = {
        "Settings": settings(cfg),
        "Since": A.compose("@" + local_ago(168, "yyyy-MM-dd"), A.after("Settings")),
        "Init_Lines": A.var("Lines", "array", [], A.after("Since")),
        "Init_Total": A.var("Total", "integer", 0, A.after("Init_Lines")),
        "Init_Answered": A.var("Answered", "integer", 0, A.after("Init_Total")),
        "For_each_unit": A.foreach("@" + SETTINGS + "?['units']", {
            "Items": sp("GetItems", f"@{unit}?['answerList']",
                        **{"$filter": "@concat('ReportDay ge ''',outputs('Since'),'''')", "$top": 5000}),
            "Answered": A.query("@body('Items')?['value']", "@not(empty(item()?['Answer']))", A.after("Items")),
            "Open": A.query("@body('Items')?['value']", "@empty(item()?['Answer'])", A.after("Answered")),
            "Open_days": A.select("@body('Open')", "@item()?['ReportDay']", A.after("Open")),
            "Add_line": A.append("Lines", line, A.after("Open_days")),
            "Count_total": A.increment("Total", "@length(body('Items')?['value'])", A.after("Add_line")),
            "Count_answered": A.increment("Answered", "@length(body('Answered'))", A.after("Count_total")),
        }, A.after("Init_Answered")),
        "Rows_html": A.select("@variables('Lines')", "@" + row_html([
            X.encode(it + "?['unit']"), f"string({it}?['total'])", f"string({it}?['answered'])",
            f"string({it}?['open'])", X.encode(it + "?['oldest']")]), A.after("For_each_unit")),
        "Send_summary": A.op(A.OUTLOOK, "SendEmailV2", {
            "emailMessage/To": "@" + SETTINGS + "?['reportTo']",
            "emailMessage/Subject": "@concat('Alert answers | ',string(variables('Answered')),' of ',"
                                    "string(variables('Total')),' answered | '," + local_now("yyyy-MM-dd") + ")",
            "emailMessage/Body": "@" + body, "emailMessage/Importance": "Normal"}, A.after("Rows_html")),
        **heartbeat("answers-summary", status, details, ["Send_summary"]),
        "Result": A.compose({"total": "@variables('Total')", "answered": "@variables('Answered')",
                             "lines": "@variables('Lines')"}, A.after("Health_write")),
        "If_failed": fail_if("Send_summary", ["Result"]),
    }
    trigger = {"Every_morning": {"type": "Recurrence", "recurrence": {
        "frequency": "Day", "interval": 1, "schedule": {"hours": ["7"], "minutes": [20]}, "timeZone": cfg["timeZone"]}}}
    return A.definition(trigger, actions)


def health_check(cfg):
    """Every morning: one email that says whether each scheduled flow ran when it should and how it ended. A flow
    that stopped running writes no row, so it shows as LATE or NOT RUN here instead of going unnoticed."""
    want, it = "items('For_each_expected_flow')", "item()"
    row = "first(body('Row'))"
    last_run = X.text(row + "?['LastRun']")
    check = {
        "name": f"@{want}?['name']",
        "status": f"@if(empty(body('Row')),'NOT RUN',if(less({last_run},outputs('Cutoff')),"
                  f"'LATE',if(equals({row}?['Status'],'OK'),'OK','PROBLEM')))",
        "lastRun": "@" + last_run,
        "details": "@" + X.text(row + "?['Details']"),
    }
    n = "length(body('Problems'))"
    body = ("concat('<p>',if(equals({n},0),'Every scheduled flow ran on time and ended OK.',concat(string({n}),"
            "' flow(s) need a look.')),'</p>',{table},{head},join(body('Rows_html'),''),'</table>')").format(
        n=n, table=X.lit(TABLE), head=X.lit(header_html(["Flow", "Status", "Last run", "Details"])))
    actions = {
        "Settings": settings(cfg),
        "Health": sp("GetItems", "@" + SETTINGS + "?['healthList']", A.after("Settings"), **{"$top": 500}),
        "Init_Checks": A.var("Checks", "array", [], A.after("Health")),
        "For_each_expected_flow": A.foreach("@" + SETTINGS + "?['monitoring']", {
            "Row": A.query("@body('Health')?['value']", f"@equals(item()?['Title'],{want}?['key'])"),
            "Cutoff": A.compose("@" + local_ago(f"{want}?['maxAgeHours']"), A.after("Row")),
            "Add_check": A.append("Checks", check, A.after("Cutoff")),
        }, A.after("Init_Checks")),
        "Problems": A.query("@variables('Checks')", "@not(equals(item()?['status'],'OK'))",
                            A.after("For_each_expected_flow")),
        "Rows_html": A.select("@variables('Checks')", "@" + row_html([
            X.encode(it + "?['name']"), X.encode(it + "?['status']"), X.encode(it + "?['lastRun']"),
            X.encode(it + "?['details']")]), A.after("Problems")),
        **send_email("Send_health", "@" + SETTINGS + "?['adminEmail']",
                     f"@if(equals({n},0),'Flow health | all OK',concat('Flow health | ',string({n}),' problem(s)'))",
                     "@" + body, f"@if(equals({n},0),'Normal','High')", A.after("Rows_html")),
        "Result": A.compose({"checks": "@variables('Checks')", "problems": f"@{n}"}, A.after("Send_health")),
    }
    trigger = {"Every_morning": {"type": "Recurrence", "recurrence": {
        "frequency": "Day", "interval": 1, "schedule": {"hours": ["7"], "minutes": [30]}, "timeZone": cfg["timeZone"]}}}
    return A.definition(trigger, actions)


def send_email(name, to, subject, body, importance="Normal", run_after=None):
    """Send an email, and when the mail connector cannot send it, post the same message to a Teams channel. A problem
    alert that travels only by email is lost in exactly the outage it should report."""
    teams = SETTINGS + "?['teams']"
    return {
        name: A.op(A.OUTLOOK, "SendEmailV2", {
            "emailMessage/To": to, "emailMessage/Subject": subject, "emailMessage/Body": body,
            "emailMessage/Importance": importance}, run_after),
        name + "_to_Teams": A.op(A.TEAMS, "PostMessageToConversation", {
            "poster": "Flow bot", "location": "Channel",
            "body/recipient/groupId": f"@{teams}?['groupId']", "body/recipient/channelId": f"@{teams}?['channelId']",
            "body/messageBody": f"@concat('<p><b>',{X.encode(subject[1:])},'</b></p><p>The email could not be sent, so "
                                f"this is posted here instead.</p>',{body[1:]})"},
            A.after(name, status=("Failed", "TimedOut"))),
    }


def integrity_audit(cfg):
    """Every morning before the reports: read every table and every answer list and count what should never be
    there. An email goes out only when something is found."""
    unit, it = "items('For_each_unit')", "item()"
    row_key = X.alert_key("trim(" + X.text(it + "?['Event ID']") + ")", X.text(it + "?['Rule ID']"),
                          X.text(it + "?['Rule Name']"), X.sheet_time(it + "?['Alert Time']"))
    parse_check = "startsWith(" + X.text(it + "?['Description']") + ",'[PARSE CHECK')"

    def repeats(keys, run_after=None):
        """Positions whose key was already seen earlier in the list. Only run when the list is not empty."""
        return A.query(f"@range(0,length({keys}))", f"@contains(take({keys},item()),{keys}[item()])", run_after)

    def found(step):
        return f"length(coalesce(actions('{step}')?['outputs']?['body'],json('[]')))"

    line = {"unit": f"@{unit}?['sheet']", "rows": "@length(body('Rows'))", "items": "@length(body('Items')?['value'])",
            "duplicateRows": "@" + found("Repeated_rows"), "parseCheck": "@length(body('Parse_check_rows'))",
            "noRule": "@length(body('Rows_without_a_rule'))", "badTime": "@length(body('Rows_with_a_bad_time'))",
            "duplicateItems": "@" + found("Repeated_items")}
    issues = (f"add(add(add({found('Repeated_rows')},length(body('Parse_check_rows'))),"
              f"add(length(body('Rows_without_a_rule')),length(body('Rows_with_a_bad_time')))),{found('Repeated_items')})")
    names = ["Unit", "Table rows", "Duplicate rows", "PARSE CHECK", "No rule", "Bad time", "List items",
             "Duplicate items"]
    cells = [X.encode(it + "?['unit']")] + [f"string({it}?['{k}'])" for k in (
        "rows", "duplicateRows", "parseCheck", "noRule", "badTime", "items", "duplicateItems")]
    body = ("concat('<p>',string(variables('Issues')),' issue(s) in the alert tables and answer lists.</p>',{table},"
            "{head},join(body('Rows_html'),''),'</table><p>A duplicate is two rows with the same alert key. A PARSE "
            "CHECK row is an email nobody could read by rule. Open the table or list, find the rows, and fix or "
            "delete them by hand.</p>')").format(table=X.lit(TABLE), head=X.lit(header_html(names)))
    actions = {
        "Settings": settings(cfg),
        "Init_Lines": A.var("Lines", "array", [], A.after("Settings")),
        "Init_Issues": A.var("Issues", "integer", 0, A.after("Init_Lines")),
        "For_each_unit": A.foreach("@" + SETTINGS + "?['units']", {
            "List_rows": list_rows(cfg, f"@{unit}?['table']"),
            "Rows": A.query("@coalesce(body('List_rows')?['value'],json('[]'))",
                            "@not(empty(" + X.text(it + "?['Email Received']") + "))", A.after("List_rows")),
            "Row_keys": A.select("@body('Rows')", "@" + row_key, A.after("Rows")),
            "If_rows": A.cond("greater(length(body('Rows')),0)", {
                "Repeated_rows": repeats("body('Row_keys')"),
            }, run_after=A.after("Row_keys")),
            "Parse_check_rows": A.query("@body('Rows')", "@" + parse_check, A.after("If_rows")),
            "Rows_without_a_rule": A.query("@body('Rows')", "@and(empty(" + X.text(it + "?['Rule ID']") + "),not("
                                           + parse_check + "))", A.after("Parse_check_rows")),
            "Rows_with_a_bad_time": A.query("@body('Rows')", "@not(equals(length(" + X.alert_time(
                X.sheet_time(it + "?['Alert Time']"), "''") + "),19))", A.after("Rows_without_a_rule")),
            "Items": sp("GetItems", f"@{unit}?['answerList']", A.after("Rows_with_a_bad_time"), **{"$top": 5000}),
            "Item_keys": A.select("@body('Items')?['value']", "@" + X.text(it + "?['AlertKey']"), A.after("Items")),
            "If_items": A.cond("greater(length(body('Item_keys')),0)", {
                "Repeated_items": repeats("body('Item_keys')"),
            }, run_after=A.after("Item_keys")),
            "Add_line": A.append("Lines", line, A.after("If_items")),
            "Count_issues": A.increment("Issues", "@" + issues, A.after("Add_line")),
        }, A.after("Init_Issues")),
        "Rows_html": A.select("@variables('Lines')", "@" + row_html(cells), A.after("For_each_unit")),
        "If_issues": A.cond("greater(variables('Issues'),0)", send_email(
            "Send_audit", "@" + SETTINGS + "?['adminEmail']",
            "@concat('Integrity audit | ',string(variables('Issues')),' issue(s)')", "@" + body, "High"),
            run_after=A.after("Rows_html")),
        **heartbeat("integrity-audit",
                    "if(equals(actions('For_each_unit')?['status'],'Succeeded'),if(equals(variables('Issues'),0),'OK',"
                    "'Problem'),'Failed')",
                    "concat('Audited ',string(length(variables('Lines'))),' table(s) and list(s): ',"
                    "string(variables('Issues')),' issue(s)')", ["If_issues"]),
        "Result": A.compose({"issues": "@variables('Issues')", "lines": "@variables('Lines')"}, A.after("Health_write")),
        "If_failed": fail_if("For_each_unit", ["Result"]),
    }
    trigger = {"Every_morning": {"type": "Recurrence", "recurrence": {
        "frequency": "Day", "interval": 1, "schedule": {"hours": ["5"], "minutes": [40]}, "timeZone": cfg["timeZone"]}}}
    return A.definition(trigger, actions)


def weekly_report(cfg):
    """Every Sunday evening: the week's alerts counted by rule, with how they were answered. Each unit gets its own
    rules. The team that owns the alerts gets every unit's, to see which rules are mostly false positives and need
    tuning."""
    unit, it, rule = "items('For_each_unit')", "item()", "items('For_each_rule')"
    line = {"unit": f"@{unit}?['sheet']", "ruleId": f"@{rule}",
            "rule": "@" + X.text("first(body('Rule_items'))?['Title']"), "alerts": "@length(body('Rule_items'))",
            "truePositive": "@length(body('True_positive'))", "falsePositive": "@length(body('False_positive'))",
            "expected": "@length(body('Expected'))", "open": "@length(body('Not_answered'))"}

    def by_answer(answer, run_after):
        return A.query("@body('Rule_items')", f"@equals(item()?['Answer'],'{answer}')", A.after(run_after))

    def cells(with_unit):
        c = [X.encode(it + "?['unit']")] if with_unit else []
        return c + [X.encode(it + "?['ruleId']"), X.encode(it + "?['rule']")] + [
            f"string({it}?['{k}'])" for k in ("alerts", "truePositive", "falsePositive", "expected", "open")]

    names = ["Rule ID", "Rule", "Alerts", "True positive", "False positive", "Expected activity", "Not answered"]

    def body(intro, rows, with_unit):
        return ("concat('<p>',{intro},'</p>',{table},{head},join(body('{rows}'),''),'</table>')").format(
            intro=intro, table=X.lit(TABLE), head=X.lit(header_html((["Unit"] if with_unit else []) + names)), rows=rows)

    week = "concat(outputs('Week')?['from'],' to ',outputs('Week')?['to'])"
    per_unit = {
        "Reset_lines": A.setvar("Lines", "@json('[]')"),
        "Items": sp("GetItems", f"@{unit}?['answerList']", A.after("Reset_lines"),
                    **{"$filter": "@concat('ReportDay ge ''',outputs('Week')?['from'],'''')", "$top": 5000}),
        "Count_alerts": A.increment("Total", "@length(body('Items')?['value'])", A.after("Items")),
        "Rule_ids": A.select("@body('Items')?['value']", "@item()?['RuleID']", A.after("Count_alerts")),
        # union() of a list with itself leaves each value once
        "For_each_rule": A.foreach("@union(body('Rule_ids'),body('Rule_ids'))", {
            "Rule_items": A.query("@body('Items')?['value']", f"@equals(item()?['RuleID'],{rule})"),
            "True_positive": by_answer("True positive", "Rule_items"),
            "False_positive": by_answer("False positive", "True_positive"),
            "Expected": by_answer("Expected activity", "False_positive"),
            "Not_answered": A.query("@body('Rule_items')", "@empty(item()?['Answer'])", A.after("Expected")),
            "Add_line": A.append("Lines", line, A.after("Not_answered")),
            "Add_to_all": A.append("AllLines", line, A.after("Add_line")),
        }, A.after("Rule_ids")),
        "To": A.query("@body('Recipients')?['value']",
                      f"@and(equals(item()?['Unit'],{unit}?['sheet']),equals(item()?['Role'],'To'))",
                      A.after("For_each_rule")),
        "To_addresses": A.select("@body('To')", "@item()?['Email']", A.after("To")),
        "If_alerts": A.cond("greater(length(variables('Lines')),0)", {
            "Rows_html": A.select("@reverse(sort(variables('Lines'),'alerts'))", "@" + row_html(cells(False))),
            "If_someone_to_send_to": A.cond("greater(length(body('To_addresses')),0)", {
                "Send_unit_report": A.op(A.OUTLOOK, "SendEmailV2", {
                    "emailMessage/To": "@join(body('To_addresses'),';')",
                    "emailMessage/Subject": f"@concat('Weekly alert report | ',{unit}?['sheet'],' | ',"
                                            "string(length(body('Items')?['value'])),' alert(s) | week to ',"
                                            "outputs('Week')?['to'])",
                    "emailMessage/Body": "@" + body("concat('Alerts for '," + X.encode(unit + "?['sheet']") + ","
                                                    f"' by rule, ',{week},'.')", "Rows_html", False),
                    "emailMessage/Importance": "Normal"}),
                "Count_email": A.increment("Emails", 1, A.after("Send_unit_report")),
            }, {
                "Note_no_recipients": A.append("Problems", f"@concat('No recipients for ',{unit}?['sheet'])"),
            }, run_after=A.after("Rows_html")),
        }, run_after=A.after("To_addresses")),
    }
    status = "if(equals(actions('Send_full_report')?['status'],'Succeeded'),if(empty(variables('Problems')),'OK','Problem'),'Failed')"
    details = ("concat('Week to ',outputs('Week')?['to'],': ',string(variables('Total')),' alert(s), ',"
               "string(add(variables('Emails'),1)),' email(s)',if(empty(variables('Problems')),'',concat('. ',"
               "join(variables('Problems'),'. '))))")
    actions = {
        "Settings": settings(cfg),
        "Week": A.compose({"from": "@" + local_ago(168, "yyyy-MM-dd"), "to": "@" + local_now("yyyy-MM-dd")},
                          A.after("Settings")),
        "Init_Lines": A.var("Lines", "array", [], A.after("Week")),
        "Init_AllLines": A.var("AllLines", "array", [], A.after("Init_Lines")),
        "Init_Total": A.var("Total", "integer", 0, A.after("Init_AllLines")),
        "Init_Emails": A.var("Emails", "integer", 0, A.after("Init_Total")),
        "Init_Problems": A.var("Problems", "array", [], A.after("Init_Emails")),
        "Recipients": sp("GetItems", "@" + SETTINGS + "?['recipientsList']", A.after("Init_Problems"), **{"$top": 5000}),
        "For_each_unit": A.foreach("@" + SETTINGS + "?['units']", per_unit, A.after("Recipients")),
        "All_rows_html": A.select("@reverse(sort(variables('AllLines'),'alerts'))", "@" + row_html(cells(True)),
                                  A.after("For_each_unit")),
        "Send_full_report": A.op(A.OUTLOOK, "SendEmailV2", {
            "emailMessage/To": "@" + SETTINGS + "?['reportTo']",
            "emailMessage/Subject": "@concat('Weekly alert report | all units | ',string(variables('Total')),"
                                    "' alert(s) | week to ',outputs('Week')?['to'])",
            "emailMessage/Body": "@" + body(f"concat('Every unit by rule, ',{week},'. A rule that is mostly false "
                                            "positive or expected activity is a candidate for tuning.')",
                                            "All_rows_html", True),
            "emailMessage/Importance": "Normal"}, A.after("All_rows_html")),
        **heartbeat("weekly-report", status, details, ["Send_full_report"]),
        "Result": A.compose({"alerts": "@variables('Total')", "unitEmails": "@variables('Emails')",
                             "lines": "@reverse(sort(variables('AllLines'),'alerts'))",
                             "problems": "@variables('Problems')"}, A.after("Health_write")),
        "If_failed": fail_if("Send_full_report", ["Result"]),
    }
    trigger = {"Every_Sunday_evening": {"type": "Recurrence", "recurrence": {
        "frequency": "Week", "interval": 1, "schedule": {"weekDays": ["Sunday"], "hours": ["20"], "minutes": [0]},
        "timeZone": cfg["timeZone"]}}}
    return A.definition(trigger, actions)


def shift_email(cfg):
    """At 15:00 and 23:00: every alert new since the last shift email, from every unit, to the team on shift. It is
    sent even when there is nothing new, so an email that does not come is itself a sign that something is wrong."""
    unit, it = "items('For_each_unit')", "item()"
    # the 15:00 email looks back to 23:00 (16 hours), the 23:00 email to 15:00 (8 hours)
    hours = "if(less(int(" + local_now("HH") + "),19),16,8)"
    n = "length(variables('Rows'))"
    body = ("concat('<p>',if(equals({n},0),'No new alerts',concat(string({n}),' new alert(s)')),' from ',"
            "outputs('Window')?['from'],' to ',outputs('Window')?['to'],'.</p>',if(equals({n},0),'',concat({table},"
            "{head},join(body('Rows_html'),''),'</table>')))").format(
        n=n, table=X.lit(TABLE),
        head=X.lit(header_html(["Unit", "Alert Time", "Severity", "Rule ID", "Rule Name", "Description"])))
    actions = {
        "Settings": settings(cfg),
        "Window": A.compose({"from": "@" + local_ago(hours), "to": "@" + local_now()}, A.after("Settings")),
        "Init_Rows": A.var("Rows", "array", [], A.after("Window")),
        "For_each_unit": A.foreach("@" + SETTINGS + "?['units']", {
            "List_rows": list_rows(cfg, f"@{unit}?['table']"),
            "New_rows": A.query("@coalesce(body('List_rows')?['value'],json('[]'))",
                                "@and(greaterOrEquals(" + X.sheet_time(it + "?['Email Received']")
                                + ",outputs('Window')?['from']),less(" + X.sheet_time(it + "?['Email Received']")
                                + ",outputs('Window')?['to']))", A.after("List_rows")),
            "Unit_rows": A.select("@body('New_rows')", {
                "time": "@" + X.sheet_time(it + "?['Alert Time']"), "unit": f"@{unit}?['sheet']",
                "severity": "@" + X.text(it + "?['Severity']"), "ruleId": "@" + X.text(it + "?['Rule ID']"),
                "rule": "@" + X.text(it + "?['Rule Name']"), "description": "@" + X.text(it + "?['Description']"),
                "eventId": "@" + X.text(it + "?['Event ID']")}, A.after("New_rows")),
            "Rows_joined": A.compose("@union(variables('Rows'),body('Unit_rows'))", A.after("Unit_rows")),
            "Set_Rows": A.setvar("Rows", "@outputs('Rows_joined')", A.after("Rows_joined")),
        }, A.after("Init_Rows")),
        "Rows_html": A.select("@sort(variables('Rows'),'time')", "@" + row_html([
            X.encode(it + "?['unit']"), X.encode(it + "?['time']"), X.encode(it + "?['severity']"),
            X.encode(it + "?['ruleId']"), X.encode(it + "?['rule']"), X.encode(it + "?['description']")]),
            A.after("For_each_unit")),
        "Send_shift_email": A.op(A.OUTLOOK, "SendEmailV2", {
            "emailMessage/To": "@" + SETTINGS + "?['shiftTo']",
            "emailMessage/Subject": f"@concat('Shift alert email | ',string({n}),' new alert(s) | ',"
                                    + local_now("yyyy-MM-dd HH:mm") + ")",
            "emailMessage/Body": "@" + body,
            "emailMessage/Importance": f"@if(equals({n},0),'Normal','High')"}, A.after("Rows_html")),
        **heartbeat("shift-email", "if(equals(actions('Send_shift_email')?['status'],'Succeeded'),'OK','Failed')",
                    f"concat(string({n}),' new alert(s) since ',outputs('Window')?['from'])", ["Send_shift_email"]),
        "Result": A.compose({"alerts": f"@{n}", "from": "@outputs('Window')?['from']"}, A.after("Health_write")),
        "If_failed": fail_if("Send_shift_email", ["Result"]),
    }
    trigger = {"At_15_and_23": {"type": "Recurrence", "recurrence": {
        "frequency": "Day", "interval": 1, "schedule": {"hours": ["15", "23"], "minutes": [0]},
        "timeZone": cfg["timeZone"]}}}
    return A.definition(trigger, actions)


FLOWS = {"alert_intake": alert_intake, "backlog_check": backlog_check, "daily_report": daily_report,
         "answers_summary": answers_summary, "weekly_report": weekly_report, "shift_email": shift_email,
         "integrity_audit": integrity_audit, "health_check": health_check}


def build(cfg):
    return {name: fn(cfg) for name, fn in FLOWS.items()}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cfg = load_config(argv[0] if argv else HERE / "sample_data" / "config.sample.json")
    BUILD.mkdir(exist_ok=True)
    for name, d in build(cfg).items():
        (BUILD / f"{name}.json").write_text(json.dumps(d, indent=1), encoding="utf-8", newline="\n")
        print(f"built build/{name}.json")


if __name__ == "__main__":
    main()
