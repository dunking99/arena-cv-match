"""Relevance scorer: gives every stored job a 0-100 score for ONE person, with plain-English reasons.

All preferences live in a profile file (default relevance/profile.json; see profile.example.jsonc).  This script only
reads the profile: there are no personal preferences in the code.  It reads every source database READ-ONLY, one
pass each, and writes relevance/scores.sqlite (no descriptions copied in).

Run (from anywhere):
    venv-mac/bin/python site-scraping-scripts/relevance/score.py                 all sites, all jobs (~2-3 min)
    ... score.py --sites prospects targetjobs --limit 200                          a quick test
    ... score.py --explain prospects 12345                                         every step for one job
    ... score.py --profile other_person.json --out other_scores.sqlite             someone else's profile

How a score is made (points are in the profile):
    level   title words first (Alex's level_rules.json labels), then site tags, graduate-board sites, advert phrases,
            years of experience asked for (only numbers next to the word "experience")
    field   strong title term / weak title term / number of DIFFERENT field words in the advert (best field counts);
            no field evidence -> capped (a weak title word alone, e.g. "Data Analyst", is not evidence)
    place   UK / not UK / unclear (uk_filter.py's rules), preferred places
    avoid   unwanted job words in the title (skipped when the title also has a strong field term)
    sector  liked / disliked company sector (jobs_unique_sectors.csv)
    cv      optional: rarer words shared by the CV text and the advert
Hard filters (not in the wanted country, clearly senior title) put the job in band "No" with the reason, never drop it.
"""
import argparse
import csv
import html
import json
import math
import multiprocessing as mp
import os
import random
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)

import uk_filter  # noqa: E402  (read-only use of its rules)
from sources import SOURCES, db_path  # noqa: E402

# Sites not in sources.py but with a jobs table in the usual shape
EXTRA_SOURCES = {
    "indeed": ("Indeed", "indeed/indeed.sqlite"),
    "linkedin": ("LinkedIn", "linkedin/linkedin.sqlite"),
    "gradcracker": ("Gradcracker", "gradcracker/gradcracker.sqlite"),
    "jooble_site": ("Jooble (website)", "jooble/jooble_site.sqlite"),
}
SECTORS_CSV = os.path.join(SCRIPTS, "jobs_unique_sectors.csv")
DEFAULT_PROFILE = os.path.join(HERE, "profile.json")
DEFAULT_OUT = os.path.join(HERE, "scores.sqlite")
DESC_CHARS = 15000          # adverts are read up to this length (boilerplate tails are long)

# Site knowledge (not preferences): eFinancialCareers' own seniority / job-type tags -> level group
EFC_LEVEL = {"Intern/Graduate": "entry", "Junior": "entry", "Analyst": "entry", "ASSOCIATE_MID_LEVEL": "mid",
             "AVP_SENIOR": "senior", "VP_PRINCIPAL": "senior", "DIRECTOR": "senior", "SVP_HEAD_OF": "senior",
             "MANAGING_DIRECTOR": "senior", "C_SUITE": "senior"}
EFC_JOBTYPE_ENTRY = {"Internships & Graduate Trainee"}


# ----------------------------------------------------------------------------------------------- terms
def term_body(term):
    """Same rules as level_rules.py: whole words, * = any ending, space/hyphen interchangeable."""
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
    bodies = sorted({b for b in map(term_body, terms or []) if b}, key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(bodies) + r")\b") if bodies else None


def norm(s):
    return re.sub(r"[\s\-]+", " ", s.strip().lower())


class TermSet:
    """A list of terms; find() returns the distinct TERMS (as written in the profile) found in a text."""

    def __init__(self, terms):
        self.terms = [t for t in (terms or []) if term_body(t)]
        self.rx = compile_terms(self.terms)
        self.single = [(t, re.compile(r"(?:" + term_body(t) + r")\Z")) for t in self.terms]
        self.cache = {}

    def term_of(self, matched):
        m = norm(matched)
        if m not in self.cache:
            self.cache[m] = next((t for t, r in self.single if r.match(m)), m)
        return self.cache[m]

    def find(self, text):
        if not self.rx or not text:
            return []
        out = []
        for m in self.rx.finditer(text):
            t = self.term_of(m.group(0))
            if t not in out:
                out.append(t)
        return out


class Multi:
    """Many categories of terms searched in ONE regex pass over a long text.  Longer phrases win at the same place,
    and an 'ignore' phrase ("privacy policy") swallows the words inside it."""

    def __init__(self, cats):  # cats: {category: [terms]}
        self.owner = defaultdict(set)   # term -> categories
        allterms = []
        for c, ts in cats.items():
            for t in ts:
                if term_body(t):
                    self.owner[t].add(c)
                    allterms.append(t)
        self.all = TermSet(sorted(set(allterms)))
        self.cache = {}

    def owners(self, matched):
        """matched text -> [(category, term)] for every term that matches the whole text."""
        m = norm(matched)
        if m not in self.cache:
            self.cache[m] = [(c, t) for t, r in self.all.single if r.match(m) for c in self.owner[t]]
        return self.cache[m]

    def find(self, text):
        found = defaultdict(list)
        if not text or not self.all.rx:
            return found
        for m in self.all.rx.finditer(text):
            for c, t in self.owners(m.group(0)):
                if t not in found[c]:
                    found[c].append(t)
        return found


