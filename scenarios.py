"""The scenarios the flows are checked against. Each one runs a built definition in the offline engine with made-up
emails and compares what happened with what should happen.

    python scenarios.py        prints every check; exit 0 = all passed
"""
import copy
import json
import sys
from pathlib import Path

import build_flows
from flowkit import expressions as X
from flowkit.engine import FakeMailbox, FakeSharePoint, FakeWorkbook, run_flow
from sample_data import emails as E

HERE = Path(__file__).resolve().parent
CONFIG = build_flows.load_config(HERE / "sample_data" / "config.sample.json")
TABLES = [u["table"] for u in CONFIG["units"]]
NORTH, EAST, HARBOR = TABLES


def flows(**changes):
    return build_flows.build({**copy.deepcopy(CONFIG), **changes})


def workbook(**kw):
    return FakeWorkbook(TABLES, **kw)


RECIPIENTS = [   # who gets each unit's report; Harbor Depot has nobody yet
    {"Unit": "North Plant", "Role": "To", "Email": "north.lead@example.org"},
    {"Unit": "North Plant", "Role": "To", "Email": "north.shift@example.org"},
    {"Unit": "North Plant", "Role": "Cc", "Email": "soc.team@example.org"},
    {"Unit": "East Works", "Role": "To", "Email": "east.lead@example.org"},
]


def site(recipients=RECIPIENTS):
    """The made-up site: the recipients list, the flow health list and one answer list per unit."""
    sp = FakeSharePoint([CONFIG["recipientsList"], CONFIG["healthList"]] + [u["answerList"] for u in CONFIG["units"]])
    sp.seed(CONFIG["recipientsList"], recipients)
    return sp


def answer_list(sp, unit):
    return sp.lists[next(u["answerList"] for u in CONFIG["units"] if u["sheet"] == unit)]


def health(sp):
    return {r["Title"]: r for r in sp.lists[CONFIG["healthList"]]}


class Scenario:
    def __init__(self, name, what):
        self.name, self.what, self.checks = name, what, []

    def check(self, label, got, want):
        self.checks.append({"label": label, "got": got, "want": want, "ok": got == want})

    @property
    def passed(self):
        return all(c["ok"] for c in self.checks)


def one_email():
    s = Scenario("One email, three lines", "Two of the three lines are High or Critical. Each gets one row.")
    wb, d = workbook(), flows()["alert_intake"]
    t = E.trigger(1, "2026-03-02T09:16:00Z", "North Plant", [
        E.line("Mon Mar 02 09:14:07 2026", "logon", "high", "EV-0001"),
        E.line("Mon Mar 02 09:14:30 2026", "scan", "medium", "EV-0002"),
        E.line("Mon Mar  2 09:15:01 2026", "device", "CRITICAL", "EV-0003")])
    r = run_flow(d, wb, trigger=t)
    s.check("run status", r["status"], "Succeeded")
    s.check("rows added", r["result"], {"unit": "North Plant", "added": 2})
    rows = wb.tables[NORTH]
    s.check("row columns", list(rows[0]) if rows else None, X.COLUMNS)
    s.check("first row", rows[0] if rows else None, {
        "Email Received": "2026-03-02 09:16:00", "Alert Time": "2026-03-02 09:14:07", "Severity": "High",
        "Rule ID": "DEMO-0101", "Rule Name": "Sample rule: repeated failed sign-ins",
        "Description": "12 failed sign-ins for user 'op.rivera' on hmi-07.example.net from 192.0.2.44",
        "Unit": "North Plant", "Sender": E.SENDER, "Email Subject": E.SUBJECT, "Event ID": "EV-0001"})
    s.check("a one-digit day is read", rows[1]["Alert Time"] if len(rows) > 1 else None, "2026-03-02 09:15:01")
    s.check("an encoded & is decoded", "CTRL-B & was" in (rows[1]["Description"] if len(rows) > 1 else ""), True)
    s.check("other tables untouched", [len(wb.tables[EAST]), len(wb.tables[HARBOR])], [0, 0])
    # the same email once more: its alerts are already there
    r2 = run_flow(d, wb, trigger=t)
    s.check("same email again: rows added", r2["result"]["added"], 0)
    s.check("same email again: rows on the sheet", len(wb.tables[NORTH]), 2)
    return s


