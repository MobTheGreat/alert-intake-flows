"""Runs a flow definition offline: walks the real action JSON against a fake mailbox, a fake workbook and fake
SharePoint lists.

The run follows the rules of the real engine that matter for these flows:
  * an action runs only when every action in its runAfter ended with one of the statuses listed there, else it is
    Skipped;
  * a failing expression fails its action, and the run goes on with whatever is allowed to run after a failure;
  * a scope's status (and the run's) comes from its last actions, where a Skipped last action takes the status of
    what it was waiting for;
  * Terminate ends the run with its own status.
"""
import copy
import datetime as dt
import re
import urllib.parse

from flowkit import wdl
from flowkit.wdl import WDLError, ev_value


class Terminated(Exception):
    def __init__(self, status, message=""):
        self.status, self.message = status, message


class ActionFailed(Exception):
    pass


# ------------------------------------------------------------------------------ fakes
_TS = re.compile(r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)$")


def _serial(v):
    """A date as the spreadsheet stores it: days since 1899-12-30."""
    d = dt.datetime.strptime(v, "%Y-%m-%d %H:%M:%S") - dt.datetime(1899, 12, 30)
    return f"{d.days + d.seconds / 86400:.10f}".rstrip("0").rstrip(".")


class FakeWorkbook:
    """The spreadsheet connector as documented: date cells come back as ISO 8601 text when the action asks for it,
    else as serial numbers; a table that does not exist fails with 404; a cell holds at most 32,767 characters.
    fail_adds: how many 'Add a row' calls fail first (the workbook is busy), to test what happens then."""
    DATE_COLUMNS = ("Email Received", "Alert Time")

    def __init__(self, tables, fail_adds=0):
        self.tables = {t: [] for t in tables}
        self.fail_adds = fail_adds
        self.adds = self.lists = 0

    def list_rows(self, table, iso=False):
        self.lists += 1
        if table not in self.tables:
            raise ActionFailed(f"404 NotFound: table '{table}' does not exist")
        rows = copy.deepcopy(self.tables[table])
        for r in rows:
            for c in self.DATE_COLUMNS:
                m = _TS.match(str(r.get(c, "")))
                if m:
                    r[c] = f"{m.group(1)}T{m.group(2)}.000Z" if iso else _serial(r[c])
        return {"value": rows}

    def add_row(self, table, row):
        if self.fail_adds > 0:
            self.fail_adds -= 1
            raise ActionFailed("429 TooManyRequests: the workbook is busy")
        if table not in self.tables:
            raise ActionFailed(f"404 NotFound: table '{table}' does not exist")
        long_ = [c for c, v in row.items() if isinstance(v, str) and len(v) > 32767]
        if long_:
            raise ActionFailed(f"400 BadRequest: the value for {long_[0]} is longer than a cell can hold")
        self.adds += 1
        self.tables[table].append(row)