# ----------------------------------------------------------------------------------------------- profile
def load_profile(path):
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    # allow // comment lines (profile.example.jsonc)
    raw = "\n".join(l for l in raw.splitlines() if not l.lstrip().startswith("//"))
    return json.loads(raw)


def strip_notes(d):
    if isinstance(d, dict):
        return {k: strip_notes(v) for k, v in d.items() if not k.startswith("_")}
    return d


class Profile:
    def __init__(self, path):
        self.path = path
        p = strip_notes(load_profile(path))
        self.p = p
        self.name = p.get("name", os.path.basename(path))
        self.fields = p.get("fields", {})
        self.fr = p.get("field_rules", {})
        self.lv = p.get("level", {})
        self.pl = p.get("places", {})
        self.av = p.get("avoid", {})
        self.mh = p.get("must_have", {})
        self.sec = p.get("sectors", {})
        self.cv = p.get("cv", {})
        self.bands = p.get("bands", {"Strong": 70, "Possible": 50, "Weak": 30})
        self.conf = p.get("confidence", {"high": 1500, "medium": 300})
        self.hard_cap = p.get("hard_no_score_cap", 20)

        # level labels: from the labels file (relative to the profile), plus inline "labels" (override)
        labels = {}
        lf = self.lv.get("labels_file")
        if lf:
            lp = lf if os.path.isabs(lf) else os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), lf))
            with open(lp, encoding="utf-8") as f:
                labels.update(json.load(f).get("labels", {}))
        labels.update(self.lv.get("labels", {}))
        self.wanted = {n: pts for n, pts in self.lv.get("wanted_labels", {}).items() if n in labels}
        self.label_rx = {n: (TermSet(labels[n].get("terms")), TermSet(labels[n].get("never")))
                         for n in set(self.wanted) | set(self.lv.get("senior_labels", [])) if n in labels}
        self.senior_labels = [n for n in self.lv.get("senior_labels", []) if n in labels]
        self.senior_ignore = compile_terms(self.lv.get("senior_ignore_after", []))
        self.soft_senior = self.lv.get("soft_senior_terms", {})
        self.soft_senior_ts = TermSet(list(self.soft_senior))
        self.junior_hint = self.lv.get("junior_hint_terms", {})
        self.junior_hint_ts = TermSet(list(self.junior_hint))

        self.title_sets = {}
        self.context_terms = {}
        cats = {}
        ignore = []
        for f, d in self.fields.items():
            self.title_sets[f] = (TermSet(d.get("title_strong")), TermSet(d.get("title_weak")))
            self.context_terms[f] = set(d.get("description_context_terms", []))
            cats["field:" + f] = d.get("description_terms", [])
            ignore += d.get("ignore_phrases", [])
        self.title_ignore = compile_terms(ignore)
        cats["_ignore"] = ignore
        cats["level"] = self.lv.get("description_terms", [])
        cats["avoid"] = list(self.av.get("description_terms", {}))
        cats["must"] = self.mh.get("terms", [])
        self.desc = Multi(cats)
        self.avoid_title = self.av.get("title_terms", {})
        self.avoid_title_ts = TermSet(list(self.avoid_title))
        self.avoid_full_ts = TermSet(self.av.get("always_full", []))
        self.must_ts = TermSet(self.mh.get("terms", []))

        self.preferred = {k.lower(): v for k, v in self.pl.get("preferred", {}).items()}
        self.preferred_ts = TermSet(list(self.preferred))
        self.excluded_ts = TermSet(self.pl.get("excluded", []))
        self.remote_ts = TermSet(self.pl.get("remote_terms", []))

        self.sec_liked = self.sec.get("liked", {})
        self.sec_disliked = self.sec.get("disliked", {})

        self.cv_words = set()
        if (self.cv.get("text") or "").strip():
            self.cv_words = {w for w in WORD.findall(self.cv["text"].lower()) if w not in STOP and len(w) > 3}


WORD = re.compile(r"[a-z][a-z&+]{2,}")
STOP = set("""about above after again against also among another around because before being below between both
could does doing during each either every from further have having here into itself just more most other ourselves
over same should some such than that their theirs them then there these they this those through under until very
what when where which while whom will with within without would your yours you'll we're we'll work working role team
teams skills experience including include including job jobs company opportunity opportunities apply application
candidate candidates successful strong good great excellent ability able well across part full time based please
""".split())