def other_layout():
    s = Scenario("Columns in another order", "The table has extra columns and a different order. Columns are found "
                 "by their header, not their position.")
    wb, d = workbook(), flows()["alert_intake"]
    header = ("severity", "host", "event_id", "rule_name", "alert_time", "count", "details")
    rule, desc = E.RULES["remote"]
    t = E.trigger(2, "2026-03-02T02:14:00Z", "East Works",
                  [("high", "eng-ws-03.example.net", "EV-0010", rule, "2026-03-02 02:10:44", "1", desc)], header=header)
    r = run_flow(d, wb, trigger=t)
    row = (wb.tables[EAST] or [{}])[0]
    s.check("rows added", r["result"], {"unit": "East Works", "added": 1})
    s.check("alert time kept", row.get("Alert Time"), "2026-03-02 02:10:44")
    s.check("rule split", [row.get("Rule ID"), row.get("Rule Name")],
            ["DEMO-0310", "Sample rule: remote session outside working hours"])
    s.check("description", row.get("Description"), desc)
    s.check("event id", row.get("Event ID"), "EV-0010")
    return s


def repeats():
    s = Scenario("The same alert twice", "One event listed twice in an email, and an alert with no event id sent in "
                 "two emails. Each is written once.")
    wb, d = workbook(), flows()["alert_intake"]
    twice = [E.line("Mon Mar 02 07:12:33 2026", "remote", "high", "EV-0020")] * 2
    r = run_flow(d, wb, trigger=E.trigger(3, "2026-03-02T07:15:00Z", "Harbor Depot", twice))
    s.check("one event listed twice: rows added", r["result"]["added"], 1)
    no_id = [E.line("Mon Mar 02 07:38:51 2026", "config", "critical")]
    run_flow(d, wb, trigger=E.trigger(4, "2026-03-02T07:40:00Z", "Harbor Depot", no_id))
    r = run_flow(d, wb, trigger=E.trigger(5, "2026-03-02T07:55:00Z", "Harbor Depot", no_id))
    s.check("no event id, second email: rows added", r["result"]["added"], 0)
    later = [E.line("Mon Mar 02 07:38:52 2026", "config", "critical")]
    r = run_flow(d, wb, trigger=E.trigger(6, "2026-03-02T07:56:00Z", "Harbor Depot", later))
    s.check("same rule one second later is another alert", r["result"]["added"], 1)
    s.check("rows on the sheet", len(wb.tables[HARBOR]), 3)
    return s


def not_for_a_unit():
    s = Scenario("Email for no unit", "An email that names no unit is left alone, and the workbook is not opened.")
    wb, d = workbook(), flows()["alert_intake"]
    r = run_flow(d, wb, trigger=E.trigger(7, "2026-03-02T08:05:00Z", "Staff newsletter", []))
    s.check("run status", r["status"], "Succeeded")
    s.check("result", r["result"], {"unit": "(no unit)", "added": 0})
    s.check("workbook reads", wb.lists, 0)
    return s


def low_only():
    s = Scenario("Only Low and Medium lines", "Nothing is written, and it is not treated as a reading problem.")
    wb, d = workbook(), flows()["alert_intake"]
    r = run_flow(d, wb, trigger=E.trigger(8, "2026-03-02T08:10:00Z", "North Plant", [
        E.line("Mon Mar 02 08:08:00 2026", "scan", "low"), E.line("Mon Mar 02 08:09:00 2026", "scan", "Medium")]))
    s.check("run status", r["status"], "Succeeded")
    s.check("rows on the sheet", wb.tables[NORTH], [])
    return s


def unreadable():
    s = Scenario("An email that cannot be read", "An alert email with no table header is not dropped. It gets one "
                 "row that tells a person to open the email.")
    wb, d = workbook(), flows()["alert_intake"]
    t = E.trigger(9, "2026-03-02T09:01:30Z", "Harbor Depot", [("a", "b", "c", "d", "e")], with_header=False)
    r = run_flow(d, wb, trigger=t)
    row = (wb.tables[HARBOR] or [{}])[0]
    s.check("rows added", r["result"]["added"], 1)
    s.check("description", row.get("Description"), X.PARSE_CHECK)
    s.check("alert time is the email's", row.get("Alert Time"), "2026-03-02 09:01:30")
    r = run_flow(d, wb, trigger=t)
    s.check("same email again: rows added", r["result"]["added"], 0)
    return s