class FakeSharePoint:
    """Lists on one site, as the list connector reads and writes them: Get items with an OData $filter (eq, ne, ge,
    lt joined by 'and') and $top, Create item, and Update item by ID. A list that does not exist fails with 404.
    Each list also knows whether it is private (its own permissions) and who was given access."""
    _CLAUSE = re.compile(r"^(\w+) (eq|ne|ge|lt) '(.*)'$")
    _OPS = {"eq": lambda a, b: a == b, "ne": lambda a, b: a != b, "ge": lambda a, b: a >= b, "lt": lambda a, b: a < b}

    def __init__(self, lists):
        self.lists = {name: [] for name in lists}
        self.meta = {name: {"fields": ["Title"], "private": False, "access": {}} for name in lists}
        self.users = {}       # email -> the site's id for that person
        self.next_id = 1

    def _list(self, name):
        if name not in self.lists:
            raise ActionFailed(f"404 NotFound: list '{name}' does not exist")
        return self.lists[name]

    def seed(self, name, items):
        for it in items:
            self.post(name, it)

    def get(self, name, flt="", top=100):
        clauses = []
        for part in [p for p in (flt or "").split(" and ") if p.strip()]:
            m = self._CLAUSE.match(part.strip())
            if not m:
                raise ActionFailed(f"400 BadRequest: the filter '{part}' is not valid")
            clauses.append(m.groups())
        keep = [it for it in self._list(name)
                if all(self._OPS[op](str(it.get(f, "")), v.replace("''", "'")) for f, op, v in clauses)]
        return {"value": copy.deepcopy(keep[:int(top)])}

    def post(self, name, item):
        new = {"ID": self.next_id, **item}
        self.next_id += 1
        self._list(name).append(new)
        return copy.deepcopy(new)

    def patch(self, name, item_id, item):
        for it in self._list(name):
            if it["ID"] == item_id:
                it.update(item)
                return copy.deepcopy(it)
        raise ActionFailed(f"404 NotFound: item {item_id} is not in '{name}'")


    # ---- the site's REST interface, for what the list actions cannot do: making lists and setting who can open them
    _TITLE = r"_api/web/lists/getbytitle\('((?:[^']|'')*)'\)"

    def http(self, method, uri, body=None):
        """'Send an HTTP request to SharePoint': the calls the setup flow makes. Anything else is refused."""
        m = re.fullmatch(self._TITLE + r"(.*)", uri)
        if method == "POST" and uri == "_api/web/lists":
            title = body["Title"]
            if title in self.lists:
                raise ActionFailed(f"400 BadRequest: a list named '{title}' already exists")
            self.lists[title] = []
            self.meta[title] = {"fields": ["Title"], "private": False, "access": {}}
            return {"Title": title, "HasUniqueRoleAssignments": False}
        if method == "POST" and uri == "_api/web/ensureuser":
            email = body["logonName"].lower()
            if email not in self.users:
                self.users[email] = 10 + len(self.users)
            return {"Id": self.users[email], "Email": email}
        if not m:
            raise ActionFailed(f"400 BadRequest: {method} {uri[:60]}")
        title, rest = m.group(1).replace("''", "'"), m.group(2)
        if title not in self.lists:
            raise ActionFailed(f"404 NotFound: list '{title}' does not exist")
        meta = self.meta[title]
        if method == "GET" and rest.startswith("?"):
            return {"Title": title, "HasUniqueRoleAssignments": meta["private"]}
        if method == "POST" and rest == "/fields":
            meta["fields"].append(body["Title"])
            return {"Title": body["Title"]}
        if method == "POST" and rest.startswith("/breakroleinheritance("):
            meta["private"] = True
            return {}
        if method == "GET" and rest.startswith("/roleassignments?"):
            return {"value": [{"PrincipalId": pid, "Member": {"Id": pid, "Email": email}}
                              for email, pid in sorted(meta["access"].items())]}
        grant = re.fullmatch(r"/roleassignments/(add|remove)roleassignment\(principalid=(\d+),roledefid=(\d+)\)", rest)
        if method == "POST" and grant:
            if not meta["private"]:
                raise ActionFailed("403 Forbidden: the list inherits its permissions from the site")
            pid = int(grant.group(2))
            email = next((e for e, i in self.users.items() if i == pid), None)
            if email is None:
                raise ActionFailed(f"404 NotFound: no user with id {pid}")
            if grant.group(1) == "add":
                meta["access"][email] = pid
            else:
                meta["access"].pop(email, None)
            return {}
        raise ActionFailed(f"400 BadRequest: {method} {uri[:60]}")


class FakeMailbox:
    """A mail API that lists messages the usual way: $filter on receivedDateTime (ge / lt), oldest first, $top items
    a page, and a next link while more items match. fail=True: every call is refused."""
    def __init__(self, messages, fail=False):
        self.messages = sorted(messages, key=lambda m: (wdl.parse_ts(m["receivedDateTime"]), m["id"]))
        self.fail, self.calls = fail, 0

    def get(self, uri):
        self.calls += 1
        if self.fail:
            raise ActionFailed("503 ServiceUnavailable")
        path, q = uri.split("?", 1)
        q = urllib.parse.unquote(q)
        if not path.endswith("/mailFolders/inbox/messages") or "$orderby=receivedDateTime asc" not in q:
            raise ActionFailed(f"400 BadRequest: {uri[:80]}")
        top = int(re.search(r"\$top=(\d+)", q).group(1))
        skip = int((re.search(r"\$skip=(\d+)", q) or [0, 0])[1])
        ops = {"ge": lambda x, v: x >= v, "lt": lambda x, v: x < v}
        clauses = re.findall(r"receivedDateTime (ge|lt) ([^\s&]+)", q)
        match = [m for m in self.messages
                 if all(ops[c](wdl.parse_ts(m["receivedDateTime"]), wdl.parse_ts(v)) for c, v in clauses)]
        page = match[skip:skip + top]
        body = {"value": copy.deepcopy(page)}
        if len(match) > skip + len(page):
            body["@odata.nextLink"] = re.sub(r"&\$skip=\d+", "", uri) + f"&$skip={skip + len(page)}"
        return body


