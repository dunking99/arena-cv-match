"""Which categories a job belongs to. Agreed with Alex on 30 Nov 2026. Edit the tables to change the grouping.

A job can be in several categories. A job in none of them is "Other".
"""
import re

GRAD, INTERN, PLACE = "Graduate Jobs", "Internships", "Placements"
INSIGHT, APPR = "Insight & Spring Weeks", "Apprenticeships"
ENTRY, ANALYST = "Entry Level / Junior", "Analyst"
LAW, OTHER = "Other: Law", "Other"
ORDER = [GRAD, INTERN, PLACE, INSIGHT, APPR, ENTRY, ANALYST, LAW, OTHER]

# 1. The site's own job type terms (lower case) -> category
TERMS = {
    "bright": {
        "graduate job": GRAD, "knowledge transfer partnership": GRAD,
        "internship": INTERN, "vacation scheme": INTERN, "work experience": INTERN,
        "industrial placement": PLACE, "degree apprenticeship": APPR, "training contract": LAW,
    },
    "unihub": {
        "graduate roles - starting after your course": GRAD, "graduate roles - immediate start": GRAD,
        "internships - including vacation and other work experience": INTERN, "internships - with fees to pay": INTERN,
        "internships - open to first years": INTERN, "micro internships": INTERN,
        "work placements (sandwich)": PLACE, "work placements (off-cycle)": PLACE,
        "employer open days, courses, competitions and undergrad sponsorship": INSIGHT,
    },
    "prospects": {
        "graduate job": GRAD, "graduate scheme": GRAD, "work experience": INTERN, "apprenticeship": APPR,
        "law training contract": LAW,
    },
    "targetjobs": {
        "graduate job": GRAD, "internship": INTERN, "vacation scheme": INTERN, "work experience": INTERN,
        "placement": PLACE, "insight programme": INSIGHT, "training": APPR,
        "law training contract": LAW, "law pupillage": LAW,
    },
    "milkround": {"apprenticeship": APPR},
    "efinancialcareers": {"junior": ENTRY, "analyst": ANALYST},
    "nhsjobs": {"apprenticeship": APPR},
    "nhsscotland": {"work placement": PLACE},
    "jobsgopublic": {
        "apprenticeships": APPR, "it apprentice": APPR, "social work apprentice": APPR,
        "trainee officer": ENTRY, "trainee environmental health officer": ENTRY,
        "trainee education mental health practitioner": ENTRY, "trainee solicitor": ENTRY, "trainee surveyor": ENTRY,
    },
    "public_bodies": {},
}
# eFinancialCareers mixes interns and graduates under these two terms: the title decides
EFC_MIXED = {"intern / graduate", "intern/graduate", "internships & graduate trainee"}

# 2. Title words, only for sites with few or no graduate terms
TITLE_SITES = {"milkround", "nhsjobs", "nhsscotland", "jobsgopublic", "public_bodies",
               "w4mp", "civilservice", "policy_orgs"}


def rx(p):
    return re.compile(p, re.I)


INTERN_WORD = rx(r"\b(interns?|internships?)\b")
GRAD_WORD = rx(r"\bgraduates?\b")
PLACE_WORD = rx(r"\bplacements?\b")
PLACE_STUDENT = rx(r"\bplacement (student|year)\b")
PLACE_STAFF = rx(r"\b(officer|manager|co-?ordinator|social worker|team|lead(er)?|advis[eo]r|individual placement|"
                 r"family placements?|shared lives|permanent placement)\b")
APPR_WORD = rx(r"\bapprentice(ship)?s?\b")
APPR_STAFF = rx(r"\bapprentice(ship)?s?\s+(\w+\s+)?(trainer|assessor|recruiter|tutor|lecturer|coach)\b|"
                r"\b(trainer|assessor|tutor|lecturer)\b.{0,15}\bapprentice|"
                r"\bapprenticeships?(\s+(?!(degree|level|programme)\b)\w+){0,3}\s+manager\b")
SCHOOL = rx(r"\b(junior|infant)s?\b[^-|]{0,30}?\b(school|academy)\b|"
            r"\bjuniors?\s*(,|and|&)?\s*(and\s+)?(infants?|nursery)\b|\b(infants?|nursery)\s*(and|&|,)\s*juniors?\b|"
            r"\bjunior\s+(clinical fellow|doctor|sister|charge)\b")
ENTRY_WORD = rx(r"\b(junior|trainees?|entry[ -]level)\b")
ANALYST_WORD = rx(r"\banalysts?\b")
SENIOR = rx(r"\b(senior|snr|sr|principal|lead|head|manager|director)\b")


def title_categories(title):
    out = set()
    if GRAD_WORD.search(title):
        out.add(GRAD)
    if INTERN_WORD.search(title):
        out.add(INTERN)
    if PLACE_WORD.search(title) and (PLACE_STUDENT.search(title) or not PLACE_STAFF.search(title)):
        out.add(PLACE)
    if APPR_WORD.search(title) and not APPR_STAFF.search(title):
        out.add(APPR)
    if ENTRY_WORD.search(SCHOOL.sub(" ", title)):
        out.add(ENTRY)
    if ANALYST_WORD.search(title) and not SENIOR.search(title):
        out.add(ANALYST)
    return out


def categorise(site, title, terms):
    """site = source key, terms = the site's own job type words for this job. Returns categories in ORDER."""
    table, out = TERMS.get(site, {}), set()
    for t in terms:
        low = " ".join(str(t).lower().split())
        if site == "efinancialcareers" and low in EFC_MIXED:
            out.add(INTERN if INTERN_WORD.search(title) else GRAD)
        elif low in table:
            out.add(table[low])
    if site in TITLE_SITES:
        out |= title_categories(title)
    return [c for c in ORDER if c in out] or [OTHER]
