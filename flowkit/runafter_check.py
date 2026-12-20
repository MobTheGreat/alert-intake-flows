"""A rule Power Automate enforces when a flow is saved or imported, checked here offline.

    "The inputs of template action 'A' cannot reference action 'R'. Action 'R' must either be in 'runAfter' path or
     within a scope action on the 'runAfter' path of action 'A', or be a Trigger."
    "The action(s) 'R' referenced by 'inputs' in action 'A' are not defined in the template."

For every action A, each actions('R') / outputs('R') / body('R') in A's own inputs (for a container: its own
expression / foreach / inputs, not its children's) must name a trigger, or an action that is a runAfter ancestor of A
(transitively, within A's scope) or of any container enclosing A, or an action nested inside such an ancestor.

    python flowkit/runafter_check.py [definition.json ...]     (default: every build/*.json)
    exit 0 = no violations
"""
import glob
import json
import os
import re
import sys

REF = re.compile(r"(?:actions|outputs|body)\('([^']+)'\)")
CONTAINERS = ("If", "Foreach", "Until", "Scope", "Switch")


def children(a):
    """(scope_dict, label) for each child scope of a container action."""
    out = []
    if isinstance(a.get("actions"), dict):
        out.append(a["actions"])
    if isinstance(a.get("else"), dict) and isinstance(a["else"].get("actions"), dict):
        out.append(a["else"]["actions"])
    for c in (a.get("cases") or {}).values():
        if isinstance(c.get("actions"), dict):
            out.append(c["actions"])
    if isinstance(a.get("default"), dict) and isinstance(a["default"].get("actions"), dict):
        out.append(a["default"]["actions"])
    return out


def own_payload(a):
    """What the engine treats as this action's own inputs (children excluded)."""
    if a.get("type") in CONTAINERS:
        return {k: a.get(k) for k in ("expression", "foreach", "inputs") if k in a}
    return {k: a.get(k) for k in ("inputs",) if k in a}


def index(scope, parent, idx, scope_of):
    for n, a in scope.items():
        idx[n] = (a, parent)
        scope_of[n] = scope
        for ch in children(a):
            index(ch, n, idx, scope_of)


def descendants(a):
    out = set()
    for ch in children(a):
        for n, b in ch.items():
            out.add(n)
            out |= descendants(b)
    return out


def check(d):
    idx, scope_of = {}, {}
    index(d["actions"], None, idx, scope_of)
    triggers = set(d.get("triggers", {}))
    problems = []
    for name, (a, parent) in idx.items():
        allowed = set(triggers)
        cur = name
        while cur is not None:
            scope = scope_of[cur]
            todo, seen = list((idx[cur][0].get("runAfter") or {}).keys()), set()
            while todo:
                p = todo.pop()
                if p in seen or p not in scope:
                    continue
                seen.add(p)
                allowed.add(p)
                allowed |= descendants(scope[p])
                todo.extend((scope[p].get("runAfter") or {}).keys())
            cur = idx[cur][1]                    # the enclosing container: its own runAfter path counts too
        if a.get("type") == "Until":
            allowed |= descendants(a)            # a Do until's condition is checked after each pass: it reads its own body
        for ref in sorted(set(REF.findall(json.dumps(own_payload(a))))):
            if ref not in idx and ref not in triggers:
                problems.append(f"'{name}' references '{ref}', which is not defined in the template")
            elif ref not in allowed:
                problems.append(f"'{name}' references '{ref}', which is not on its runAfter path")
    return problems


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    files = sys.argv[1:] or sorted(glob.glob(os.path.join(here, "..", "build", "*.json")))
    total = 0
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        probs = check(d)
        total += len(probs)
        print(f"{'BAD' if probs else 'ok '} {os.path.basename(f)}" + (f"  ({len(probs)})" if probs else ""))
        for p in probs:
            print("     ", p)
    print("RUNAFTER REFS CLEAN" if not total else f"{total} VIOLATION(S)")
    sys.exit(1 if total else 0)
