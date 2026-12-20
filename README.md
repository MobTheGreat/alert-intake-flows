# Alert intake flows

Power Automate flows that turn alert emails into spreadsheet rows, report them to each unit, track the answers in SharePoint lists, and watch their own health. They are built from Python and tested offline before they are imported.

> This is a cleaned demonstration version of the project. Employer and customer names have been removed. All data, names, IP addresses, and threat information shown here are randomly generated. Nothing in this repository comes from a real organization, environment, or intelligence source.

## Summary

**The problem.** A SIEM emailed each High or Critical alert to a shared mailbox. People needed those alerts as rows in an Excel workbook, one table per unit, so each unit could work its own list. A flow that gets this wrong either loses an alert or writes it twice. Each unit also had to answer for its alerts, and someone had to see who had answered and whether the flows themselves were still running.

**What was built.** Nine flows, written as Python that produces the flow definitions:

- **Alert intake** runs for every new email. It reads the results table in the email, keeps the High and Critical lines, and adds one row per alert to the right table.
- **Backlog check** runs every two hours. It reads the mailbox again, works out the rows the same way, and adds any row that is missing. It covers an intake run that failed or never started.
- **Daily report** runs every morning. It emails each unit its alerts of the last 24 hours and adds each alert to that unit's answer list in SharePoint, where a person answers it. Who gets each email comes from a recipients list.
- **Answers summary** runs every morning. It emails the team that owns the alerts how many each unit has answered and where the oldest open one is.
- **Weekly report** runs every Saturday evening. It counts the week's alerts by rule and by answer. Each unit gets its own rules, and the owning team gets every unit's, to find rules that are mostly false positives and need tuning.
- **Shift email** runs at 13:30 and 21:30. It sends the team on shift every alert that is new since the last shift email, from every unit. It is sent even when nothing is new.
- **Integrity audit** runs every morning before the reports. It reads every table and answer list and counts duplicates, rows nobody could read, rows with no rule, and times that are not times. It emails only when it finds something.
- **Health check** runs every morning. Each scheduled flow writes one row about its last run in a flow health list. The health check reads those rows and sends one email that says whether every flow ran on time and how it ended.
- **List setup** is run by hand. It makes every SharePoint list the flows use if it is missing, makes each one private, and gives each unit's people on the recipients list access to that unit's answer list and nobody else's. People taken off the recipients list lose access. Running it again changes nothing that is already right.

The problem messages (backlog check, integrity audit, health check) are posted to a Teams channel when the mail connector cannot send them.

Around them is the tooling that made the flows safe to change: an offline evaluator for the expression language, an engine that runs a definition against a fake mailbox, a fake workbook and fake SharePoint lists, and static checks for mistakes the platform refuses or fails on.

**The result.** In this repository: 9 flow definitions with 279 actions, 35 unit tests, and 117 scenario checks, all passing. A change is built and proven on a laptop in under a minute, with no access to a mailbox, a workbook or a SharePoint site.

## Status

Working in simulation. The definitions here are a reduced version made for this repository. They pass every check in the offline engine, but this reduced version has not been imported into a live environment. The full version it is based on is in daily use.

## The initial ask

An existing flow copied alert emails from a shared mailbox into a workbook, and it put every unit's alerts on the same sheet. The ask was a flow that puts each alert on its own unit's sheet, one row per alert, and that could be shown to work before anyone imported it.

## Tools used

- Python 3 (standard library only)
- Power Automate cloud flows, written as workflow definition JSON
- The workflow expression language of Power Automate and Logic Apps
- Excel Online (Business) connector, for the workbook tables
- Office 365 Outlook connector, for the shared mailbox and the emails the flows send
- SharePoint connector, for the recipients list, the answer lists and the flow health list
- SharePoint REST calls through the connector, for making lists and setting who can open them
- Microsoft Teams connector, for problem messages when email is down
- `unittest`, for the tests
- A SIEM as the source of the alert emails (not part of this repository)

## Process flow

