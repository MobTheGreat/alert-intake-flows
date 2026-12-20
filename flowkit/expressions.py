"""The expressions the flows use to read an alert email, written as Python functions that return expression text.

The expression language has no HTML parser, no regular expressions and no try/catch, and both branches of if() must be
safe to evaluate. So every function here is built to never throw: indexes are clamped with max(), texts are padded
before substring(), and missing values are replaced with '' by coalesce().
"""

COLUMNS = ["Email Received", "Alert Time", "Severity", "Rule ID", "Rule Name", "Description", "Unit", "Sender",
           "Email Subject", "Event ID"]
BODY_CAP = 100000        # characters of an email body the flows read (concat() results are limited to 131,072)
DESCRIPTION_CAP = 2000   # an Excel cell holds at most 32,767 characters; a description never needs that many
PARSE_CHECK = "[PARSE CHECK - open the email] No alert line could be read from this email."

# our key: the header names that can hold it, first found wins (compared in lower case)
RESULT_COLUMNS = {
    "t": ("time", "alert_time", "event_time", "timestamp"),
    "r": ("rule", "rule_name", "alert_name"),
    "d": ("description", "rule_description", "details"),
    "s": ("severity", "urgency", "priority"),
    "ev": ("event_id", "alert_id"),
}
MONTHS = "JanFebMarAprMayJunJulAugSepOctNovDec"
CR, LF, TAB = "decodeUriComponent('%0D')", "decodeUriComponent('%0A')", "decodeUriComponent('%09')"


def lit(s):
    """A Python text as an expression literal (' is written '')."""
    return "'" + s.replace("'", "''") + "'"


def text(x):
    return f"string(coalesce({x},''))"


def capped(x, n=BODY_CAP):
    """At most n characters of x. take() accepts a count up to the length, so the count is clamped."""
    return f"take({text(x)},min(length({text(x)}),{n}))"


def decode(x):
    """HTML entities to characters. The language has no decode function; &amp; goes last on purpose."""
    for enc, dec in [("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&#34;", '"'), ("&#39;", "''"), ("&#x27;", "''"),
                     ("&apos;", "''"), ("&nbsp;", " ")]:
        x = f"replace({x},'{enc}','{dec}')"
    return f"replace({x},'&amp;','&')"


def encode(x):
    """Text made safe to put inside HTML. & goes first on purpose."""
    x = f"replace({text(x)},'&','&amp;')"
    return f"replace(replace({x},'<','&lt;'),'>','&gt;')"


def one_line(x):
    s = text(x)
    for ch in (LF, CR, TAB):
        s = f"replace({s},{ch},' ')"
    return f"trim(replace(replace({s},'  ',' '),'  ',' '))"


def proper(x):
    """'high' -> 'High', '' -> ''. Padded with two spaces because substring() needs startIndex < length; the trim
    takes the padding off again."""
    padded = f"concat({x},'  ')"
    return f"trim(concat(toUpper(substring({padded},0,1)),toLower(substring({padded},1))))"


def severity(x):
    """'critical' or 'high' (also inside a longer value) -> 'Critical' / 'High'; anything else as proper()."""
    s = f"toLower({x})"
    return f"if(contains({s},'critical'),'Critical',if(contains({s},'high'),'High',{proper(x)}))"


def local_time(utc, zone):
    return f"convertTimeZone({utc},'UTC',{lit(zone)},'yyyy-MM-dd HH:mm:ss')"