# ------------------------------------------------------------------------------ the executor
def ordered(actions):
    """The actions of one scope in an order that respects runAfter."""
    done, out = set(), []
    while len(out) < len(actions):
        progressed = False
        for name, a in actions.items():
            if name not in done and all(d in done for d in a.get("runAfter", {})):
                done.add(name)
                out.append(name)
                progressed = True
        if not progressed:
            raise ValueError(f"unsatisfiable runAfter among {set(actions) - done}")
    return out


def rollup(actions, status):
    """A scope's status, from its LAST actions (nothing runs after them). A Skipped last action takes the status of
    what it was waiting for, so a failure that a later action ran past leaves the scope Succeeded."""
    has_next = {d for a in actions.values() for d in a.get("runAfter", {})}

    def eff(n):
        if status[n] != "Skipped":
            return status[n]
        return "Failed" if any(eff(d) in ("Failed", "TimedOut") for d in actions[n].get("runAfter", {})) else "Succeeded"
    return "Failed" if any(eff(n) in ("Failed", "TimedOut") for n in actions if n not in has_next) else "Succeeded"


def run_scope(actions, ctx):
    status = {}
    for name in ordered(actions):
        a = actions[name]
        err = None
        if not all(status[d] in allowed for d, allowed in a.get("runAfter", {}).items()):
            status[name] = "Skipped"
        else:
            ctx["ran"][name] = ctx["ran"].get(name, 0) + 1
            try:
                status[name] = run_action(name, a, ctx)
            except (ActionFailed, WDLError) as e:
                status[name] = "Failed"
                ctx["errors"].append(f"{name}: {e}")
                err = {"code": "InvalidTemplate" if isinstance(e, WDLError) else "ActionFailed", "message": str(e)}
                ctx["outputs"].pop(name, None)
                ctx["body"][name] = {"error": {"message": str(e)}}
        if a["type"] == "Compose":   # actions('X').outputs of a Compose is its value
            outs = ctx["outputs"].get(name) if status[name] == "Succeeded" else None
        else:
            outs = {"body": ctx["body"].get(name)} if status[name] != "Skipped" else None
            if err and err["message"][:3].isdigit():     # a refused call keeps its status code, as in a real run
                outs["statusCode"] = int(err["message"][:3])
        ctx["actions"][name] = {"name": name, "status": status[name], "outputs": outs, **({"error": err} if err else {})}
    return rollup(actions, status)


def if_true(action, ctx):
    (clause,) = action["expression"]["and"]
    return ev_value(clause["equals"][0], ctx) is clause["equals"][1]


