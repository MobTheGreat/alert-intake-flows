"""Small evaluator for the workflow expression language of Power Automate and
Logic Apps, for offline tests.

It covers the functions the flows in this repository use. `if()` is evaluated
EAGERLY here on purpose: every branch must be safe to evaluate, whatever the
real engine does. Limits the real engine enforces (substring bounds, the
131,072 character cap on concat() and string(), createArray() needing an
argument) raise WDLError here, so a test fails where a real run would.
"""
import datetime as dt
import re
import urllib.parse


class WDLError(Exception):
    pass


def _json_or_fail(s):
    try:
        return __import__("json").loads(s)
    except ValueError as e:
        raise WDLError(f"json(): not JSON ({e})")



_NET_WS = set('\t\n\x0b\x0c\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000')


def net_trim(s):
    if s is None:
        raise WDLError("trim(): argument is null")
    i, j = 0, len(s)
    while i < j and s[i] in _NET_WS: i += 1
    while j > i and s[j-1] in _NET_WS: j -= 1
    return s[i:j]


class Parser:
    def __init__(self, s):
        self.s = s[1:] if s.startswith("@") else s
        self.i = 0
    def ws(self):
        while self.i < len(self.s) and self.s[self.i].isspace(): self.i += 1
    def peek(self, k=0):
        return self.s[self.i+k] if self.i+k < len(self.s) else ""
    def expect(self, ch):
        self.ws()
        if self.peek() != ch: raise SyntaxError(f"expected {ch!r} at {self.i}: {self.s[self.i:self.i+30]!r}")
        self.i += 1
    def parse(self):
        e = self.expr(); self.ws()
        if self.i != len(self.s): raise SyntaxError(f"trailing input at {self.i}")
        return e
    def string(self):
        self.i += 1; buf = []
        while True:
            c = self.s[self.i]
            if c == "'":
                if self.peek(1) == "'": buf.append("'"); self.i += 2; continue
                self.i += 1; return "".join(buf)
            buf.append(c); self.i += 1
    def expr(self):
        self.ws(); c = self.peek()
        if c == "'":
            node = ("str", self.string())
        elif c.isdigit() or c == "-":
            m = re.match(r"-?\d+", self.s[self.i:]); self.i += len(m.group()); node = ("num", int(m.group()))
        else:
            m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", self.s[self.i:])
            if not m: raise SyntaxError(f"bad token at {self.i}: {self.s[self.i:self.i+20]!r}")
            name = m.group(); self.i += len(name); self.expect("(")
            args = []; self.ws()
            if self.peek() != ")":
                args.append(self.expr()); self.ws()
                while self.peek() == ",":
                    self.i += 1; args.append(self.expr()); self.ws()
            self.expect(")"); node = ("call", name, args)
        while True:
            self.ws()
            if self.peek() == "?" and self.peek(1) == "[":
                self.i += 2; idx = self.expr(); self.expect("]"); node = ("idx", node, idx, True)
            elif self.peek() == "[":
                self.i += 1; idx = self.expr(); self.expect("]"); node = ("idx", node, idx, False)
            else:
                return node


def _need_str(fn, v):
    if not isinstance(v, str):
        raise WDLError(f"{fn}(): expected string, got {type(v).__name__}")
    return v


def f_substring(text, start, length=None):
    _need_str("substring", text)
    # the real engine: startIndex must be >= 0 and LESS than the length, so substring('',0,0) and substring('ab',2)
    # both fail
    if start < 0 or start >= len(text):
        raise WDLError(f"substring(): startIndex {start} must be less than the length {len(text)}")
    if length is None:
        return text[start:]
    if length < 0 or start + length > len(text):
        raise WDLError("substring(): start+length exceeds string")
    return text[start:start + length]


def f_first(c):
    if c is None:
        raise WDLError("first(): null")
    return c[0] if len(c) else None


def f_last(c):
    if c is None:
        raise WDLError("last(): null")
    return c[-1] if len(c) else None


def f_skip(c, n):
    if not isinstance(c, list):
        raise WDLError("skip(): expects an array")
    return c[n:]


def f_split(text, delim):
    _need_str("split", text)
    return [text] if delim == "" else text.split(delim)