```mermaid
flowchart TD
    A[SIEM sends an alert email] --> B[Shared mailbox]
    B --> C[Alert intake: one run per email]
    C --> D{Does the email name a unit?}
    D -- No --> E[Leave it alone]
    D -- Yes --> F[Read the results table]
    F --> G{Any line that can be read?}
    G -- No --> H[One PARSE CHECK row]
    G -- Yes --> I[Keep High and Critical lines]
    I --> J[Drop alerts already in the table]
    H --> J
    J --> K[(Workbook: one table per unit)]
    B --> L[Backlog check: every 2 hours]
    L --> M[Read the last hours of the mailbox, page by page]
    M --> N[Add only the rows a table is missing]
    N --> K
    K --> R[Daily report: every morning]
    LS[List setup: run by hand] --> Q
    LS --> T
    LS --> X
    Q --> LS
    Q[(Recipients list)] --> R
    R --> S[One email per unit with its alerts]
    R --> T[(Answer list per unit)]
    S --> U[People answer each alert in the list]
    U --> T
    T --> V[Answers summary: every morning]
    V --> W[Email: answered and open per unit]
    T --> WR[Weekly report: Saturday evening]
    WR --> WE[Emails: alerts by rule and answer, per unit and for all units]
    K --> SH[Shift email: 13:30 and 21:30]
    SH --> SE[Email: alerts new since the last shift email]
    K --> IA[Integrity audit: every morning]
    T --> IA
    IA --> IE[Email only when duplicates or unreadable rows are found]
    L --> X[(Flow health list)]
    R --> X
    V --> X
    WR --> X
    SH --> X
    IA --> X
    X --> Y[Health check: every morning]
    Y --> Z[Email: OK, PROBLEM, LATE or NOT RUN per flow]
    Z -. email cannot be sent .-> TM[Post to a Teams channel]
    IE -. email cannot be sent .-> TM
```

## Steps taken

1. **Write the flows as code.** `build_flows.py` produces the definitions from a config file. A flow with dozens of steps is hard to review in a designer. As code, alert intake and the backlog check share one set of parsing steps, and a change shows up in a diff.
2. **Read the email with expressions only.** The expression language has no HTML parser and no regular expressions. `flowkit/expressions.py` finds the results table, splits it into rows and cells, and finds each column by its header name, so a new column or a new order does not break it.
3. **Make every expression safe.** `if()` may evaluate both branches, and there is no try and catch. Each expression is written so it cannot fail: indexes are clamped, texts are padded before a substring, and missing values become empty text.
4. **Build an offline evaluator.** `flowkit/wdl.py` evaluates the expressions on a laptop and raises an error where the real engine would. This was the fastest way to find a bad expression before a real run did.
5. **Run whole flows offline.** `flowkit/engine.py` walks a definition the way the platform does: run-after statuses, skipped steps, loops, and how a failure rolls up to the run. It uses a fake mailbox and a fake workbook that behave like the connectors, including paging and date formats.
6. **Decide what makes two rows the same alert.** The key is the alerting tool's own event id when the email has one. Otherwise it is the rule and the alert time to the second. Alert intake and the backlog check use the same key, so neither writes an alert the other already wrote.
7. **Never drop an alert email silently.** An email that names a unit but has no line that can be read gets one row marked PARSE CHECK, so a person opens the email.
8. **Add a second flow as a safety net.** A flow that runs per email cannot notice an email it never ran for. The backlog check reads the mailbox on a schedule and adds what is missing. It only reads emails older than 30 minutes, because a younger email still belongs to its own intake run.
9. **Report by email, answer in a list.** An email is where people see their alerts. A list is where an answer can be recorded once and counted. The daily report does both: one email per unit, and one list item per alert, matched by the same alert key so a rerun adds nothing twice.
10. **Keep who gets what in a list.** Recipients are rows in a SharePoint list, not text inside a flow. Changing who gets a report is a list edit. A unit with nobody on the list is reported as a problem, not skipped quietly.
11. **Count answers by rule once a week.** A daily count shows who is behind. A weekly count by rule shows which rules waste people's time. The weekly report groups the answer items by rule and counts each answer, which is what a person tuning the rules needs.
12. **Send the shift email even when it is empty.** The team on shift is told what is new twice a day. An empty email still goes out, so a missing email means the flow has a problem, not that the day was quiet.
13. **Make every scheduled flow report on itself.** The last steps of each scheduled flow write one row to a flow health list: when it ran, how it ended, and what it did. Those steps run whatever happened before them.
14. **Check the flows from outside.** A flow that stopped running cannot report that it stopped. The health check compares each flow's row with how recent it should be, so a missing or old row shows as NOT RUN or LATE.
15. **Audit the data, not only the runs.** A flow can succeed and still leave a duplicate row behind. The integrity audit reads what is actually in the tables and lists each morning and counts what should never be there. It stays silent on a clean day.
16. **Give problem messages a second way out.** The flows report problems by email. In a mail outage that is the one thing they cannot do. Each problem email has a step that runs only when the send fails and posts the same message to a Teams channel.
17. **Set up the lists with a flow, not by hand.** Five lists with the right columns and the right people on each is easy to get wrong by hand, and it has to be redone whenever people change. The setup flow reads the recipients list and makes the permissions match it, so the same list decides who gets a report and who can open the answers.
18. **Make setup safe to run again.** Every step first looks at what is there. A list that exists is not made again, a private list is not made private again, and a person who already has access is not added again.
19. **Check what the platform checks.** `flowkit/lint.py` and `flowkit/runafter_check.py` catch mistakes that pass an import and fail later, or that the platform refuses when the flow is saved.