def local_time():
    s = Scenario("Local time", "Email Received is written in the configured time zone, with daylight saving.")
    d = flows(timeZone="Mountain Standard Time")["alert_intake"]
    for received, want in (("2026-01-15T18:30:00Z", "2026-01-15 11:30:00"), ("2026-07-15T18:30:00Z", "2026-07-15 12:30:00")):
        wb = workbook()
        run_flow(d, wb, trigger=E.trigger(10, received, "North Plant", [E.line("no time here", "logon", "high", "EV-0030")]))
        row = (wb.tables[NORTH] or [{}])[0]
        s.check(f"received {received}", row.get("Email Received"), want)
        s.check(f"a time that cannot be read falls back to it ({received[:10]})", row.get("Alert Time"), want)
    return s


def busy_workbook():
    s = Scenario("Workbook busy, then the backlog check", "The intake run fails when the workbook refuses the row. "
                 "The next backlog check adds it and tells the admin. The one after adds nothing.")
    built = flows()
    wb = workbook(fail_adds=1)
    t = E.trigger(11, "2026-03-02T10:00:00Z", "East Works", [E.line("Mon Mar 02 09:58:12 2026", "device", "critical", "EV-0040")])
    r = run_flow(built["alert_intake"], wb, trigger=t)
    s.check("intake run status", r["status"], "Failed")
    s.check("rows after the failed run", len(wb.tables[EAST]), 0)
    box, sp = FakeMailbox([E.message(t)]), site()
    r = run_flow(built["backlog_check"], wb, mailbox=box, sharepoint=sp, now="2026-03-02T12:25:00Z")
    s.check("backlog run status", r["status"], "Succeeded")
    s.check("backlog result", r["result"], {"read": 1, "candidates": 1, "added": 1})
    s.check("row written", (wb.tables[EAST] or [{}])[0].get("Event ID"), "EV-0040")
    s.check("admin emails", [m["Subject"] for m in r["sent"]], ["Backlog check added 1 alert row(s)"])
    s.check("its row in the flow health list", [health(sp)["backlog-check"][k] for k in ("LastRun", "Status", "Details")],
            ["2026-03-02 12:25:00", "OK", "Read 1 email(s), added 1 row(s)"])
    r = run_flow(built["backlog_check"], wb, mailbox=box, sharepoint=sp, now="2026-03-02T14:25:00Z")
    s.check("next backlog run", [r["result"], len(r["sent"]), len(wb.tables[EAST])],
            [{"read": 1, "candidates": 1, "added": 0}, 0, 1])
    s.check("the same health row, updated", [len(sp.lists[CONFIG["healthList"]]), health(sp)["backlog-check"]["LastRun"]],
            [1, "2026-03-02 14:25:00"])
    return s


def many_pages():
    s = Scenario("A full mailbox", "120 alert emails come back from the mail service in three pages. Emails younger "
                 "than 30 minutes and older than 6 hours are left out.")
    units = ["North Plant", "East Works", "Harbor Depot"]
    box = []
    for i in range(120):   # one a minute from 08:00
        hh, mm = 8 + i // 60, i % 60
        box.append(E.message(E.trigger(100 + i, f"2026-03-02T{hh:02d}:{mm:02d}:30Z", units[i % 3], [
            E.line(f"Mon Mar 02 {hh:02d}:{mm:02d}:05 2026", "logon", "high", f"EV-1{i:03d}")])))
    young = E.message(E.trigger(900, "2026-03-02T12:10:00Z", "North Plant", [E.line("Mon Mar 02 12:09:00 2026", "scan", "high", "EV-1900")]))
    old = E.message(E.trigger(901, "2026-03-02T06:00:00Z", "North Plant", [E.line("Mon Mar 02 05:59:00 2026", "scan", "high", "EV-1901")]))
    mail, wb = FakeMailbox(box + [young, old]), workbook()
    wb.tables[NORTH].append({**{c: "" for c in X.COLUMNS}, "Event ID": "EV-1000"})   # one of them is already there
    r = run_flow(flows()["backlog_check"], wb, mailbox=mail, sharepoint=site(), now="2026-03-02T12:25:00Z")
    s.check("run status", r["status"], "Succeeded")
    s.check("pages read", mail.calls, 3)
    s.check("result", r["result"], {"read": 120, "candidates": 120, "added": 119})
    s.check("rows per table", [len(wb.tables[t]) for t in TABLES], [40, 40, 40])
    ids = [row["Event ID"] for t in TABLES for row in wb.tables[t]]
    s.check("no event twice, none left out", [len(ids), len(set(ids)), "EV-1900" in ids, "EV-1901" in ids],
            [120, 120, False, False])
    return s