# ----------------------------------------------------------------------------------------------- text helpers
TAG = re.compile(r"<[^>]+>")
SPACES = re.compile(r"\s+")


def clean_desc(d):
    if not d or d == "_unknown_":
        return ""
    if "<" in d:
        d = TAG.sub(" ", d)
    if "&" in d:
        d = html.unescape(d)
    return SPACES.sub(" ", d).strip().lower()


NUM = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
YEARS_BEFORE = re.compile(NUM + r"\s*(?:\+|plus)?\s*(?:(?:-|–|to|or)\s*" + NUM + r"\s*\+?\s*)?(?:years?|yrs?)['’]?\s*"
                          r"(?:of\s+)?(?:[\w/&,'’\-]+\s+){0,5}?(?:experience|exp\b)")
# between the number and "experience": no sentence break and no words that turn it into a programme length
BETWEEN_BAD = re.compile(r"[.;:!?,]|\b(?:you|you'll|you’ll|we|our|build|building|gain|gaining|develop|developing|get|getting|"
                         r"give|giving|offer|programme|program|scheme|course|study|studies|degree|training|rotation\w*|"
                         r"contract|placement|internship|apprenticeship)\b")
# "over three years", "for 2 years", "during the 3 years" = how long something lasts, not experience asked for
DURATION_BEFORE = re.compile(r"\b(?:over|for|during|within|in|after|first|next|last|past|lasting|lasts|spanning|across)\s+(?:the\s+)?$")
YEARS_MIN = re.compile(r"(?:minimum|at least|min\.?|a minimum of|more than|in excess of)\s*(?:of\s*)?" + NUM +
                       r"\s*\+?\s*(?:years?|yrs?)")
YEARS_AFTER = re.compile(r"experience\s*(?:of\s+|:\s*)?(?:at least\s+|a minimum of\s+|minimum\s+(?:of\s+)?|over\s+)?" + NUM +
                         r"\s*\+?\s*(?:years?|yrs?)")
BRAG = re.compile(r"(?:\bwe\b|we've|we have|has|have been|our|celebrating|established|history|for over|founded|company|firm|business|track record of)[^.]{0,25}$")
NO_EXP = re.compile(r"\bno (?:prior |previous |formal |relevant |direct |industry |sector )?experience (?:is )?(?:necessary|needed|required|essential)\b|"
                    r"\bexperience (?:is )?not (?:necessary|required|essential|needed)\b|\bno experience\b|"
                    r"\bfull training (?:is |will be )?(?:provided|given)\b|\bwithout (?:any )?(?:prior )?experience\b")


def years_required(text):
    """Smallest-number-asked-for per mention, the largest of those across mentions; only next to 'experience'.
    Returns (years or None, snippet)."""
    best, snip = None, ""
    i = text.find("experience")
    seen_windows = 0
    while i != -1 and seen_windows < 40:
        seen_windows += 1
        lo, hi = max(0, i - 90), min(len(text), i + 60)
        win = text[lo:hi]
        for rx in (YEARS_BEFORE, YEARS_MIN, YEARS_AFTER):
            for m in rx.finditer(win):
                if rx is YEARS_MIN:
                    after = win[m.end():m.end() + 45]
                    k = after.find("experience")
                    if k == -1 or BETWEEN_BAD.search(after[:k]):
                        continue
                if rx is YEARS_BEFORE and BETWEEN_BAD.search(m.group(0)):
                    continue
                if DURATION_BEFORE.search(win[:m.start()]) or BRAG.search(win[:m.start()]):
                    continue
                v = m.group(1)
                v = WORDNUM.get(v, None) if not v.isdigit() else int(v)
                if v is None or v > 15:
                    continue
                if best is None or v > best:
                    best, snip = v, win[max(0, m.start() - 20):m.end() + 10].strip()
        i = text.find("experience", i + 10)
    return best, snip


def title_clean(t):
    return SPACES.sub(" ", html.unescape(t or "")).strip().lower()


# ----------------------------------------------------------------------------------------------- scoring
def fmt_terms(ts, n=4):
    s = ", ".join(ts[:n])
    return s + (f" +{len(ts) - n} more" if len(ts) > n else "")


def step_points(steps, n):
    pts = 0
    for k, v in sorted(((int(k), v) for k, v in steps.items())):
        if n >= k:
            pts = v
    return pts