def _nth_sunday(year, month, n):
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(6 - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


# Windows time zone ids the evaluator knows: standard offset from UTC in hours, and whether US daylight saving applies
ZONES = {"UTC": (0, False), "Eastern Standard Time": (-5, True), "Central Standard Time": (-6, True),
         "Mountain Standard Time": (-7, True), "Pacific Standard Time": (-8, True)}


def f_convert_tz(ts, src, dst, fmt):
    """convertTimeZone() from UTC to one of ZONES. US daylight saving runs from the 2nd Sunday of March, 02:00 local
    standard time, to the 1st Sunday of November, 02:00 local daylight time."""
    if src != "UTC" or dst not in ZONES:
        raise WDLError(f"convertTimeZone({src!r}, {dst!r}) is not simulated")
    offset, dst_rule = ZONES[dst]
    u = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).replace(tzinfo=None)
    d = u + dt.timedelta(hours=offset)
    if dst_rule:
        start = dt.datetime.combine(_nth_sunday(u.year, 3, 2), dt.time(2)) - dt.timedelta(hours=offset)
        end = dt.datetime.combine(_nth_sunday(u.year, 11, 1), dt.time(2)) - dt.timedelta(hours=offset + 1)
        if start <= u < end:
            d += dt.timedelta(hours=1)
    for a, b in [("yyyy", "%Y"), ("MM", "%m"), ("dd", "%d"), ("HH", "%H"), ("mm", "%M"), ("ss", "%S")]:
        fmt = fmt.replace(a, b)
    return d.strftime(fmt)


def f_empty(v):
    return v is None or len(v) == 0


def f_format_number(n, fmt, locale="en-US"):
    """formatNumber(): only the thousands-separated whole number ('N0', en-US: 41,550)."""
    if fmt != "N0" or locale.lower() != "en-us" or isinstance(n, bool) or not isinstance(n, (int, float)):
        raise WDLError(f"formatNumber({n!r}, {fmt!r}, {locale!r}) is not simulated")
    return f"{int(round(n)):,}"


FUNCS = {
    "formatNumber": f_format_number,
    "split": f_split, "first": f_first, "last": f_last, "skip": f_skip,
    "trim": lambda s: net_trim(_need_str("trim", s)),
    "toLower": lambda s: _need_str("toLower", s).lower(),
    "toUpper": lambda s: _need_str("toUpper", s).upper(),
    "replace": lambda t, o, n: _need_str("replace", t) if o == "" else _need_str("replace", t).replace(o, n),
    "concat": lambda *a: "".join("" if x is None else str(x) for x in a),
    "substring": f_substring, "length": lambda c: len(c),
    "startsWith": lambda t, s: _need_str("startsWith", t).lower().startswith(s.lower()),
    "endsWith": lambda t, s: _need_str("endsWith", t).lower().endswith(s.lower()),
    "indexOf": lambda t, s: _need_str("indexOf", t).lower().find(s.lower()),
    "lastIndexOf": lambda t, s: _need_str("lastIndexOf", t).lower().rfind(s.lower()),
    "removeProperty": lambda o, k: {kk: v for kk, v in o.items() if kk != k},
    "contains": lambda c, v: v in c, "equals": lambda a, b: a == b, "and": lambda *a: all(a),
    "add": lambda a, b: a + b, "empty": f_empty, "sub": lambda a, b: a - b,
    # .NET integer semantics: both truncate toward zero (div(-1,3) = 0, mod(-1,3) = -1).
    "div": lambda a, b: int(a / b), "mod": lambda a, b: int(__import__("math").fmod(a, b)),
    "greater": lambda a, b: a > b, "not": lambda b: not b, "or": lambda *a: any(a),
    "string": lambda v: v if isinstance(v, str) else (str(v).lower() if isinstance(v, bool) else str(v)),
    "coalesce": lambda *a: next((x for x in a if x is not None), None),
    "decodeUriComponent": urllib.parse.unquote, "convertTimeZone": f_convert_tz,
    "encodeUriComponent": lambda v: urllib.parse.quote(_need_str("encodeUriComponent", v), safe="-_.!~*'()"),
}


# ---- date/time and collection helpers --------------------------------------------------------------
_EPOCH0 = dt.datetime(1, 1, 1)


def parse_ts(ts):
    """WDL timestamps: 'yyyy-MM-dd', 'yyyy-MM-ddTHH:mm:ss[.fffffff][Z]' (naive = UTC)."""
    if not isinstance(ts, str):
        raise WDLError(f"timestamp expected, got {type(ts).__name__}")
    s = ts.strip().replace("Z", "")
    if "." in s:
        head, frac = s.split(".", 1)
        s = head + "." + (frac + "000000")[:6]
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise WDLError(f"not a valid timestamp: {ts!r}")