def mailbox_down():
    s = Scenario("Mail service down", "The backlog check stops as Failed and changes nothing. It writes no health "
                 "row, so the health check reports it as not run.")
    wb, sp = workbook(), site()
    r = run_flow(flows()["backlog_check"], wb, mailbox=FakeMailbox([], fail=True), sharepoint=sp,
                 now="2026-03-02T12:25:00Z")
    s.check("health rows written", len(sp.lists[CONFIG["healthList"]]), 0)
    s.check("run status", r["status"], "Failed")
    s.check("message", r["message"][:33], "The mailbox could not be read. No")
    s.check("rows added", wb.adds, 0)
    return s


def morning():
    """The sample day, then the next morning's scheduled flows in order. Returns everything the pages show."""
    built = flows()
    wb, _ = sample_day()
    sp = site()
    out = {"workbook": wb, "site": sp}
    out["last_saturday"] = run_flow(built["weekly_report"], wb, sharepoint=sp, now="2026-02-28T18:30:00Z")
    out["shift_1330"] = run_flow(built["shift_email"], wb, sharepoint=sp, now="2026-03-02T13:30:00Z")
    out["shift_2130"] = run_flow(built["shift_email"], wb, sharepoint=sp, now="2026-03-02T21:30:00Z")
    out["audit"] = run_flow(built["integrity_audit"], wb, sharepoint=sp, now="2026-03-03T04:20:00Z")
    out["backlog"] = run_flow(built["backlog_check"], wb, mailbox=FakeMailbox([E.message(t) for t in E.sample_day()]),
                              sharepoint=sp, now="2026-03-03T06:15:00Z")
    out["report"] = run_flow(built["daily_report"], wb, sharepoint=sp, now="2026-03-03T06:40:00Z")
    # people answer in the list: one of North Plant's two, all of East Works', none of Harbor Depot's
    answer_list(sp, "North Plant")[0].update(Answer="True positive", AnsweredBy="north.lead@example.org")
    for item in answer_list(sp, "East Works"):
        item.update(Answer="False positive", AnsweredBy="east.lead@example.org")
    out["summary"] = run_flow(built["answers_summary"], wb, sharepoint=sp, now="2026-03-03T07:10:00Z")
    out["health"] = run_flow(built["health_check"], wb, sharepoint=sp, now="2026-03-03T07:25:00Z")
    return out


def daily_report():
    s = Scenario("Daily report and answer lists", "Each unit's alerts of the last 24 hours go to the people on the "
                 "recipients list, and each alert becomes one item in the unit's answer list. Two alerts from before the "
                 "window belong to the report of the day before.")
    m = morning()
    r, sp = m["report"], m["site"]
    s.check("run status", r["status"], "Succeeded")
    s.check("result", r["result"], {"emails": 2, "items": 6, "problems": ["No recipients for Harbor Depot"]})
    s.check("subjects", [e["Subject"] for e in r["sent"]], [
        "Daily alert report | North Plant | 2 alert(s) | 2026-03-03",
        "Daily alert report | East Works | 2 alert(s) | 2026-03-03"])
    s.check("who gets North Plant's", [r["sent"][0]["To"], r["sent"][0]["Cc"]],
            ["north.lead@example.org;north.shift@example.org", "soc.team@example.org"])
    body = r["sent"][0]["Body"] if r["sent"] else ""
    s.check("the email lists the alerts, safely encoded", ["DEMO-0412" in body, "CTRL-B &amp; was" in body,
            "/Lists/Alert%20Answers%20-%20North%20Plant" in body], [True, True, True])
    s.check("answer items per unit", [len(answer_list(sp, u["sheet"])) for u in CONFIG["units"]], [2, 2, 2])
    first = answer_list(sp, "North Plant")[0]
    s.check("an answer item", {k: first[k] for k in ("Title", "AlertTime", "Severity", "RuleID", "EventID", "ReportDay")},
            {"Title": "Sample rule: controller program changed", "AlertTime": "2026-03-02 07:38:51",
             "Severity": "Critical", "RuleID": "DEMO-0412", "EventID": "", "ReportDay": "2026-03-03"})
    s.check("its health row", [health(sp)["daily-report"][k] for k in ("Status", "Details")],
            ["Problem", "Report of 2026-03-03: sent 2 email(s), added 6 answer item(s). No recipients for Harbor Depot"])
    # the report run again the same morning adds no item twice
    r2 = run_flow(flows()["daily_report"], m["workbook"], sharepoint=sp, now="2026-03-03T07:40:00Z")
    s.check("run again: items added", r2["result"]["items"], 0)
    # the next day the same alerts are outside the 24 hours
    r3 = run_flow(flows()["daily_report"], m["workbook"], sharepoint=sp, now="2026-03-04T10:00:00Z")
    s.check("a day later: nothing to report", [r3["result"]["emails"], r3["result"]["items"]], [0, 0])
    return s