def score_job(P, job, sector, tags, verbose=False):
    """job: dict(site, title, company, location, desc).  Returns a partial result; place is finished later."""
    title = title_clean(job["title"])
    text = clean_desc(job["desc"])
    reasons = []          # [points, text]
    hard = []             # hard-filter reasons
    caps = []             # (cap, reason)
    info = {}

    def add(pts, why):
        if pts:
            reasons.append([round(pts), why])

    # ---- advert: one pass for every category
    found = P.desc.find(text) if text else {}

    # ---- level (title first)
    lv = P.lv
    title_labels = []
    for name, (terms, never) in P.label_rx.items():
        if name in P.wanted and terms.find(title) and not never.find(title):
            title_labels.append(name)
    senior_title = title
    if P.senior_ignore:
        m = P.senior_ignore.search(senior_title)
        if m:
            senior_title = senior_title[:m.start()]
    senior_hits = []
    for name in P.senior_labels:
        terms, never = P.label_rx[name]
        if not never.find(senior_title):
            senior_hits += terms.find(senior_title)
    level_pts = 0
    level_name = ""
    if title_labels:
        best = max(title_labels, key=lambda n: P.wanted[n])
        level_name = best
        level_pts = P.wanted[best]
        words = []
        for n in title_labels:
            words += P.label_rx[n][0].find(title)
        add(level_pts, f"'{fmt_terms(words, 2)}' in title ({best})")
        if senior_hits:
            add(lv.get("senior_with_early_points", -25), f"also senior word in title ('{fmt_terms(senior_hits, 2)}')")
            level_pts += lv.get("senior_with_early_points", -25)
    elif senior_hits:
        hard.append(f"senior title ('{fmt_terms(senior_hits, 2)}')")
        level_name = "senior"
    else:
        # soft senior words, junior hints, site tags, graduate boards, advert phrases
        ss = P.soft_senior_ts.find(title)
        if ss:
            pts = min(P.soft_senior[t] for t in ss)
            add(pts, f"'{fmt_terms(ss, 2)}' in title (sounds senior)")
            level_pts += pts
            level_name = "senior-ish"
        else:
            jh = P.junior_hint_ts.find(title)
            if jh:
                pts = max(P.junior_hint[t] for t in jh)
                add(pts, f"'{fmt_terms(jh, 2)}' in title (sounds junior)")
                level_pts += pts
        if tags:
            groups = {EFC_LEVEL[t] for t in tags.get("seniority", []) if t in EFC_LEVEL}
            if set(tags.get("job_type", [])) & EFC_JOBTYPE_ENTRY:
                groups.add("entry")
            stp = lv.get("source_tag_points", {})
            for g, label in (("entry", "entry level"), ("senior", "senior"), ("mid", "mid level")):
                if g in groups and stp.get(g):
                    add(stp[g], f"site tags the job {label}")
                    level_pts += stp[g]
                    level_name = level_name or ("early (site tag)" if g == "entry" else g)
                    break
        if job["site"] in lv.get("graduate_sites", []) and not ss:
            add(lv.get("graduate_site_points", 0), "listed on a graduate jobs site")
            level_pts += lv.get("graduate_site_points", 0)
            level_name = level_name or "early (site)"
        dl = found.get("level", [])
        if dl:
            pts = step_points(lv.get("description_points", {}), len(dl))
            add(pts, f"early-career words in advert ({fmt_terms(dl, 3)})")
            level_pts += pts
            level_name = level_name or "early (advert)"

    # experience asked for (advert)
    if text:
        yrs, ysnip = years_required(text)
        info["years"] = yrs
        maxy = lv.get("max_years", 2)
        if yrs is not None:
            if yrs <= maxy:
                add(lv.get("years_within_points", 5), (f"asks for {yrs} year's experience (fits)" if yrs == 1 else f"asks for {yrs} years' experience (fits)"))
                level_pts += lv.get("years_within_points", 5)
            elif yrs <= maxy + 2:
                add(lv.get("years_over_small_points", -20), f"asks for {yrs}+ years' experience")
                level_pts += lv.get("years_over_small_points", -20)
            else:
                add(lv.get("years_over_big_points", -40), f"asks for {yrs}+ years' experience")
                level_pts += lv.get("years_over_big_points", -40)
            info["years_snip"] = ysnip
        if NO_EXP.search(text):
            add(lv.get("no_experience_points", 8), "advert says no experience needed / training given")
            level_pts += lv.get("no_experience_points", 8)
    cap_lv = lv.get("max_points", 40)
    if level_pts > cap_lv:
        add(cap_lv - level_pts, f"(level points capped at {cap_lv})")

    # ---- fields
    fr = P.fr
    tt = title
    if P.title_ignore:
        tt = P.title_ignore.sub(" ", tt)
    best_f, best_pts, best_reasons, best_evidence = None, 0, [], False
    others = []
    for f, d in P.fields.items():
        strong_ts, weak_ts = P.title_sets[f]
        w = float(d.get("weight", 1.0))
        rs, pts = [], 0
        s, wk = strong_ts.find(tt), weak_ts.find(tt)
        dterms = found.get("field:" + f, [])
        evidence = False
        if s:
            p = fr.get("title_strong_points", 30) * w
            rs.append([p, f"{f}: '{fmt_terms(s, 2)}' in title"])
            pts += p
            evidence = True
        elif wk:
            p = fr.get("title_weak_points", 10) * w
            rs.append([p, f"{f}: '{fmt_terms(wk, 2)}' in title (weak on its own)"])
            pts += p
        if dterms:
            p = step_points(fr.get("description_points", {}), len(dterms)) * w
            if p:
                rs.append([p, f"{f} words in advert ({fmt_terms(dterms)})"])
                pts += p
            role_terms = [t for t in dterms if t not in P.context_terms[f]]
            if len(role_terms) >= fr.get("evidence_min_description_terms", 3):
                evidence = True
        mx = fr.get("max_points", 45) * w
        if pts > mx:
            rs.append([mx - pts, f"({f} points capped at {round(mx)})"])
            pts = mx
        if (evidence, pts) > (best_evidence, best_pts):
            if best_f and best_pts:
                others.append(best_f)
            best_f, best_pts, best_reasons, best_evidence = f, pts, rs, evidence
        elif pts:
            others.append(f)
    for p, r in best_reasons:
        add(p, r)
    info["field"] = best_f if best_evidence else ""
    if others and best_evidence:
        reasons.append([0, "also some " + " / ".join(others) + " words"])
    if not best_evidence:
        caps.append((fr.get("no_field_cap", 40),
                     "no clear " + " / ".join(P.fields) + " evidence (needs a strong title word or "
                     f"{fr.get('evidence_min_description_terms', 3)}+ different advert words)"))

    # ---- avoid
    av = P.av
    a_hits = P.avoid_title_ts.find(title)
    apts = 0
    if a_hits:
        strong_any = any(P.title_sets[f][0].find(tt) for f in P.fields)
        apts = min(P.avoid_title[t] for t in a_hits)
        full = P.avoid_full_ts.find(title)
        if strong_any and not full:
            apts = round(apts * av.get("field_title_factor", 0.5))
            add(apts, f"'{fmt_terms(a_hits, 2)}' in title (job type you avoid; reduced, title also has a field word)")
        else:
            add(apts, f"'{fmt_terms(a_hits, 2)}' in title (job type you avoid)")
    da = found.get("avoid", [])
    if da:
        p = min(av.get("description_terms", {}).get(t, 0) for t in da)
        add(p, f"advert mentions {fmt_terms(da, 3)}")
        apts += p
    mp = av.get("max_penalty", -50)
    if apts < mp:
        add(mp - apts, f"(avoid penalty limited to {mp})")

    # ---- must-have
    if P.must_ts.terms:
        if not (P.must_ts.find(title) or found.get("must")):
            caps.append((P.mh.get("cap", 40), "none of your must-have words found"))

    # ---- sector
    if sector:
        parts = [s.strip() for s in sector.split("/") if s.strip()]
        liked = [P.sec_liked[s] for s in parts if s in P.sec_liked]
        dis = [P.sec_disliked[s] for s in parts if s in P.sec_disliked]
        if liked:
            add(max(liked), f"company sector: {sector}")
        elif dis and len(dis) == len(parts):
            add(min(dis), f"company sector: {sector}")

    # ---- cv words (scored later with rarity)
    cvw = []
    if P.cv_words and text:
        cvw = sorted(P.cv_words & set(WORD.findall(text)))

    conf = "high" if len(text) >= P.conf.get("high", 1500) else "medium" if len(text) >= P.conf.get("medium", 300) else "low"
    return {"reasons": reasons, "hard": hard, "caps": caps, "level": level_name, "field": info.get("field", ""),
            "years": info.get("years"), "years_snip": info.get("years_snip", ""), "confidence": conf, "cv": cvw,
            "desc_len": len(text), "found": found if verbose else None, "title_l": title}


