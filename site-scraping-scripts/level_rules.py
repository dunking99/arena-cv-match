"""Level labels for the browse dashboard.  You create labels (e.g. "Graduate", "Internship") and give each a list of
title terms; the rules live in level_rules.json (edit in the dashboard, or by hand).  Nothing is stored per job:
a job's labels are worked out from its title each time, so changing a rule changes every job straight away.

Term rules (matched against the lower-case job title, whole words):
    graduate        matches "graduate" only
    graduat*        a * at the end = any ending: graduate, graduates, graduation
    entry level     a phrase; a space matches a space or a hyphen ("entry-level" too)
Each label can also have "never" terms: a title that has any of them never gets the label (e.g. "senior").
A job can have several labels."""
import hashlib
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "level_rules.json")

_state = {"rules": {}, "raw": {}, "sig": ""}


def _term_body(term):
    t = (term or "").strip().lower()
    if not t:
        return None
    star = t.endswith("*")
    t = t.rstrip("*").strip()
    parts = [re.escape(p) for p in re.split(r"[\s\-]+", t) if p]
    if not parts:
        return None
    return r"[\s\-]+".join(parts) + (r"\w*" if star else "")


def compile_terms(terms):
    """List of terms -> one compiled regex (or None if the list is empty)."""
    bodies = [b for b in map(_term_body, terms or []) if b]
    return re.compile(r"\b(?:" + "|".join(bodies) + r")\b") if bodies else None


def split_terms(text):
    """Text typed in a box (one term per line, or separated by commas) -> clean list, no duplicates."""
    out = []
    for t in re.split(r"[\n,]+", text or ""):
        t = t.strip().lower()
        if t and t not in out:
            out.append(t)
    return out


def reload():
    try:
        with open(PATH, encoding="utf-8") as f:
            raw = json.load(f).get("labels", {})
    except (OSError, ValueError):
        raw = {}
    rules = {}
    for name, d in raw.items():
        rules[name] = (compile_terms(d.get("terms")), compile_terms(d.get("never")))
    _state["raw"], _state["rules"] = raw, rules
    _state["sig"] = hashlib.md5(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()[:10]


def _write(raw):
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"labels": raw}, f, indent=2, ensure_ascii=False)
    os.replace(tmp, PATH)
    reload()


EARLY, EXCLUDE = "early", "exclude"   # a label is either "early" (what you are looking for) or "exclude" (to hide)


def names(kind=None):
    """All labels, or only those of one kind (EARLY / EXCLUDE).  Labels saved before kinds existed count as EARLY."""
    return [n for n, d in _state["raw"].items() if kind is None or d.get("kind", EARLY) == kind]


def get(name):
    d = _state["raw"].get(name, {})
    return {"terms": list(d.get("terms", [])), "never": list(d.get("never", [])), "kind": d.get("kind", EARLY)}


def signature():
    return _state["sig"]


def save_label(name, terms, never, kind=EARLY):
    raw = dict(_state["raw"])
    raw[name.strip()] = {"kind": kind, "terms": terms, "never": never}
    _write(raw)


def delete_label(name):
    raw = dict(_state["raw"])
    raw.pop(name, None)
    _write(raw)


def has_label(title, name):
    r = _state["rules"].get(name)
    if not r or r[0] is None:
        return False
    t = (title or "").lower()
    return bool(r[0].search(t)) and not (r[1] is not None and r[1].search(t))


def labels_for(title, kind=EARLY):
    """Labels of one kind (default: early-career labels) that this title has."""
    return [n for n in names(kind) if has_label(title, n)]


def count_labels(titles):
    """-> ({early label: jobs}, jobs with no early label)"""
    counts = {n: 0 for n in names(EARLY)}
    none = 0
    for t in titles:
        ls = labels_for(t)
        for n in ls:
            counts[n] += 1
        if not ls:
            none += 1
    return counts, none


reload()