def run_action(name, a, ctx):
    t = a["type"]
    if t == "InitializeVariable":
        v = a["inputs"]["variables"][0]
        ctx["variables"][v["name"]] = copy.deepcopy(ev_value(v["value"], ctx))
    elif t == "SetVariable":
        ctx["variables"][a["inputs"]["name"]] = ev_value(a["inputs"]["value"], ctx)
    elif t == "AppendToArrayVariable":
        ctx["variables"][a["inputs"]["name"]].append(ev_value(a["inputs"]["value"], ctx))
    elif t == "IncrementVariable":
        ctx["variables"][a["inputs"]["name"]] += ev_value(a["inputs"]["value"], ctx)
    elif t == "Compose":
        ctx["outputs"][name] = ev_value(a["inputs"], ctx)
    elif t == "Query":
        q = a["inputs"]
        ctx["body"][name] = [it for it in ev_value(q["from"], ctx) if ev_value(q["where"], dict(ctx, item=it))]
    elif t == "Select":
        s = a["inputs"]
        ctx["body"][name] = [ev_value(s["select"], dict(ctx, item=it)) for it in ev_value(s["from"], ctx)]
    elif t == "OpenApiConnection":
        p = {k: ev_value(v, ctx) for k, v in a["inputs"]["parameters"].items()}
        opid = a["inputs"]["host"]["operationId"]
        if "sharepointonline" in a["inputs"]["host"]["apiId"]:
            sp = ctx["sharepoint"]
            if sp is None:
                raise ActionFailed("404 NotFound: the site was not found")
            if opid == "GetItems":
                ctx["body"][name] = sp.get(p["table"], p.get("$filter", ""), p.get("$top", 100))
            elif opid == "PostItem":
                ctx["body"][name] = sp.post(p["table"], dict(p["item"]))
            elif opid == "PatchItem":
                ctx["body"][name] = sp.patch(p["table"], p["id"], dict(p["item"]))
            elif opid == "HttpRequest":
                ctx["body"][name] = sp.http(p["parameters/method"], p["parameters/uri"], p.get("parameters/body"))
            else:
                raise NotImplementedError(opid)
        elif opid == "GetItems":
            if a.get("runtimeConfiguration", {}).get("paginationPolicy", {}).get("minimumItemCount", 0) < 5000:
                raise ActionFailed("List rows without pagination returns only the first 256 rows")
            ctx["body"][name] = ctx["workbook"].list_rows(p["table"], iso=p.get("dateTimeFormat") == "ISO 8601")
        elif opid == "AddRowV2":
            ctx["workbook"].add_row(p["table"], dict(p["item"]))
        elif opid == "HttpRequest":
            ctx["body"][name] = ctx["mailbox"].get(p["Uri"])
        elif opid == "SendEmailV2":
            if ctx["mail_down"]:
                raise ActionFailed("503 ServiceUnavailable: the mail service did not answer")
            ctx["sent"].append({k.split("/")[1]: v for k, v in p.items()})
        elif opid == "PostMessageToConversation":
            ctx["posted"].append({"team": p["body/recipient/groupId"], "channel": p["body/recipient/channelId"],
                                  "message": p["body/messageBody"]})
        else:
            raise NotImplementedError(opid)
    elif t == "If":
        return run_scope(a["actions"] if if_true(a, ctx) else a.get("else", {}).get("actions", {}), ctx)
    elif t == "Foreach":
        result, saved = "Succeeded", ctx.get("item")
        for it in ev_value(a["foreach"], ctx):
            ctx["item"] = it
            ctx["items"][name] = it
            if run_scope(a["actions"], ctx) == "Failed":
                result = "Failed"
        ctx["item"] = saved
        return result
    elif t == "Until":
        result = "Succeeded"
        for _ in range(a["limit"]["count"]):
            result = run_scope(a["actions"], ctx)
            if ev_value(a["expression"], ctx):
                break
        return result
    elif t == "Terminate":
        err = a["inputs"].get("runError", {})
        raise Terminated(a["inputs"]["runStatus"], ev_value(err.get("message", ""), ctx))
    else:
        raise NotImplementedError(t)
    return "Succeeded"


def run_flow(definition, workbook, trigger=None, mailbox=None, sharepoint=None, now="2026-03-02T12:00:00Z",
             mail_down=False):
    """One run. Returns a dict: status, message, result (the flow's Result step), errors, sent emails, Teams posts
    and how many actions ran. mail_down=True: every email send fails, as in a mail outage."""
    ctx = {"trigger": {"body": trigger or {}}, "variables": {}, "body": {}, "outputs": {}, "item": None, "items": {},
           "errors": [], "actions": {}, "ran": {}, "sent": [], "posted": [], "mail_down": mail_down, "workbook": workbook, "mailbox": mailbox, "sharepoint": sharepoint,
           "now": now}
    try:
        status, message = run_scope(definition["actions"], ctx), ""
    except Terminated as e:
        status, message = e.status, e.message
    return {"status": status, "message": message, "result": ctx["outputs"].get("Result"), "errors": ctx["errors"],
            "sent": ctx["sent"], "posted": ctx["posted"], "actions_run": sum(ctx["ran"].values())}