def net_format(d, fmt):
    """Subset of .NET custom date format strings."""
    if fmt in (None, "o"):
        return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond:06d}0Z"
    if fmt == "s":   # .NET sortable: no fraction, no zone
        return d.strftime("%Y-%m-%dT%H:%M:%S")
    out, i = [], 0
    names = {"ddd": "%a", "dddd": "%A", "MMM": "%b", "MMMM": "%B"}
    while i < len(fmt):
        c = fmt[i]
        if c == "'":
            j = fmt.index("'", i + 1)
            out.append(fmt[i + 1:j]); i = j + 1; continue
        j = i
        while j < len(fmt) and fmt[j] == c:
            j += 1
        tok = fmt[i:j]; i = j
        if c == "y" and len(tok) == 4: out.append(f"{d.year:04d}")
        elif c == "M" and len(tok) <= 2: out.append(f"{d.month:0{len(tok)}d}")
        elif c == "d" and len(tok) <= 2: out.append(f"{d.day:0{len(tok)}d}")
        elif tok in names: out.append(d.strftime(names[tok]))
        elif c == "H" and len(tok) <= 2: out.append(f"{d.hour:0{len(tok)}d}")
        elif c == "m" and len(tok) == 2: out.append(f"{d.minute:02d}")
        elif c == "s" and len(tok) == 2: out.append(f"{d.second:02d}")
        elif c.isalpha(): raise NotImplementedError(f"format token {tok!r}")
        else: out.append(tok)
    return "".join(out)


def f_convert_from_utc(ts, dst, fmt="o"):
    return f_convert_tz(net_format(parse_ts(ts), "o"), "UTC", dst, fmt)