def place_points(P, loc, uk_label, tags):
    """Returns (reasons, hard)."""
    rs, hard = [], []
    pl = P.pl
    l = (loc or "").lower()
    country = None
    if tags and tags.get("country"):
        c = tags["country"][0]
        country = "UK" if c == "United Kingdom" else "Not UK"
        if uk_label == "Unclear" or (country == "Not UK" and uk_label == "UK" and "united kingdom" not in l):
            uk_label = country
    want_uk = "UK" in pl.get("countries", ["UK"])
    if want_uk:
        if uk_label == "UK":
            rs.append([pl.get("in_country_points", 5), "in the UK"])
        elif uk_label == "Not UK":
            hard.append(f"not in the UK ('{(loc or '')[:60]}')")
        else:
            rs.append([pl.get("unclear_points", -3), f"location unclear ('{(loc or '_unknown_')[:40]}')"])
    pf = P.preferred_ts.find(l)
    if pf and uk_label != "Not UK":
        rs.append([max(P.preferred[t] for t in pf), f"preferred place ({fmt_terms(pf, 2)})"])
    elif uk_label == "UK" and P.preferred and pl.get("outside_preferred_points") and not P.remote_ts.find(l):
        rs.append([pl["outside_preferred_points"], f"outside the preferred places ({', '.join(P.preferred)})"])
    ex =P.excluded_ts.find(l)
    if ex:
        hard.append(f"excluded place ({fmt_terms(ex, 2)})")
    if pl.get("remote_points") and P.remote_ts.find(l):
        rs.append([pl["remote_points"], "remote / home based"])
    return [r for r in rs if r[0]], hard, uk_label


