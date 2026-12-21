# Relevance scoring: first version (24 Nov 2026)

**What it is.** `score.py` scores every stored job 0-100 against `profile.json`, with a band (Strong / Possible / Weak / No), a confidence (high = full advert read, low = title only) and plain reasons. All preferences live in the profile; level words come from `../level_rules.json`. Jobs failing a hard filter (not UK, clearly senior) go to "No" with the reason; nothing is dropped. Run: `venv-mac/bin/python score.py` (about 2 min, source DBs read-only). One job in detail: `score.py --explain SITE JOB_ID`. Viewer: `python view.py` -> http://127.0.0.1:8512.

**Results (203,533 jobs after hiding copies on other sites; 228,116 rows scored):**

| Band | Jobs |
|---|---:|
| Strong | 3,164 (Finance 3,127, Politics 37) |
| Possible | 2,895 |
| Weak | 15,533 |
| No | 181,941 (55,831 not UK, 37,776 senior title) |

Most Strong: Bright Network 664, TARGETjobs 628, eFinancialCareers 526, Milkround 310, Indeed 306. Politics jobs are rare in the data itself.

**Checked by reading:** ~460 rows over five rounds (~190 with full reasons); 9 rule fixes (programme length read as experience, fund/accounts/Westminster in titles, Civil Service boilerplate, Fast Stream only Weak, recruiter titles, 492 paid training-course adverts ranked Strong). Coordinator spot-check: 12 random Strong rows all plausible; the 19 Strong rows naming US places all also include London.

**Accuracy: not measured.** Mark `alex_verdict` (yes/no) on the 100 rows in `check_sample.csv`; then we can count hits and misses per band.

**Known weaknesses:** title-only sites (CV-Library, W4MP, Gradcracker) score lower; titles with no level word land in Possible; business words rather than role words can lift a score ("Graduate Software Engineer (DV Commodities)"); some company sectors in the sector file are wrong (Carlyle = Retail & Wholesale); the same job with slightly different titles on two sites isn't merged.

**Later, optional:** `AI_STEP.md` describes an AI pass for the middle band and for turning a CV into a profile (design only, no API used).
