"""Static checks on a built definition: mistakes the platform accepts on import and then fails on at run time, or
refuses when the flow is saved.

    python -m flowkit.lint [definition.json ...]     (default: every build/*.json)
    exit 0 = clean
"""
import glob
import json
import os
import sys

from flowkit import wdl

MAX_EXPRESSION = 8192      # characters in one expression
MAX_NAME = 80              # characters in an action name
ENGINE_ONLY = {"if", "item", "items", "triggerBody", "triggerOutputs", "actions", "outputs", "body", "variables",
               "workflow", "result", "utcNow"}


def children(a):
    out = []
    if isinstance(a.get("actions"), dict):
        out.append(a["actions"])
    if isinstance(a.get("else"), dict):
        out.append(a["else"].get("actions", {}))
    for c in (a.get("cases") or {}).values():
        out.append(c.get("actions", {}))
    return out


def expressions(value):
    """Every expression in a value: the texts that start with @."""
    if isinstance(value, dict):
        for v in value.values():
            yield from expressions(v)
    elif isinstance(value, list):
        for v in value:
            yield from expressions(v)
    elif isinstance(value, str) and value.startswith("@") and not value.startswith("@{"):
        yield value[1:]


def calls(node):
    """Function names used in a parsed expression."""
    if node[0] == "call":
        yield node[1]
        for a in node[2]:
            yield from calls(a)
    elif node[0] == "idx":
        yield from calls(node[1])
        yield from calls(node[2])


def lint(definition):
    problems = []

    def walk(actions, path, in_loop, top):
        for name, a in actions.items():
            where = f"{path}/{name}"
            t = a.get("type")
            if len(name) > MAX_NAME:
                problems.append(f"{where}: action name longer than {MAX_NAME} characters")
            for dep in a.get("runAfter", {}):
                if dep not in actions:
                    problems.append(f"{where}: runAfter '{dep}' is not an action in the same scope")
            if t == "Terminate" and in_loop:
                problems.append(f"{where}: Terminate inside a loop is refused when the flow is saved")
            if t == "InitializeVariable" and not top:
                problems.append(f"{where}: Initialize variable must be at the top level")
            if t == "SetVariable" and f"variables('{a['inputs']['name']}')" in json.dumps(a["inputs"]["value"]):
                problems.append(f"{where}: a variable cannot be set from itself")
            if t == "OpenApiConnection" and "excelonlinebusiness" in a["inputs"]["host"]["apiId"]:
                params = a["inputs"]["parameters"]
                # a table typed in is looked up when the flow is saved: a table that is not there yet fails the import
                if not str(params.get("table", "")).startswith("@"):
                    problems.append(f"{where}: the table must be an expression, not typed in")
                if a["inputs"]["host"]["operationId"] == "GetItems" and "runtimeConfiguration" not in a:
                    problems.append(f"{where}: List rows without pagination returns only the first 256 rows")
            own = {k: a[k] for k in ("inputs", "expression", "foreach") if k in a}
            for e in expressions(own):
                if len(e) > MAX_EXPRESSION:
                    problems.append(f"{where}: an expression of {len(e)} characters (limit {MAX_EXPRESSION})")
                try:
                    tree = wdl.Parser(e).parse()
                except (SyntaxError, IndexError) as err:
                    problems.append(f"{where}: an expression that does not parse ({err})")
                    continue
                unknown = sorted(set(calls(tree)) - set(wdl.FUNCS) - ENGINE_ONLY)
                if unknown:
                    problems.append(f"{where}: functions the offline evaluator cannot check: {', '.join(unknown)}")
            for ch in children(a):
                walk(ch, where, in_loop or t in ("Foreach", "Until"), False)

    walk(definition["actions"], "", False, True)
    return problems


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    files = sys.argv[1:] or sorted(glob.glob(os.path.join(here, "..", "build", "*.json")))
    total = 0
    for f in files:
        probs = lint(json.load(open(f, encoding="utf-8")))
        total += len(probs)
        print(f"{'BAD' if probs else 'ok '} {os.path.basename(f)}")
        for p in probs:
            print("     ", p)
    print("LINT CLEAN" if not total else f"{total} PROBLEM(S)")
    sys.exit(1 if total else 0)
