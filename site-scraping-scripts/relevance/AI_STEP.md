# Optional AI step (design only, not built)

Nothing here calls an API and no keys are needed. This is a plan for later, if Alex wants it.

## Why
The script is good at the clear cases: "Graduate Tax Programme, London" is Strong, and "Waiter, Worcester Park" is No. It is weakest in the middle, where the title has no level words ("Credit Analyst", "Intern - CETP Benelux") or the field words come from employer boilerplate. An AI could read only that middle part:

- **Possible band, UK or unclear, no duplicates**: about 2,900 jobs (24 Nov run).
- Optionally, the top of Weak (score 40-49): Weak has 15,533 jobs, mostly graduate jobs in other fields, so only take the 40-49 slice.

Rough size (an estimate, not measured): about 2,900 jobs x (about 150 tokens of title, company and trimmed advert + about 40 tokens of answer) = about 0.55M tokens. That is cheap on a small model. Check prices before running.

## Step A: scoring the middle band

### Input batch (one JSON object per line, 25 jobs per request)
Build it from `scores.sqlite` plus the advert from the source DB. Use the first 1,200 characters of the advert after the boilerplate is stripped, and always the part around "experience" and "requirements".

```json
{"id": "milkround|108254429", "title": "...", "company": "...", "location": "...",
 "script_score": 56, "script_reasons": ["+30 'intern' in title (Internship)", "+10 Finance words in advert (...)"],
 "advert": "first ~1,200 characters ..."}
```

### Prompt
```
You help one person decide which jobs to apply for. Their profile:
<<profile summary: generated from profile.json, e.g.
 - Wants: UK jobs, graduate / junior / entry level, at most 2 years' experience.
 - Fields: Finance (banking, investment, asset management, accounting, audit, tax, actuarial, economics, risk, analyst roles);
   Politics & public policy (policy, parliament, government, think tanks, public affairs, civil service).
 - Avoids: hospitality, care, driving, trades, teaching, engineering/software roles, sales, recruitment.>>

For each job below, judge ONLY from the text given. Answer one JSON object per job, same order, nothing else:
{"id": "...", "fit": 0-100, "level": "entry|mid|senior|unclear", "field": "<one of the profile's fields>|other",
 "reason": "<max 20 words, plain English>", "flags": ["asks_for_experience", "paid_course", "not_uk", "recruiter_ad"]}
Rules: an internship, placement, graduate scheme or "no experience needed" is entry. Number of years only counts if it
is about experience. Do not invent facts that are not in the text. If the text is too short to judge, set fit to 50 and
level to "unclear".
<<jobs, one JSON per line>>
```

### Using the answer
- Store it in a separate table, `ai_scores(site, job_id, fit, level, field, reason, flags, model, asked_at)`, inside `scores.sqlite` or a separate file. **Never overwrite the script score.**
- Final score for the middle band = round(0.5 x script + 0.5 x fit). Show both scores in the viewer with the AI's one-line reason.
- Cache by (site, job_id, profile hash) so a re-run only asks about new jobs.

### Check it before trusting it
1. Alex labels `check_sample.csv` (100 jobs, `alex_verdict` = yes / maybe / no).
2. Run the AI on the same 100 jobs. Compare script vs Alex and AI vs Alex: agreement per band, and the jobs both got wrong.
3. Only then run it on the full ~2,900.

## Step B: turning a CV into a profile
Input: CV text (pasted, or text pulled from a PDF/DOCX). Output: a new `profile.json` that Alex reads and edits. Nothing is applied automatically.

### Prompt
```
Here is a CV and the JSON schema of a job-search profile (with one filled-in example).
Write a profile for this person. Rules:
- fields: 1-4 fields the CV clearly points at. For each: title_strong (10-40 job-title words), title_weak
  (ambiguous words such as "analyst"), description_terms (20-60 advert words), description_context_terms,
  ignore_phrases (boilerplate that contains the field's words, e.g. "privacy policy").
- level: years of real work experience -> max_years; keep wanted_labels from the example unless the CV shows
  several years of experience.
- places: from the CV address or stated preference only. If none is stated, use countries ["UK"] and no preferred place.
- avoid: only jobs clearly unrelated to the CV; keep the example's list otherwise.
- cv.text: a 100-200 word plain summary of skills and subjects (no name, email, phone or address).
- Put a "_why" note next to every field and level choice explaining it in one sentence.
Return only JSON.
<<schema + example profile.json>>
<<CV text>>
```

### Safety
- Strip the name, email, phone and address from the CV before sending it. Store only the summary in `cv.text`.
- Validate the returned JSON with `score.Profile(path)` before using it, then run `score.py --limit 300` and look at the top 40.