def answers_summary():
    s = Scenario("Answers summary", "One email says how many alerts each unit has answered and where the oldest open "
                 "one is.")
    m = morning()
    r = m["summary"]
    s.check("run status", r["status"], "Succeeded")
    s.check("subject", [e["Subject"] for e in r["sent"]], ["Alert answers | 3 of 6 answered | 2026-03-03"])
    s.check("to", r["sent"][0]["To"] if r["sent"] else None, "soc.team@example.org")
    s.check("lines", r["result"]["lines"], [
        {"unit": "North Plant", "total": 2, "answered": 1, "open": 1, "oldest": "2026-03-03"},
        {"unit": "East Works", "total": 2, "answered": 2, "open": 0, "oldest": ""},
        {"unit": "Harbor Depot", "total": 2, "answered": 0, "open": 2, "oldest": "2026-03-03"}])
    s.check("its health row", [health(m["site"])["answers-summary"][k] for k in ("Status", "Details")],
            ["OK", "3 of 6 answered since 2026-02-24"])
    return s


def health_check():
    s = Scenario("Health check", "One email says whether each scheduled flow ran on time and how it ended. A flow "
                 "that stopped running shows as LATE or NOT RUN.")
    m = morning()
    r = m["health"]
    s.check("run status", r["status"], "Succeeded")
    s.check("statuses", [(c["name"], c["status"]) for c in r["result"]["checks"]], [
        ("Backlog check (every 2 hours)", "OK"), ("Daily report (06:40)", "PROBLEM"), ("Answers summary (07:10)", "OK"),
        ("Weekly report (Saturday 18:30)", "OK"), ("Shift email (13:30 and 21:30)", "OK"),
        ("Integrity audit (04:20)", "PROBLEM")])
    s.check("email", [(e["To"], e["Subject"], e["Importance"]) for e in r["sent"]],
            [("flow.admin@example.org", "Flow health | 2 problem(s)", "High")])
    s.check("nothing posted to Teams while email works", r["posted"], [])
    # five hours later the backlog check has not run again, and the summary's row is gone
    sp = m["site"]
    sp.lists[CONFIG["healthList"]][:] = [x for x in sp.lists[CONFIG["healthList"]] if x["Title"] != "answers-summary"]
    health(sp)["daily-report"]["Status"] = "OK"
    r = run_flow(flows()["health_check"], m["workbook"], sharepoint=sp, now="2026-03-03T12:00:00Z")
    s.check("later: statuses", [c["status"] for c in r["result"]["checks"]], ["LATE", "OK", "NOT RUN", "OK", "OK", "PROBLEM"])
    # the next evening the 13:30 shift email never came
    r = run_flow(flows()["health_check"], m["workbook"], sharepoint=sp, now="2026-03-03T19:00:00Z")
    s.check("a shift email that did not come", r["result"]["checks"][4]["status"], "LATE")
    r = run_flow(flows()["health_check"], m["workbook"], sharepoint=sp, now="2026-03-03T12:00:00Z")
    s.check("later: subject", r["sent"][0]["Subject"], "Flow health | 3 problem(s)")
    # the mail service is down: the same message goes to the Teams channel, and the run ends Failed
    r = run_flow(flows()["health_check"], m["workbook"], sharepoint=sp, now="2026-03-03T12:00:00Z", mail_down=True)
    s.check("mail down", [r["status"], len(r["sent"]), len(r["posted"])], ["Failed", 0, 1])
    post = r["posted"][0] if r["posted"] else {"message": "", "channel": ""}
    s.check("the Teams post", [post["channel"], "Flow health | 3 problem(s)" in post["message"],
            "could not be sent" in post["message"], "Backlog check" in post["message"]],
            ["sample-channel-id", True, True, True])
    # everything on time and OK
    sp.lists[CONFIG["healthList"]][:] = [
        {"ID": i, "Title": k, "LastRun": "2026-03-03 11:30:00", "Status": "OK", "Details": "ok"}
        for i, k in enumerate(("backlog-check", "daily-report", "answers-summary", "weekly-report", "shift-email",
                               "integrity-audit"), 1)]
    r = run_flow(flows()["health_check"], m["workbook"], sharepoint=sp, now="2026-03-03T12:00:00Z")
    s.check("all on time", [(e["Subject"], e["Importance"]) for e in r["sent"]], [("Flow health | all OK", "Normal")])
    return s