def finish(P, part, place_rs, place_hard, cv_pts):
    reasons = list(part["reasons"]) + place_rs + ([cv_pts] if cv_pts else [])
    total = sum(p for p, _ in reasons)
    raw = max(0, min(100, round(total)))
    score = raw
    for cap, why in part["caps"]:
        if score > cap:
            reasons.append([cap - score, f"capped at {cap}: {why}"])
            score = cap
    hard = part["hard"] + place_hard
    if hard:
        if score > P.hard_cap:
            reasons.append([P.hard_cap - score, f"capped at {P.hard_cap} (would be {score})"])
            score = P.hard_cap
        band = "No"
        reasons.insert(0, [0, "NO: " + "; ".join(hard)])
    else:
        b = P.bands
        band = ("Strong" if score >= b.get("Strong", 70) else "Possible" if score >= b.get("Possible", 50)
                else "Weak" if score >= b.get("Weak", 30) else "No")
    return score, band, reasons


# ----------------------------------------------------------------------------------------------- data
def all_sources():
    out = {}
    for k, s in SOURCES.items():
        out[k] = (s["label"], db_path(k))
    for k, (label, rel) in EXTRA_SOURCES.items():
        out[k] = (label, os.path.join(SCRIPTS, rel))
    return {k: v for k, v in out.items() if os.path.exists(v[1])}


def ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def load_sectors():
    m = {}
    if not os.path.exists(SECTORS_CSV):
        return m
    with open(SECTORS_CSV, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            c = (r.get("company") or "").strip().lower()
            s = (r.get("sector") or "").strip()
            if c and s and c not in m:
                m[c] = s
    return m


def load_tags(con):
    try:
        rows = con.execute("SELECT job_id, kind, value FROM job_tags WHERE kind IN ('country','seniority','job_type')").fetchall()
    except sqlite3.Error:
        return {}
    t = defaultdict(lambda: defaultdict(list))
    for jid, kind, val in rows:
        t[str(jid)][kind].append(val)
    return t


def location_counts(srcs):
    loc = Counter()
    for k, (_, p) in srcs.items():
        con = ro(p)
        try:
            for l, n in con.execute("SELECT location, COUNT(*) FROM jobs GROUP BY location"):
                loc[l] += n
        finally:
            con.close()
    return loc


def learn_places(srcs):
    return uk_filter.learn(location_counts(srcs).items())


_W = {}


def _init_worker(sectors):
    _W["sectors"] = sectors


def _score_site(task):
    """Worker: score one site's jobs (everything except place, which needs every site's locations)."""
    profile, k, label, path, limit = task
    t = time.time()
    if _W.get("profile_path") != profile:
        _W["P"], _W["profile_path"] = Profile(profile), profile
    P, sectors = _W["P"], _W["sectors"]
    out, locs = [], Counter()
    for r, tags in iter_jobs(path, limit):
        jid, title, company, loc, desc, url, apply_url = r
        sector = sectors.get((company or "").strip().lower(), "")
        part = score_job(P, {"site": k, "title": title, "company": company, "location": loc, "desc": desc}, sector, tags)
        locs[loc] += 1
        out.append((str(jid), title or "", company or "", loc or "", url or apply_url or "", part,
                    {kk: list(v) for kk, v in tags.items()} if tags else None, sector))
    return k, out, locs, time.time() - t


def iter_jobs(path, limit=None, job_id=None):
    con = ro(path)
    try:
        q = f"SELECT job_id, title, company, location, substr(description,1,{DESC_CHARS}), job_url, apply_url FROM jobs"
        args = ()
        if job_id is not None:
            q += " WHERE CAST(job_id AS TEXT)=?"
            args = (str(job_id),)
        if limit:
            q += f" LIMIT {int(limit)}"
        tags = load_tags(con)
        for r in con.execute(q, args):
            yield r, tags.get(str(r[0]))
    finally:
        con.close()


LEGAL = re.compile(r"\b(the|ltd|limited|plc|llp|llc|inc|corp|corporation|group|holdings|uk|international|co)\b")


def key_of(company, title, location):
    """Same job on several sites: first word of the company name (after dropping 'the', 'ltd', 'uk' ...), the title,
    and the first part of the place ('London, ENG, UK' -> 'london').  Sites write company names differently
    ('Aon', 'AON UK Ltd', 'Aon Corporation')."""
    f = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    c = f(LEGAL.sub(" ", (company or "").lower())).split()
    place = f((location or "").split(",")[0].split("|")[0])
    return (c[0] if c else "") + "|" + f(title) + "|" + place


# ----------------------------------------------------------------------------------------------- main
def run(args):
    t0 = time.time()
    P = Profile(args.profile)
    srcs = all_sources()
    if args.sites:
        bad = [s for s in args.sites if s not in srcs]
        if bad:
            sys.exit(f"unknown site(s) {bad}; choose from: {', '.join(sorted(srcs))}")
        chosen = {k: srcs[k] for k in args.sites}
    else:
        chosen = srcs
    print(f"Profile: {P.name}  ({args.profile})")
    sectors = load_sectors()
    print(f"{len(sectors):,} company sectors loaded; scoring {len(chosen)} sites in {args.workers} worker processes ...", flush=True)

    # big sites first so the workers stay busy
    order = sorted(chosen, key=lambda k: -os.path.getsize(chosen[k][1]))
    tasks = [(args.profile, k, chosen[k][0], chosen[k][1], args.limit) for k in order]
    scored, locs = {}, Counter()
    with mp.Pool(args.workers, initializer=_init_worker, initargs=(sectors,)) as pool:
        for n, (k, part_rows, loc_counts, secs) in enumerate(pool.imap_unordered(_score_site, tasks), 1):
            scored[k] = part_rows
            locs.update(loc_counts)
            print(f"[{n}/{len(chosen)}] {chosen[k][0]:20} {len(part_rows):>7,} jobs  {secs:5.1f}s", flush=True)
    # UK place list is learned from EVERY site's locations, even when only some sites are scored
    if args.limit:      # a partial read: count every site's full location list instead
        locs = location_counts(srcs)
    else:
        rest = {k: v for k, v in srcs.items() if k not in chosen}
        if rest:
            locs.update(location_counts(rest))
    seen = uk_filter.learn(locs.items())
    uk_cache = {}
    rows = []
    for k in order:
        for jid, title, company, loc, url, part, tags, sector in scored[k]:
            if loc not in uk_cache:
                uk_cache[loc] = uk_filter.classify(loc, seen)
            prs, phard, uk = place_points(P, loc, uk_cache[loc], tags)
            rows.append([k, chosen[k][0], jid, title, company, loc, url, part, prs, phard, uk, sector])

    # cv word rarity (idf over the jobs scored)
    cv_df = Counter()
    if P.cv_words:
        for r in rows:
            cv_df.update(r[7]["cv"])
    N = max(1, len(rows))

    out_rows = []
    for r in rows:
        part = r[7]
        cvp = None
        if part["cv"]:
            w = sorted(part["cv"], key=lambda x: cv_df[x])
            s = sum(math.log(N / (1 + cv_df[x])) for x in w if cv_df[x] < N * 0.2)
            pts = min(P.cv.get("max_points", 10), round(s / 6))
            if pts > 0:
                cvp = [pts, f"words shared with your CV ({fmt_terms(w, 4)})"]
        score, band, reasons = finish(P, part, r[8], r[9], cvp)
        out_rows.append({"site": r[0], "site_label": r[1], "job_id": r[2], "title": r[3], "company": r[4], "location": r[5],
                         "job_url": r[6], "score": score, "band": band, "confidence": part["confidence"],
                         "reasons": reasons,
                         "uk": r[10], "sector": r[11], "level": part["level"], "field": part["field"],
                         "years": part["years"], "dup": 0, "dup_count": 0})

    # duplicates: same company + title + place on several sites -> keep the best-read one, mark the others
    rank = {"high": 2, "medium": 1, "low": 0}
    groups = defaultdict(list)
    for i, o in enumerate(out_rows):
        groups[key_of(o["company"], o["title"], o["location"])].append(i)
    for idx in groups.values():
        if len(idx) > 1:
            idx.sort(key=lambda i: (rank[out_rows[i]["confidence"]], out_rows[i]["score"]), reverse=True)
            out_rows[idx[0]]["dup_count"] = len(idx) - 1
            for i in idx[1:]:
                out_rows[i]["dup"] = 1

    write_db(args.out, out_rows, P)
    print_summary(out_rows)
    print(f"Wrote {len(out_rows):,} rows to {args.out}  ({os.path.getsize(args.out) / 1e6:.0f} MB, {time.time() - t0:.0f}s total)")


COLS = ["site", "job_id", "title", "company", "location", "job_url", "score", "band", "confidence", "reasons",
        "uk", "sector", "level", "field", "years", "dup", "dup_count"]


def encode_reasons(reasons, ids):
    """Reasons stored small: 'points:id,points:id' where id points to the reason_text table (each text stored once)."""
    out = []
    for p, t in reasons:
        if t not in ids:
            ids[t] = len(ids) + 1
        out.append(f"{int(p)}:{ids[t]}")
    return ",".join(out)


def decode_reasons(code, texts):
    out = []
    for item in (code or "").split(","):
        if item:
            p, i = item.split(":")
            out.append([int(p), texts.get(int(i), "?")])
    return out


def write_db(out, rows, P):
    """Small on purpose: no descriptions, each reason text stored once, no rowid, no extra index."""
    tmp = out + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.execute("""CREATE TABLE scores(site TEXT, job_id TEXT, title TEXT, company TEXT, location TEXT, job_url TEXT,
                   score INTEGER, band TEXT, confidence TEXT, reasons TEXT, uk TEXT, sector TEXT, level TEXT, field TEXT,
                   years INTEGER, dup INTEGER, dup_count INTEGER, PRIMARY KEY(site, job_id)) WITHOUT ROWID""")
    ids = {}
    con.executemany(f"INSERT OR REPLACE INTO scores VALUES({','.join('?' * len(COLS))})",
                    [[encode_reasons(r[c], ids) if c == "reasons" else (r[c] or None) if c in ("sector", "level", "field") else r[c]
                      for c in COLS] for r in sorted(rows, key=lambda r: (r["site"], r["job_id"]))])
    con.execute("CREATE TABLE reason_text(id INTEGER PRIMARY KEY, text TEXT)")
    con.executemany("INSERT INTO reason_text VALUES(?,?)", [(i, t) for t, i in ids.items()])
    con.execute("CREATE TABLE sites(site TEXT PRIMARY KEY, label TEXT)")
    con.executemany("INSERT INTO sites VALUES(?,?)", sorted({(r["site"], r["site_label"]) for r in rows}))
    con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    con.executemany("INSERT INTO meta VALUES(?,?)", [("profile", P.path), ("profile_name", P.name),
                                                     ("scored_at", time.strftime("%Y-%m-%d %H:%M")),
                                                     ("bands", json.dumps(P.bands))])
    con.commit()
    con.close()
    os.replace(tmp, out)


def print_summary(rows):
    bands = ["Strong", "Possible", "Weak", "No"]
    c = Counter(r["band"] for r in rows)
    cu = Counter(r["band"] for r in rows if not r["dup"])
    print("\nBand       all jobs   without duplicates")
    for b in bands:
        print(f"{b:10}{c[b]:>9,}{cu[b]:>12,}")
    print(f"{'total':10}{len(rows):>9,}{sum(cu.values()):>12,}")


def explain(args):
    P = Profile(args.profile)
    srcs = all_sources()
    site, jid = args.explain
    if site not in srcs:
        lab = {v[0].lower(): k for k, v in srcs.items()}
        site = lab.get(site.lower(), site)
    if site not in srcs:
        sys.exit(f"unknown site {args.explain[0]}; choose from: {', '.join(sorted(srcs))}")
    label, path = srcs[site]
    got = list(iter_jobs(path, job_id=jid))
    if not got:
        sys.exit(f"job {jid} not found in {label}")
    seen = learn_places(srcs)
    sectors = load_sectors()
    (jid, title, company, loc, desc, url, apply_url), tags = got[0]
    sector = sectors.get((company or "").strip().lower(), "")
    part = score_job(P, {"site": site, "title": title, "company": company, "location": loc, "desc": desc}, sector, tags, verbose=True)
    uk = uk_filter.classify(loc, seen)
    prs, phard, uk2 = place_points(P, loc, uk, tags)
    score, band, reasons = finish(P, part, prs, phard, None)
    print(f"{label} {jid}\n  title:    {title}\n  company:  {company}   sector: {sector or '-'}\n  location: {loc}  -> {uk2}"
          f"\n  url:      {url or apply_url}\n  advert:   {part['desc_len']:,} characters read -> confidence {part['confidence']}")
    if tags:
        print(f"  site tags: {dict(tags)}")
    print("\n  Terms found in advert:")
    for cat, ts in (part["found"] or {}).items():
        print(f"    {cat:32} {', '.join(ts)}")
    if part["years"] is not None:
        print(f"  Experience: {part['years']} years from: \"...{part['years_snip']}...\"")
    print("\n  Reasons:")
    for p, r in reasons:
        print(f"    {p:+4d}  {r}" if p else f"          {r}")
    print(f"\n  SCORE {score}  BAND {band}  CONFIDENCE {part['confidence']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default=DEFAULT_PROFILE)
    ap.add_argument("--sites", nargs="*", help="site keys (default: all)")
    ap.add_argument("--limit", type=int, help="first N jobs per site (testing)")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--explain", nargs=2, metavar=("SITE", "JOB_ID"))
    ap.add_argument("--workers", type=int, default=max(1, min(6, (os.cpu_count() or 2) - 2)))
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.explain:
        explain(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
