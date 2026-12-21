"""Registry of built sources.

Each entry describes where a source lives, what runs it and where it stores its
own jobs.  The dashboard reads this so a source page only needs one entry here
rather than hard-coded paths.

Only sources that are actually built are listed.  Add an entry when a connector
is finished and verified (see CONNECTOR_SPECS.md).
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

SOURCES = {
    "prospects": {
        "label": "Prospects",
        "icon": "🎓",
        "dir": os.path.join(BASE_DIR, "prospects"),
        "script": "prospects.py",
        "db": "prospects_jobs.sqlite",
        "csv": "prospects_jobs.csv",
        "status": "built",
    },
    "civilservice": {
        "label": "Civil Service Jobs", "icon": "🚧", "dir": os.path.join(BASE_DIR, "civilservice"), "script": "civilservice.py",
        "db": "civilservice.sqlite", "csv": "civilservice_jobs.csv", "status": "built, 1,333 jobs read 2026-11-02",
    },
    "totaljobs": {
        "label": "Totaljobs",
        "icon": "💼",
        "dir": os.path.join(BASE_DIR, "totaljobs"),
        "script": "totaljobs.py",
        "db": "totaljobs.sqlite",
        "csv": "totaljobs_jobs.csv",
        "status": "built, not yet verified",
    },
    "ats": {
        "label": "Employer ATS",
        "icon": "🏢",
        "dir": os.path.join(BASE_DIR, "ats"),
        "script": "ats.py",
        "db": "ats.sqlite",
        "csv": "ats_jobs.csv",
        "status": "built, 6 platforms tested, bulk scan + Workday harvest done 2026-11-01",
    },
    "reed": {
        "label": "Reed", "icon": "🌿", "dir": os.path.join(BASE_DIR, "reed"), "script": "reed.py",
        "db": "reed.sqlite", "csv": "reed_jobs.csv", "status": "built, tested 2026-11-01",
    },
    "adzuna": {
        "label": "Adzuna", "icon": "🔎", "dir": os.path.join(BASE_DIR, "adzuna"), "script": "adzuna.py",
        "db": "adzuna.sqlite", "csv": "adzuna_jobs.csv", "status": "built, tested 2026-11-01",
    },
    "jooble": {
        "label": "Jooble", "icon": "🧭", "dir": os.path.join(BASE_DIR, "jooble"), "script": "jooble.py",
        "db": "jooble.sqlite", "csv": "jooble_jobs.csv", "status": "built, tested 2026-11-01",
    },
    "workable": {
        "label": "Workable", "icon": "🧩", "dir": os.path.join(BASE_DIR, "workable"), "script": "workable.py",
        "db": "workable.sqlite", "csv": "workable_jobs.csv", "status": "built (Arena/GPT 6.1), live-tested 5 jobs 2026-11-03; employer list pending",
    },
    "smartrecruiters": {
        "label": "SmartRecruiters", "icon": "🧲", "dir": os.path.join(BASE_DIR, "smartrecruiters"), "script": "smartrecruiters.py",
        "db": "smartrecruiters.sqlite", "csv": "smartrecruiters_jobs.csv", "status": "built (Arena/GPT 6.1), live-tested 5 jobs 2026-11-03; employer list pending",
    },
    "myjobscotland": {
        "label": "myjobscotland", "icon": "🏴", "dir": os.path.join(BASE_DIR, "myjobscotland"), "script": "myjobscotland.py",
        "db": "myjobscotland.sqlite", "csv": "myjobscotland_jobs.csv", "status": "built (Arena/GPT 6.1), live-tested 20 jobs 2026-11-03",
    },
    "jobsac": {
        "label": "Jobs.ac.uk", "icon": "🏛️", "dir": os.path.join(BASE_DIR, "jobsac"), "script": "jobsac.py",
        "db": "jobsac.sqlite", "csv": "jobsac_jobs.csv", "status": "built (Arena/GPT 6.1), live-tested 20 jobs 2026-11-03",
    },
    "charityjob": {
        "label": "CharityJob", "icon": "💚", "dir": os.path.join(BASE_DIR, "charityjob"), "script": "charityjob.py",
        "db": "charityjob.sqlite", "csv": "charityjob_jobs.csv", "status": "built (Arena/GPT 6.1), live-tested 20 jobs 2026-11-03",
    },
    "jobsgopublic": {
        "label": "Jobs Go Public", "icon": "🏙️", "dir": os.path.join(BASE_DIR, "jobsgopublic"), "script": "jobsgopublic.py",
        "db": "jobsgopublic.sqlite", "csv": "jobsgopublic_jobs.csv", "status": "built (Arena/GPT 6.1), list mode live-tested 20 jobs 2026-11-03",
    },
    "targetjobs": {
        "label": "TARGETjobs", "icon": "🎯", "dir": os.path.join(BASE_DIR, "targetjobs"), "script": "targetjobs.py",
        "db": "targetjobs.sqlite", "csv": "targetjobs_jobs.csv", "status": "built and verified 2026-11-05: full scrape 3,883 jobs = site count; dashboard Run and live log tested in a browser",
    },
    "brightnetwork": {
        "label": "Bright Network", "icon": "✨", "dir": os.path.join(BASE_DIR, "brightnetwork"), "script": "brightnetwork.py",
        "db": "brightnetwork.sqlite", "csv": "brightnetwork_jobs.csv", "status": "built and ready 2026-11-06: list 4,003 jobs (site 4,006 on 5 Nov, 99.5%+ accepted); details step tested on 30 jobs; dashboard buttons and stop tested; full details run (all ~3,970 pages) left for Alex to start",
    },
    # Wired into the dashboard 2026-11-06 from the existing scripts and data; not re-verified against the sites yet.
    "efinancialcareers": {
        "label": "eFinancialCareers", "icon": "💹", "dir": os.path.join(BASE_DIR, "efinancialcareers"), "script": "efinancialcareers.py",
        "db": "efinancialcareers.sqlite", "csv": "efinancialcareers_all_jobs.csv", "status": "wired in 2026-11-06; 70,160 jobs stored (all scope), not yet verified against the site",
    },
    "milkround": {
        "label": "Milkround", "icon": "🎒", "dir": os.path.join(BASE_DIR, "milkround"), "script": "milkround.py",
        "db": "milkround.sqlite", "csv": "milkround_jobs.csv", "status": "wired in 2026-11-06; 5,659 jobs stored, not yet verified against the site",
    },
    "unihub": {
        "label": "UniHub", "icon": "🏫", "dir": os.path.join(BASE_DIR, "unihub"), "script": "receiver.py",
        "db": "unihub_jobs.sqlite", "csv": "unihub_jobs.csv", "status": "wired in 2026-11-06; 697 jobs stored; loads through your own logged-in browser, not verified",
    },
    "studentjob": {
        "label": "StudentJob", "icon": "📚", "dir": os.path.join(BASE_DIR, "studentjob"), "script": "studentjob.py",
        "db": "studentjob_jobs.sqlite", "csv": "studentjob_jobs.csv", "status": "wired in 2026-11-06; 241 jobs stored, not yet verified against the site",
    },
    "w4mp": {
        "label": "W4MP", "icon": "🗳️", "dir": os.path.join(BASE_DIR, "w4mp"), "script": "w4mp.py",
        "db": "w4mp.sqlite", "csv": "w4mp_jobs.csv", "status": "wired in 2026-11-06; 174 jobs in the database (CSV has 128), not yet verified against the site",
    },
    "cvlibrary": {
        "label": "CV-Library", "icon": "📄", "dir": os.path.join(BASE_DIR, "cvlibrary"), "script": "cvlibrary.py",
        "db": "cvlibrary.sqlite", "csv": "cvlibrary_jobs.csv", "status": "built 2026-11-06, tested on small runs (list + details); no full run yet. Needs open_chrome.bat first",
    },
    # Government / public sector, added 2026-11-25 (finders on ports 8520-8523; jobsgopublic/jobsgopublic_full.py is the bulk copy of the Arena script)
    "nhsjobs": {
        "label": "NHS Jobs", "icon": "🏥", "dir": os.path.join(BASE_DIR, "nhsjobs"), "script": "nhsjobs.py",
        "db": "nhsjobs.sqlite", "csv": "nhsjobs_jobs.csv", "status": "built 2026-11-25: full list 11,884 = site's 11,884 (XML API); full descriptions only for jobs opened with --details",
    },
    "nhsscotland": {
        "label": "NHS Scotland Jobs", "icon": "🏴", "dir": os.path.join(BASE_DIR, "nhsscotland"), "script": "nhsscotland.py",
        "db": "nhsscotland.sqlite", "csv": "nhsscotland_jobs.csv", "status": "built 2026-11-25: full run 834 = site's 834, all with descriptions",
    },
    "public_bodies": {
        "label": "Public bodies", "icon": "🏛️", "dir": os.path.join(BASE_DIR, "public_bodies"), "script": "public_bodies.py",
        "db": "public_bodies.sqlite", "csv": "public_bodies_jobs.csv", "status": "built 2026-11-25: one script, employers in public_bodies/employers.json (BoE, FCA, Ofcom, ICO, National Archives, British Council, BBC, Scottish Government, NI Assembly)",
    },
    # Added 9 Dec 2026: finders on ports 8525-8527 (finder_gradfind, finder_giveagradago, finder_prosple). Status is set by the scrapers' own notes.
    "prosple": {
        "label": "Prosple", "icon": "🎓", "dir": os.path.join(BASE_DIR, "prosple"), "script": "prosple.py",
        "db": "prosple.sqlite", "csv": "prosple_jobs.csv", "status": "full run 9 Dec 2026: 3,579 live jobs listed; 3,835 stored; 34 min",
    },
    "giveagradago": {
        "label": "Give a Grad a Go", "icon": "🎓", "dir": os.path.join(BASE_DIR, "giveagradago"), "script": "giveagradago.py",
        "db": "giveagradago.sqlite", "csv": "giveagradago_jobs.csv", "status": "built 8 Dec 2026: 30 listed = site's 30, all with descriptions",
    },
    "gradfind": {
        "label": "GradFind", "icon": "🎓", "dir": os.path.join(BASE_DIR, "gradfind"), "script": "gradfind.py",
        "db": "gradfind.sqlite", "csv": "gradfind_jobs.csv", "status": "built 9 Dec 2026; full run not yet done (site counter 1,333; number sweep in the script)",
    },
    # Added to the dashboard 10 Dec 2026 (finders on ports 8528-8530, with w4mp and civilservice above)
    "policy_orgs": {
        "label": "Policy organisations", "icon": "🏛️", "dir": os.path.join(BASE_DIR, "policy_orgs"), "script": "policy_orgs.py",
        "db": "policy_orgs.sqlite", "csv": "policy_orgs_jobs.csv", "status": "full run 25 Nov 2026: 130 listed by 92 organisations (9 failed, 2 blocked)",
    },
    "jobteaser": {
        "label": "JobTeaser", "icon": "🎓", "dir": os.path.join(BASE_DIR, "jobteaser"), "script": "jobteaser (5).py",
        "db": "jobteaser.sqlite", "csv": "jobteaser_jobs.csv", "status": "on the dashboard 17 Dec 2026 (port 8531); 1,002 jobs, mostly NL/FR; no full run",
    },
}


def db_path(key):
    source = SOURCES[key]
    return os.path.join(source["dir"], source["db"])


def csv_path(key):
    source = SOURCES[key]
    return os.path.join(source["dir"], source["csv"])