def shift_email():
    s = Scenario("Shift email", "At 13:30 and 21:30 the team on shift gets every alert new since the last shift "
                 "email, from every unit. It is sent even when nothing is new.")
    m = morning()
    a, b = m["shift_1330"], m["shift_2130"]
    s.check("run statuses", [a["status"], b["status"]], ["Succeeded", "Succeeded"])
    s.check("13:30 looks back 16 hours", a["result"], {"alerts": 8, "from": "2026-03-01 21:30:00"})
    s.check("13:30 email", [(e["To"], e["Subject"], e["Importance"]) for e in a["sent"]],
            [("soc.shift@example.org", "Shift alert email | 8 new alert(s) | 2026-03-02 13:30", "High")])
    body = a["sent"][0]["Body"] if a["sent"] else ""
    s.check("alerts of every unit, oldest first", [body.count("<tr>"), body.find("North Plant") < body.find("East Works")
            < body.find("Harbor Depot")], [9, True])
    s.check("21:30 looks back 8 hours", b["result"], {"alerts": 0, "from": "2026-03-02 13:30:00"})
    s.check("21:30 email is still sent", [(e["Subject"], e["Importance"], "No new alerts" in e["Body"]) for e in b["sent"]],
            [("Shift alert email | 0 new alert(s) | 2026-03-02 21:30", "Normal", True)])
    s.check("its health row", [health(m["site"])["shift-email"][k] for k in ("LastRun", "Status", "Details")],
            ["2026-03-02 21:30:00", "OK", "0 new alert(s) since 2026-03-02 13:30:00"])
    return s


def weekly_report():
    s = Scenario("Weekly report", "On Saturday evening the week's alerts are counted by rule and by answer. Each unit "
                 "gets its own rules, and the owning team gets every unit's for tuning.")
    m = morning()
    sp = m["site"]
    r = run_flow(flows()["weekly_report"], m["workbook"], sharepoint=sp, now="2026-03-07T18:30:00Z")
    s.check("run status", r["status"], "Succeeded")
    s.check("counts", [r["result"]["alerts"], r["result"]["unitEmails"], r["result"]["problems"]],
            [6, 2, ["No recipients for Harbor Depot"]])
    s.check("subjects", [e["Subject"] for e in r["sent"]], [
        "Weekly alert report | North Plant | 2 alert(s) | week to 2026-03-07",
        "Weekly alert report | East Works | 2 alert(s) | week to 2026-03-07",
        "Weekly alert report | all units | 6 alert(s) | week to 2026-03-07"])
    s.check("who gets them", [e["To"] for e in r["sent"]],
            ["north.lead@example.org;north.shift@example.org", "east.lead@example.org", "soc.team@example.org"])
    lines = {(l["unit"], l["ruleId"]): l for l in r["result"]["lines"]}
    s.check("lines", len(lines), 6)
    s.check("a rule answered true positive", lines.get(("North Plant", "DEMO-0412")),
            {"unit": "North Plant", "ruleId": "DEMO-0412", "rule": "Sample rule: controller program changed", "alerts": 1,
             "truePositive": 1, "falsePositive": 0, "expected": 0, "open": 0})
    s.check("a rule answered false positive", [lines.get(("East Works", "DEMO-0101"), {}).get(k)
            for k in ("truePositive", "falsePositive", "open")], [0, 1, 0])
    s.check("a rule not answered", lines.get(("Harbor Depot", "DEMO-0310"), {}).get("open"), 1)
    s.check("its health row", [health(sp)["weekly-report"][k] for k in ("Status", "Details")],
            ["Problem", "Week to 2026-03-07: 6 alert(s), 3 email(s). No recipients for Harbor Depot"])
    quiet = m["last_saturday"]
    s.check("a week with no alerts: only the full report", [e["Subject"] for e in quiet["sent"]],
            ["Weekly alert report | all units | 0 alert(s) | week to 2026-02-28"])
    return s