def _num(fn, v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise WDLError(f"{fn}(): expected a number, got {v!r}")
    return v


def f_int(v):
    if isinstance(v, str) and re.fullmatch(r"[+-]?\d+", v.strip()):
        return int(v)
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    raise WDLError(f"int(): cannot convert {v!r}")


def f_minmax(fn, agg):
    def f(*a):
        vals = a[0] if len(a) == 1 and isinstance(a[0], list) else list(a)
        if not vals:
            raise WDLError(f"{fn}(): empty collection")
        return agg(_num(fn, x) for x in vals)
    return f


def _cmp_ok(fn, a, b):
    if isinstance(a, str) != isinstance(b, str):
        raise WDLError(f"{fn}(): cannot compare {type(a).__name__} with {type(b).__name__}")
    return a, b


def f_sort(c, key=None):
    if not isinstance(c, list):
        raise WDLError("sort(): expects an array")
    return sorted(c, key=(lambda x: x[key]) if key else None)


FUNCS.update({
    # documented: count must be a positive integer (<= 100,000); the engine rejects range(x, 0)
    "range": lambda start, count: (list(range(start, start + count)) if 0 < count <= 100000
                                   else (_ for _ in ()).throw(WDLError(f"range(): count {count} must be 1..100000"))),
    "join": lambda c, d: d.join(x if isinstance(x, str) else FUNCS["string"](x) for x in c),
    "sort": f_sort,
    "reverse": lambda c: list(reversed(c)),
    "max": f_minmax("max", max), "min": f_minmax("min", min),
    "mul": lambda a, b: _num("mul", a) * _num("mul", b),
    "int": f_int,
    "addDays": lambda ts, n, fmt="o": net_format(parse_ts(ts) + dt.timedelta(days=n), fmt),
    "addHours": lambda ts, n, fmt="o": net_format(parse_ts(ts) + dt.timedelta(hours=n), fmt),
    "addMinutes": lambda ts, n, fmt="o": net_format(parse_ts(ts) + dt.timedelta(minutes=n), fmt),
    "addSeconds": lambda ts, n, fmt="o": net_format(parse_ts(ts) + dt.timedelta(seconds=n), fmt),
    "formatDateTime": lambda ts, fmt="o": net_format(parse_ts(ts), fmt),
    "convertFromUtc": f_convert_from_utc,
    "ticks": lambda ts: (parse_ts(ts) - _EPOCH0) // dt.timedelta(microseconds=1) * 10,
    "greaterOrEquals": lambda a, b: (lambda x, y: x >= y)(*_cmp_ok("greaterOrEquals", a, b)),
    "less": lambda a, b: (lambda x, y: x < y)(*_cmp_ok("less", a, b)),
    "lessOrEquals": lambda a, b: (lambda x, y: x <= y)(*_cmp_ok("lessOrEquals", a, b)),
    "union": lambda *a: [x for i, x in enumerate([y for c in a for y in c]) if x not in [y for c in a for y in c][:i]],
    "createArray": lambda *a: list(a) if a else (_ for _ in ()).throw(WDLError("createArray(): the live engine requires at least one parameter (use json('[]') for an empty array)")),
    # strict: an array or a text, and never more items than it has
    "take": lambda c, n: (c[:n] if isinstance(c, (list, str)) and 0 <= n <= len(c)
                          else (_ for _ in ()).throw(WDLError(f"take(): count {n} for a {type(c).__name__}"))),
    # a text that is not JSON fails the action (InvalidTemplate), as in the real engine
    "json": lambda s: _json_or_fail(s),
    "setProperty": lambda o, k, v: (dict(o, **{k: v}) if isinstance(o, dict)
                                    else (_ for _ in ()).throw(WDLError("setProperty(): expects an object"))),
    # arrays/objects -> compact JSON text, like the real engine
    "string": lambda v: (v if isinstance(v, str) else str(v).lower() if isinstance(v, bool)
                         else __import__("json").dumps(v, separators=(",", ":")) if isinstance(v, (list, dict))
                         else str(v)),
})


def evaluate(node, ctx):
    k = node[0]
    if k in ("str", "num"):
        return node[1]
    if k == "idx":
        base = evaluate(node[1], ctx)
        key = evaluate(node[2], ctx)
        safe = node[3]
        if base is None:
            if safe:
                return None
            raise WDLError("indexing null")
        if isinstance(base, dict):
            cur = base
            for part in str(key).split("/"):
                if not isinstance(cur, dict) or part not in cur:
                    if safe:
                        return None
                    raise WDLError(f"property {key!r} missing")
                cur = cur[part]
            return cur
        if isinstance(base, list):
            if not isinstance(key, int) or key < 0 or key >= len(base):
                raise WDLError(f"array index {key!r} outside bounds of {len(base)}-item array")
            return base[key]
        raise WDLError("cannot index a " + type(base).__name__)
    name, args = node[1], node[2]
    if name == "item":
        return ctx["item"]
    if name == "items":
        return ctx["items"][evaluate(args[0], ctx)]
    if name == "triggerOutputs":
        return ctx["trigger"]
    if name == "workflow":   # the flow and this run
        return ctx.get("workflow") or WORKFLOW
    if name == "triggerBody":
        return ctx["trigger"]["body"]
    if name == "actions":
        return ctx.get("actions", {}).get(evaluate(args[0], ctx))
    if name == "result":   # the scope's top-level actions as last run: name, status, error
        return ctx.get("results", {}).get(evaluate(args[0], ctx), [])
    if name == "utcNow":      # the simulated clock: ctx['now'], an ISO 8601 UTC text
        return ctx["now"]
    if name in ("outputs", "body", "variables"):
        return ctx[name][evaluate(args[0], ctx)]
    vals = [evaluate(a, ctx) for a in args]  # eager, including if()
    if name == "if":
        return vals[1] if vals[0] else vals[2]
    if name not in FUNCS:
        raise NotImplementedError(name)
    r = FUNCS[name](*vals)
    if name in ("string", "concat") and isinstance(r, str) and len(r) > 131072:   # Power Automate / Logic Apps limit
        raise WDLError(f"{name}() result of {len(r)} characters exceeds 131,072")
    return r


WORKFLOW = {"id": "/workflows/sim", "name": "5f1f5b1e-0000-4000-8000-00000000f10w", "type": "Microsoft.Logic/workflows",
            "tags": {"environmentName": "Default-00000000-0000-0000-0000-000000000000",
                     "flowDisplayName": "(simulated flow)"},
            "run": {"id": "/workflows/sim/runs/08584000000000000000000000000CU00", "name": "08584000000000000000000000000CU00",
                    "type": "Microsoft.Logic/workflows/runs"}}


def ev(expr, ctx):
    return evaluate(Parser(expr).parse(), ctx)


def ev_value(v, ctx):
    """Evaluate a definition value: '@expr', '@{expr}' template, dict, list or literal."""
    if isinstance(v, dict):
        return {k: ev_value(x, ctx) for k, x in v.items()}
    if isinstance(v, list):
        return [ev_value(x, ctx) for x in v]
    if isinstance(v, str) and v.startswith("@") and not v.startswith("@{"):
        return ev(v, ctx)
    if isinstance(v, str) and "@{" in v:
        out, i = [], 0
        while True:
            j = v.find("@{", i)
            if j < 0:
                out.append(v[i:])
                break
            out.append(v[i:j])
            depth, m = 0, j + 1
            while True:  # find the matching brace, skipping quoted strings
                c = v[m]
                if c == "'":
                    m = v.index("'", m + 1)
                    while m + 1 < len(v) and v[m + 1] == "'":
                        m = v.index("'", m + 2)
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        break
                m += 1
            out.append(str(ev(v[j + 2:m], ctx)))
            i = m + 1
        return "".join(out)
    return v
