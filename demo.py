"""Build the flows, check them, run every scenario and the sample day, and write the results as HTML pages.

    python demo.py        writes four pages to demo_output/
"""
import copy
import html
import sys
from pathlib import Path

import build_flows
import scenarios
from flowkit import lint, runafter_check

OUT = Path(__file__).resolve().parent / "demo_output"
BANNER = "Sample data only"
CSS = """
body{font-family:Segoe UI,Arial,sans-serif;margin:0;color:#1c2330;background:#f5f6f8}
.banner{background:#8a4b00;color:#fff;text-align:center;font-weight:700;letter-spacing:.06em;padding:7px;font-size:15px}
main{padding:18px 28px 28px}
h1{font-size:22px;margin:0 0 4px} p.sub{margin:0 0 16px;color:#566}
h2{font-size:16px;margin:20px 0 8px}
.tiles{display:flex;gap:12px;margin:0 0 6px}
.tile{background:#fff;border:1px solid #d9dde3;border-radius:8px;padding:10px 16px;min-width:150px}
.tile b{display:block;font-size:24px} .tile span{color:#566;font-size:13px}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid #d9dde3;font-size:13px}
th{background:#e9edf2;text-align:left;padding:6px 9px;border-bottom:1px solid #cfd5dd}
td{padding:6px 9px;border-bottom:1px solid #e6e9ee;vertical-align:top}
.ok{color:#176b2c;font-weight:700} .bad{color:#b3261e;font-weight:700}
.sev-High{color:#9a5b00;font-weight:700} .sev-Critical{color:#b3261e;font-weight:700}
.cols{display:flex;gap:22px} .cols>div{flex:1}
.mail{background:#fff;border:1px solid #c9ced6;border-radius:8px}
.mailhead{background:#f0f2f5;border-bottom:1px solid #d9dde3;padding:8px 12px;font-size:12.5px;border-radius:8px 8px 0 0}
.mailbody{padding:8px 12px 12px;font-size:13px}
"""


def page(name, title, sub, body):
    OUT.mkdir(exist_ok=True)
    doc = (f"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>{html.escape(title)}</title>"
           f"<style>{CSS}</style></head><body><div class=\"banner\">{BANNER}</div><main><h1>{html.escape(title)}</h1>"
           f"<p class=\"sub\">{html.escape(sub)}</p>{body}</main></body></html>")
    (OUT / name).write_text(doc, encoding="utf-8", newline="\n")


def count_actions(actions):
    n = 0
    for a in actions.values():
        n += 1 + count_actions(a.get("actions", {})) + count_actions(a.get("else", {}).get("actions", {}))
    return n


def checks_page(built, done, static_problems):
    n = sum(len(s.checks) for s in done)
    good = sum(c["ok"] for s in done for c in s.checks)
    tiles = [(len(built), "flow definitions built"), (sum(count_actions(d["actions"]) for d in built.values()), "actions in them"),
             (f"{good} of {n}", "scenario checks passed"), (len(static_problems), "static check problems")]
    body = "<div class=\"tiles\">" + "".join(f"<div class=\"tile\"><b>{v}</b><span>{html.escape(k)}</span></div>"
                                             for v, k in tiles) + "</div>"
    rows = "".join(
        f"<tr><td>{html.escape(s.name)}</td><td>{html.escape(s.what)}</td><td>{sum(c['ok'] for c in s.checks)} of "
        f"{len(s.checks)}</td><td class=\"{'ok' if s.passed else 'bad'}\">{'Passed' if s.passed else 'FAILED'}</td></tr>"
        for s in done)
    body += ("<h2>Scenarios run in the offline engine</h2><table><tr><th>Scenario</th><th>What it shows</th>"
             f"<th>Checks</th><th>Result</th></tr>{rows}</table>")
    page("1_checks.html", "Flow checks", "The flows are built from the sample config, checked for mistakes the "
         "platform would refuse, and run against made-up emails.", body)


def sample_day_page(wb, results):
    rows = "".join(
        f"<tr><td>{html.escape(t['receivedDateTime'][11:19])}</td><td>{html.escape(r['result']['unit'])}</td>"
        f"<td class=\"ok\">{r['status']}</td><td>{r['result']['added']}</td><td>{r['actions_run']}</td></tr>"
        for t, r in results)
    body = ("<div class=\"cols\"><div style=\"flex:0 0 430px\"><h2>Eight emails, one run each</h2><table><tr>"
            f"<th>Received (UTC)</th><th>Unit found</th><th>Run</th><th>Rows added</th><th>Actions run</th></tr>{rows}"
            "</table></div><div><h2>The workbook tables afterwards</h2>")
    show = ("Alert Time", "Severity", "Rule ID", "Description", "Event ID")
    for unit in scenarios.CONFIG["units"]:
        trs = "".join("<tr>" + "".join(
            f"<td class=\"sev-{html.escape(r[c])}\">{html.escape(r[c])}</td>" if c == "Severity"
            else f"<td>{html.escape(r[c])}</td>" for c in show) + "</tr>" for r in wb.tables[unit["table"]])
        body += (f"<h2 style=\"margin-top:10px\">{html.escape(unit['sheet'])} ({len(wb.tables[unit['table']])} rows)"
                 "</h2><table><tr>" + "".join(f"<th>{c}</th>" for c in show) + f"</tr>{trs}</table>")
    body += "</div></div>"
    page("2_sample_day.html", "A sample day through alert intake", "Each email is one run of the alert intake flow. "
         "Low and Medium lines are left out, a repeated event is written once, and an email that cannot be read gets "
         "a PARSE CHECK row.", body)