def planted():
    """The sample morning with four things planted that should never be there. Returns (workbook, site)."""
    m = morning()
    wb, sp = m["workbook"], m["site"]
    wb.tables[EAST].append(dict(wb.tables[EAST][0]))                                    # the same alert twice
    wb.tables[NORTH].append({**wb.tables[NORTH][0], "Event ID": "", "Rule ID": "", "Rule Name": "typed by hand",
                             "Alert Time": "yesterday afternoon"})                      # no rule, and not a time
    answer_list(sp, "North Plant").append(dict(answer_list(sp, "North Plant")[0], ID=999))   # the same item twice
    return wb, sp


def integrity_audit():
    s = Scenario("Integrity audit", "Every table and answer list is read and counted for duplicates, rows nobody "
                 "could read, rows with no rule and times that are not times. An email goes out only when something "
                 "is found, and to Teams when email is down.")
    clean_wb, clean_sp = workbook(), site()
    run_flow(flows()["alert_intake"], clean_wb, trigger=E.sample_day()[0])
    r = run_flow(flows()["integrity_audit"], clean_wb, sharepoint=clean_sp, now="2026-03-03T04:20:00Z")
    s.check("nothing wrong: no email", [r["status"], r["result"]["issues"], len(r["sent"])], ["Succeeded", 0, 0])
    s.check("nothing wrong: health row", [health(clean_sp)["integrity-audit"][k] for k in ("Status", "Details")],
            ["OK", "Audited 3 table(s) and list(s): 0 issue(s)"])
    m = morning()
    s.check("the sample morning: its unreadable email is found", [m["audit"]["result"]["issues"],
            [e["Subject"] for e in m["audit"]["sent"]]], [1, ["Integrity audit | 1 issue(s)"]])
    wb, sp = planted()
    r = run_flow(flows()["integrity_audit"], wb, sharepoint=sp, now="2026-03-04T04:20:00Z")
    lines = {l["unit"]: l for l in r["result"]["lines"]}
    s.check("issues found", r["result"]["issues"], 5)
    s.check("North Plant", lines.get("North Plant"), {"unit": "North Plant", "rows": 4, "items": 3, "duplicateRows": 0,
            "parseCheck": 0, "noRule": 1, "badTime": 1, "duplicateItems": 1})
    s.check("East Works", [lines.get("East Works", {}).get(k) for k in ("rows", "duplicateRows")], [4, 1])
    s.check("Harbor Depot", lines.get("Harbor Depot", {}).get("parseCheck"), 1)
    s.check("email", [(e["To"], e["Subject"], e["Importance"]) for e in r["sent"]],
            [("flow.admin@example.org", "Integrity audit | 5 issue(s)", "High")])
    s.check("health row", health(sp)["integrity-audit"]["Status"], "Problem")
    r = run_flow(flows()["integrity_audit"], wb, sharepoint=sp, now="2026-03-04T04:20:00Z", mail_down=True)
    s.check("mail down: posted to Teams instead", [len(r["sent"]), len(r["posted"]),
            "Integrity audit | 5 issue(s)" in (r["posted"][0]["message"] if r["posted"] else "")], [0, 1, True])
    return s


