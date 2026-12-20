"""Made-up alert emails in the shape the flows read: a sentence that names the unit, then an HTML results table.

Every name, address, rule and event here is invented. Addresses use the documentation ranges 192.0.2.0/24,
198.51.100.0/24 and 203.0.113.0/24, and the domains are example.com, example.net and example.org.
"""
import html

SENDER = "alerts@example.com"
SUBJECT = "Alert: High and Critical results"
HEADER = ("time", "rule", "description", "severity", "event_id")

# (rule, description) pairs for the sample lines
RULES = {
    "logon": ("DEMO-0101 - Sample rule: repeated failed sign-ins",
              "12 failed sign-ins for user 'op.rivera' on hmi-07.example.net from 192.0.2.44"),
    "device": ("DEMO-0205 - Sample rule: new device on a control network",
               "A device not seen before (198.51.100.23) answered on segment CTRL-B & was not in the inventory"),
    "remote": ("DEMO-0310 - Sample rule: remote session outside working hours",
               "Remote session to eng-ws-03.example.net opened from 203.0.113.9 at 02:10"),
    "config": ("DEMO-0412 - Sample rule: controller program changed",
               "Program download to controller plc-east-12.example.net by user 'j.okafor'"),
    "scan": ("DEMO-0520 - Sample rule: address sweep",
             "198.51.100.77 tried 240 addresses in 60 seconds"),
}


def line(time, rule_key, severity, event_id=""):
    rule, description = RULES[rule_key]
    return (time, rule, description, severity, event_id)


def table(lines, header=HEADER, with_header=True):
    def cells(tag, values):
        return "".join(f"<{tag}>{html.escape(str(v), quote=True)}</{tag}>" for v in values)
    head = f"<tr>{cells('th', header)}</tr>\n" if with_header else ""
    return "<table border=\"1\">\n" + head + "".join(f"<tr>{cells('td', l)}</tr>\n" for l in lines) + "</table>"


def alert_html(unit, lines, header=HEADER, with_header=True):
    return ("<html><body><p>The alert query &#39;High and Critical results&#39; found results for "
            f"{html.escape(unit)}.</p>\n{table(lines, header, with_header)}\n"
            "<p>This message was sent automatically.</p></body></html>")


def trigger(i, received, unit, lines, subject=SUBJECT, **kw):
    """One email as the 'new email' trigger hands it to a flow."""
    return {"id": f"msg-{i:04d}", "subject": subject, "from": SENDER, "receivedDateTime": received,
            "body": alert_html(unit, lines, **kw)}


def message(t):
    """The same email as the mail API lists it."""
    return {"id": t["id"], "subject": t["subject"], "from": {"emailAddress": {"address": t["from"]}},
            "receivedDateTime": t["receivedDateTime"], "body": {"contentType": "html", "content": t["body"]}}


def sample_day():
    """Eight emails of one made-up morning, as triggers, oldest first."""
    return [
        trigger(1, "2026-03-02T06:02:11Z", "North Plant", [
            line("Mon Mar 02 05:58:40 2026", "logon", "high", "EV-7F3A-0001"),
            line("Mon Mar 02 05:59:02 2026", "scan", "medium", "EV-7F3A-0002")]),
        trigger(2, "2026-03-02T06:31:54Z", "East Works", [
            line("Mon Mar 02 06:30:15 2026", "device", "critical", "EV-7F3A-0003")]),
        trigger(3, "2026-03-02T07:15:09Z", "Harbor Depot", [
            line("Mon Mar 02 07:12:33 2026", "remote", "HIGH", "EV-7F3A-0004"),
            line("Mon Mar 02 07:12:33 2026", "remote", "HIGH", "EV-7F3A-0004")]),   # the same event listed twice
        trigger(4, "2026-03-02T07:40:27Z", "North Plant", [
            line("Mon Mar 02 07:38:51 2026", "config", "Critical"),                  # no event id in this email
            line("Mon Mar 02 07:39:10 2026", "scan", "low")]),
        trigger(5, "2026-03-02T08:05:00Z", "Staff newsletter", []),                   # not an alert for any unit
        trigger(6, "2026-03-02T08:22:46Z", "East Works", [
            line("Mon Mar 02 08:20:05 2026", "logon", "high", "EV-7F3A-0005"),
            line("Mon Mar 02 08:21:17 2026", "config", "critical", "EV-7F3A-0006")]),
        trigger(7, "2026-03-02T09:01:30Z", "Harbor Depot", [("not", "a", "table", "anyone", "expected")],
                with_header=False),                                                   # cannot be read: PARSE CHECK
        trigger(8, "2026-03-02T09:44:03Z", "North Plant", [
            line("Mon Mar 02 09:41:58 2026", "device", "High", "EV-7F3A-0007")]),
    ]