def email_box(e):
    """One sent email as a mail program shows it: who it went to, the subject, then the body the flow wrote."""
    head = "".join(f"<div><b>{k}:</b> {html.escape(e[k])}</div>" for k in ("To", "Cc", "Subject") if e.get(k))
    return f"<div class=\"mail\"><div class=\"mailhead\">{head}</div><div class=\"mailbody\">{e['Body']}</div></div>"


def list_table(items, columns):
    head = "".join(f"<th>{html.escape(c)}</th>" for c in columns)
    rows = "".join("<tr>" + "".join(f"<td>{html.escape(str(i.get(c, '')))}</td>" for c in columns) + "</tr>"
                   for i in items)
    return f"<table><tr>{head}</tr>{rows}</table>"


def setup_email(built):
    """The list setup flow on an empty site, then again once people are on the recipients list: its second email."""
    sp, wb = scenarios.FakeSharePoint([]), scenarios.workbook()
    scenarios.run_flow(built["list_setup"], wb, sharepoint=sp, now="2026-03-01T09:00:00Z")
    sp.seed(scenarios.CONFIG["recipientsList"], scenarios.RECIPIENTS)
    return scenarios.run_flow(built["list_setup"], wb, sharepoint=sp, now="2026-03-01T09:30:00Z")["sent"][0]


def report_page(m, setup):
    sp, cfg = m["site"], scenarios.CONFIG
    body = ("<div class=\"cols\"><div><h2>Daily report: the email North Plant's people get</h2>"
            + email_box(m["report"]["sent"][0]) + "<h2>Who gets it: the list \"" + html.escape(cfg["recipientsList"])
            + "\"</h2>" + list_table(sp.lists[cfg["recipientsList"]], ("Unit", "Role", "Email"))
            + "<h2>Answers summary email</h2>" + email_box(m["summary"]["sent"][0]) + "</div><div>")
    for unit in cfg["units"][:2]:
        body += (f"<h2>Answer list \"{html.escape(unit['answerList'])}\"</h2>"
                 + list_table(sp.lists[unit["answerList"]], ("AlertTime", "Severity", "RuleID", "Title", "Answer",
                                                              "AnsweredBy")))
    body += ("<h2>List setup: its result after people were put on the recipients list</h2>" + email_box(setup)
             + "</div></div>")
    page("3_lists_report_and_answers.html", "List setup, daily report, answer lists and answers summary", "The setup "
         "flow makes the lists and decides who can open each one. The daily report emails each unit its alerts and "
         "adds each one to the unit's answer list. People answer in the list, and the summary counts the answers.",
         body)


def monitoring_page(m, weekly, audit, teams_post):
    full = weekly["sent"][-1]
    post = ("<div class=\"mail\"><div class=\"mailhead\"><div><b>Posted by:</b> Flow bot</div><div><b>Channel:</b> "
            + html.escape(teams_post["channel"]) + "</div></div><div class=\"mailbody\">" + teams_post["message"]
            + "</div></div>")
    body = ("<div class=\"cols\"><div><h2>Weekly report: every unit by rule, for tuning</h2>" + email_box(full)
            + "<h2>Shift email at 21:30, sent even with nothing new</h2>" + email_box(m["shift_2130"]["sent"][0])
            + "</div><div><h2>Integrity audit email, sent only when something is found</h2>"
            + email_box(audit["sent"][0]) + "<h2>Health check, posted to Teams because email was down</h2>" + post
            + "</div></div>")
    page("4_weekly_shift_audit_and_health.html", "Weekly report, shift email, integrity audit and health check",
         "Each scheduled flow writes a row about its last run, and the health check reports on all of them. The "
         "problem messages go to a Teams channel when the mail service cannot send them.", body)


def main():
    build_flows.main([])
    built = scenarios.flows()
    static_problems = [p for d in built.values() for p in lint.lint(d) + runafter_check.check(d)]
    done = scenarios.run_all()
    wb, results = scenarios.sample_day()
    morning = scenarios.morning()
    checks_page(built, done, static_problems)
    sample_day_page(wb, results)
    report_page(morning, setup_email(built))
    weekly = scenarios.run_flow(built["weekly_report"], morning["workbook"], sharepoint=copy.deepcopy(morning["site"]),
                                now="2026-03-07T18:30:00Z")
    # the same morning with four things planted that should not be there, then a mail outage
    wb, sp = scenarios.planted()
    audit = scenarios.run_flow(built["integrity_audit"], wb, sharepoint=sp, now="2026-03-04T04:20:00Z")
    down = scenarios.run_flow(built["health_check"], morning["workbook"], sharepoint=morning["site"],
                              now="2026-03-03T07:25:00Z", mail_down=True)
    monitoring_page(morning, weekly, audit, down["posted"][0])
    bad = sum(not c["ok"] for s in done for c in s.checks) + len(static_problems)
    print(f"{len(done)} scenarios, {sum(len(s.checks) for s in done)} checks, {bad} problems. Pages are in demo_output/")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