def list_setup():
    s = Scenario("List setup and permissions", "Run by hand on an empty site, it makes every list and makes each one "
                 "private. Run again after people are put on the recipients list, it gives each unit's people access "
                 "to that unit's answer list only, and takes it away from people who were removed.")
    d, sp, wb = flows()["list_setup"], FakeSharePoint([]), workbook()
    r = run_flow(d, wb, sharepoint=sp, now="2026-03-01T09:00:00Z")
    s.check("first run", [r["status"], r["result"]["made"], r["result"]["added"], r["result"]["problems"]],
            ["Succeeded", 5, 0, []])
    s.check("lists made", sorted(sp.lists), sorted([CONFIG["recipientsList"], CONFIG["healthList"]]
                                                   + [u["answerList"] for u in CONFIG["units"]]))
    s.check("every list is private", [m["private"] for m in sp.meta.values()], [True] * 5)
    s.check("answer list columns", sp.meta["Alert Answers - North Plant"]["fields"],
            ["Title", "AlertTime", "Severity", "RuleID", "Description", "EventID", "AlertKey", "ReportDay", "Answer",
             "AnsweredBy"])
    s.check("result email", [e["Subject"] for e in r["sent"]], ["List setup | 5 list(s) | 5 made | 0 added | 0 removed"])
    # the admin fills in the recipients list, then runs it again
    sp.seed(CONFIG["recipientsList"], RECIPIENTS)
    r = run_flow(d, wb, sharepoint=sp, now="2026-03-01T09:30:00Z")
    s.check("second run", [r["result"]["made"], r["result"]["added"], r["result"]["removed"]], [0, 4, 0])
    access = {u["sheet"]: sorted(sp.meta[u["answerList"]]["access"]) for u in CONFIG["units"]}
    s.check("who can open each answer list", access, {
        "North Plant": ["north.lead@example.org", "north.shift@example.org", "soc.team@example.org"],
        "East Works": ["east.lead@example.org"], "Harbor Depot": []})
    s.check("nobody was given the recipients or health list", [sp.meta[CONFIG[k]]["access"] for k in
            ("recipientsList", "healthList")], [{}, {}])
    r = run_flow(d, wb, sharepoint=sp, now="2026-03-01T09:40:00Z")
    s.check("third run changes nothing", [r["result"]["made"], r["result"]["added"], r["result"]["removed"]], [0, 0, 0])
    # someone leaves North Plant and someone joins Harbor Depot
    sp.lists[CONFIG["recipientsList"]][:] = [x for x in sp.lists[CONFIG["recipientsList"]]
                                             if x["Email"] != "north.shift@example.org"]
    sp.seed(CONFIG["recipientsList"], [{"Unit": "Harbor Depot", "Role": "To", "Email": "Harbor.Lead@example.org"}])
    r = run_flow(d, wb, sharepoint=sp, now="2026-03-05T09:00:00Z")
    lines = {l["list"]: l for l in r["result"]["lines"]}
    s.check("after the change", [r["result"]["added"], r["result"]["removed"]], [1, 1])
    s.check("North Plant's line", lines.get("Alert Answers - North Plant"), {
        "list": "Alert Answers - North Plant", "made": "was there", "private": "was private", "added": "",
        "removed": "north.shift@example.org"})
    s.check("Harbor Depot's people", sorted(sp.meta["Alert Answers - Harbor Depot"]["access"]),
            ["harbor.lead@example.org"])
    # the lists it made are the lists the other flows use
    wb2, _ = sample_day()
    r = run_flow(flows()["daily_report"], wb2, sharepoint=sp, now="2026-03-03T06:40:00Z")
    s.check("the daily report runs on them", [r["status"], r["result"]["emails"], r["result"]["items"]],
            ["Succeeded", 3, 6])
    return s


def list_missing():
    s = Scenario("A list is missing", "The daily report cannot read the recipients list. The run ends Failed and its "
                 "health row says so.")
    wb, _ = sample_day()
    sp = site()
    del sp.lists[CONFIG["recipientsList"]]
    r = run_flow(flows()["daily_report"], wb, sharepoint=sp, now="2026-03-03T06:40:00Z")
    s.check("run status", r["status"], "Failed")
    s.check("emails sent", len(r["sent"]), 0)
    s.check("its health row", health(sp).get("daily-report", {}).get("Status"), "Failed")
    return s


ALL = [one_email, other_layout, repeats, not_for_a_unit, low_only, unreadable, local_time, busy_workbook, many_pages,
       mailbox_down, daily_report, answers_summary, shift_email, weekly_report, integrity_audit, health_check,
       list_setup, list_missing]


def run_all():
    return [fn() for fn in ALL]


def sample_day():
    """The sample day through alert intake: (workbook, one result per email)."""
    wb, d = workbook(), flows()["alert_intake"]
    return wb, [(t, run_flow(d, wb, trigger=t)) for t in E.sample_day()]


if __name__ == "__main__":
    done = run_all()
    for s in done:
        print(("ok  " if s.passed else "BAD ") + s.name)
        for c in s.checks:
            if not c["ok"]:
                print(f"       {c['label']}: got {json.dumps(c['got'])}, want {json.dumps(c['want'])}")
    n, bad = sum(len(s.checks) for s in done), sum(not c["ok"] for s in done for c in s.checks)
    print(f"{n - bad} of {n} checks passed in {len(done)} scenarios")
    sys.exit(1 if bad else 0)