## Problems found and how they were fixed

| Problem | Fix |
|---|---|
| `substring()` fails when the start is not inside the text, even for an empty text. A flow built without knowing this failed on every email. | The evaluator enforces the same rule, so the tests fail first. Texts are padded before a substring. |
| The alerting tool writes times like `Mon Mar 02 09:14:07 2026`. A spreadsheet stores that as text, and it cannot be sorted or filtered as a date. | `alert_time()` rewrites it as `2026-03-02 09:14:07`. A time that cannot be read falls back to the time the email arrived. |
| Date cells come back from the workbook as serial numbers, so a row just written did not match itself. | List rows asks for ISO 8601 dates, and `sheet_time()` turns them back into the written form before comparing. |
| List rows returns only the first 256 rows unless pagination is on. Duplicate checks then miss everything after row 256. | Pagination is set on every List rows step. The lint and the engine both refuse a List rows without it. |
| A variable cannot be set from its own value. The platform refuses the flow when it is saved. | Joined values go through a Compose step first. The lint flags a variable set from itself. |
| A step may only read steps that run before it on its run-after path. The platform refuses the import otherwise. | `runafter_check.py` applies the same rule to every reference. |
| The same event can be listed twice in one email, or sent in two emails. | Rows are compared by key against the table and against earlier lines of the same email. |
| A table typed into a spreadsheet step is looked up when the flow is saved, and the import fails if it is not there yet. | The table is always an expression that reads the unit's settings. The lint flags a typed-in table. |
| An intake run can fail when the workbook is busy, and that alert was then missing. | Spreadsheet steps retry, and the backlog check adds the row on its next run. |
| A run whose failure was handled by later steps ends as Succeeded. Once the health steps ran after a failed step, a failed report looked fine in the run history. | After the health row is written, the flow checks the main step's status and ends the run as Failed when it did not succeed. |
| A flow that is switched off or stuck sends no error. Nobody would know. | The health check judges each flow by the age of its row, so silence shows up as LATE or NOT RUN. |
| Problem emails went through the same mail connector as everything else, so a mail outage also silenced the alerts about it. | A Teams post runs after each problem email, only when the send failed or timed out. The run still ends Failed, so the outage is visible in the run history too. |
| A run can succeed and still leave a duplicate row behind, and nothing reported it. | The integrity audit counts them from the tables and lists themselves and emails the counts per unit. |
| One unit's people could open another unit's answers, because a new list takes its permissions from the site. | The setup flow gives each list its own permissions, then gives access person by person from the recipients list. |
| A list that is not there and a site that cannot be reached both show up as a failed call. Making a list on top of the second would hide a real problem. | Only a 404 answer counts as missing. Any other failure is reported and that list is left alone. |
| Alert text can contain `&`, `<` and `>`, which breaks or changes an HTML email. | `encode()` makes text safe before it goes into an email body. The scenario checks an alert with `&` in it. |