def alert_time(raw, fallback):
    """The alerting tool writes a time as 'Mon Mar 02 09:14:07 2026', which a spreadsheet stores as text. Rewrite it
    as '2026-03-02 09:14:07' so it is stored as a real date. A value already in that shape is kept. Anything else
    becomes `fallback`. Never throws: the split is padded with ' ~' so indexes [1]..[4] always exist, and both pad2()
    inputs are at least 2 characters long."""
    collapsed = f"replace(replace({raw},'  ',' '),'  ',' ')"
    n = f"length(split({collapsed},' '))"
    parts = f"split(concat({collapsed},' ~ ~ ~ ~ ~'),' ')"
    mon = f"{parts}[1]"
    idx = f"indexOf('{MONTHS}',if(equals(length({mon}),3),{mon},'???'))"
    valid = f"and(equals({n},5),greater({idx},-1),equals(mod({idx},3),0))"

    def pad2(s):
        return f"substring({s},sub(length({s}),2))"

    mm = pad2(f"concat('00',string(add(div({idx},3),1)))")
    dd = pad2(f"concat('00',{parts}[2])")
    iso = f"concat({parts}[4],'-',{mm},'-',{dd},' ',{parts}[3])"
    rp = f"concat({raw},'{' ' * 20}')"
    already = (f"and(equals(length(trim({raw})),19),equals(substring({rp},4,1),'-'),equals(substring({rp},7,1),'-'),"
               f"equals(substring({rp},13,1),':'),equals(substring({rp},16,1),':'))")
    return f"if({valid},{iso},if({already},replace(substring({rp},0,19),'T',' '),{fallback}))"


def sheet_time(v):
    """A date cell as the spreadsheet connector returns it in ISO 8601 ('2026-03-02T09:14:07.000Z'), back to the
    'yyyy-MM-dd HH:mm:ss' the flows write. A text cell is kept as it is."""
    padded = f"concat({text(v)},'{' ' * 19}')"
    return f"trim(replace(substring({padded},0,19),'T',' '))"


# ---- the results table of an alert email ---------------------------------------------------------------------------
def results_table(body):
    """From the <tr> of the first header row up to and including </table>, with the row and cell tags in lower case.
    ' ' when the email has no header cell. Layout tables before the results table are left out."""
    k = f"indexOf({body},'<th')"
    padded = f"concat({body},' ')"
    start = f"if(less({k},0),length({body}),max(0,lastIndexOf(substring({padded},0,max(0,{k})),'<tr')))"
    rest = f"substring({padded},{start})"
    end = f"indexOf({rest},'</table')"
    t = f"substring({rest},0,if(less({end},0),length({rest}),add({end},7)))"
    for a, b in (("<TR", "<tr"), ("<TD", "<td"), ("<TH", "<th")):
        t = f"replace({t},'{a}','{b}')"
    return t


def table_cells(tr_chunk):
    """The cells of one '<tr' chunk (th or td), each as its raw '...>VALUE</...' text."""
    return f"skip(split(replace({text(tr_chunk)},'<th','<td'),'<td'),1)"


def cell_text(raw):
    """VALUE of a raw cell such as '<td ..>VALUE</td>' or '<td><b>VALUE</b></td>': line-break tags become spaces and
    entities are decoded."""
    x = text(raw)
    for br in ("<br>", "<br/>", "<br />", "<BR>", "<BR/>"):
        x = f"replace({x},'{br}',' ')"
    return decode(f"trim(last(split(first(split({x},'</')),'>')))")


def col_index(header_string, names):
    """0-based position in '|h1|h2|...|' of the first of `names` present, else -1. Never throws."""
    e = "-1"
    for nm in reversed(names):
        p = f"indexOf({header_string},'|{nm}|')"
        e = f"if(greater({p},-1),sub(length(split(substring({header_string},0,max(0,{p})),'|')),1),{e})"
    return e


def result_value(cells, index):
    """Cell `index` of a data row, '' when that column was not found or the row is short. Never throws."""
    return f"if(less({index},0),'',{cell_text(f'first(skip({cells},max(0,{index})))')})"


def rule_id(rule):
    """'DEMO-0101 - Some rule name' -> 'DEMO-0101'; '' when the text has no ' - '."""
    return f"if(contains({rule},' - '),trim(first(split({rule},' - '))),'')"


def rule_name(rule):
    """'DEMO-0101 - Some rule name' -> 'Some rule name'; the whole text when it has no ' - '."""
    padded = f"concat({rule},'   ')"
    return f"if(contains({rule},' - '),trim(substring({padded},max(0,add(indexOf({rule},' - '),3)))),trim({rule}))"


def alert_key(event_id, rid, name, a_time):
    """What makes two rows the same alert: the alerting tool's own event id when the email has one, else the rule and
    the alert time to the second."""
    return f"if(empty({event_id}),concat({rid},'|',{name},'|',{a_time}),concat('#EV|',{event_id}))"