## Screenshots

**1. Checks.** The flows built, static checks clean, every scenario passed.

![Flow checks](screenshots/1_checks.png)

**2. A sample day.** Eight made-up emails through alert intake, and the workbook tables afterwards.

![A sample day](screenshots/2_sample_day.png)

**3. List setup, daily report, answer lists and answers summary.** The email one unit gets, the recipients list, two answer lists after people answered, the summary email, and the setup flow's result email.

![List setup, daily report, answer lists and answers summary](screenshots/3_lists_report_and_answers.png)

**4. Weekly report, shift email, integrity audit and health check.** The weekly and shift emails, the audit email after four problems were planted, and the health check posted to Teams during a mail outage.

![Weekly report, shift email, integrity audit and health check](screenshots/4_weekly_shift_audit_and_health.png)

This is a cleaned demonstration version of the project. Employer and customer names have been removed. All data, names, IP addresses, and threat information shown here are randomly generated. Nothing in this repository comes from a real organization, environment, or intelligence source.

## How to run it with the sample data

You need Python 3. It was tested with Python 3.14. There is nothing to install.

```
python build_flows.py                      # writes one definition per flow to build/
python -m flowkit.lint                     # static checks
python flowkit/runafter_check.py           # reference check
python -m unittest discover -s tests -t .  # 35 tests
python scenarios.py                        # every scenario, check by check
python demo.py                             # all of the above, plus the pages in demo_output/
```

The sample settings are in `sample_data/config.sample.json` and the made-up emails are in `sample_data/emails.py`.

To build with your own settings, copy `config.example.json` to `config.json`, fill it in, and run `python build_flows.py config.json`. `config.json` is in `.gitignore`.

## Files

| Path | What it is |
|---|---|
| `build_flows.py` | Builds the nine flow definitions from a config file. |
| `flowkit/expressions.py` | The expressions that read an alert email. |
| `flowkit/actions.py` | Helpers that write action JSON. |
| `flowkit/wdl.py` | Offline evaluator for the expression language. |
| `flowkit/engine.py` | Runs a definition against a fake mailbox, workbook, SharePoint lists and Teams channel. |
| `flowkit/lint.py`, `flowkit/runafter_check.py` | Static checks. |
| `scenarios.py`, `tests/` | Scenarios and unit tests. |
| `sample_data/` | Sample config and made-up emails. |
| `demo.py` | Runs everything and writes the result pages. |

## Limits and what could come next

- **Not imported.** The reduced flows here were only run in the offline engine. The engine follows the platform's documented behavior, but only a real run proves a flow.
- **No import package.** The step that wraps a definition into an import package is left out, because it was made from an export of a real environment. The definitions are plain JSON.
- **Setup covers lists and access only.** It does not make views, formatting or the workbook, and it gives one permission level to everyone it adds. Site owners keep their access through the site; the fake site does not model that.
- **A report run twice sends its emails twice.** The answer items are not added twice, but the emails are.
- **Reports run every day.** There is no weekend or holiday handling.
- **One table layout.** The email must have a results table with a header row. Other layouts get a PARSE CHECK row.
- **Long emails.** Only the first 100,000 characters of an email are read. Lines after that are not seen.
- **First unit wins.** An email that names two units goes to the first one in the config.
- **A slow run can still write a duplicate.** Alert intake reads the table and then adds its rows. If a run stalls between those two steps for longer than the backlog check's 30 minutes, both can add the same alert. A next step is to read the table again just before adding when a run has taken too long.
- **Time zones.** The evaluator knows UTC and four US time zones.
- **The audit finds, it does not fix.** It counts problems per unit and leaves the fixing to a person.
- **Teams is only a fallback.** A post is made only when an email send fails. The report emails to the units have no fallback.
- **Grouping is simple.** The weekly report groups by rule ID only. A row with no rule ID, such as a PARSE CHECK row, shows as a blank rule.
- **Next:** a dry-run mode for the setup flow that reports what it would change without changing it.

## License

MIT. See [LICENSE](LICENSE).
