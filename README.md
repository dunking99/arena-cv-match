# CV matching: working copy for Arena

A small slice of a private job-search dashboard. The task: add a module that reads a CV, looks at a shortlist of
jobs, and returns the best matches with reasons. See the brief you were given for the exact job.

## Layout
- `site-scraping-scripts/ai/ai_client.py`: the AI helper. `ask_json(...)` returns parsed JSON; `set_fake(fn)` makes tests send nothing.
- `site-scraping-scripts/relevance/`: the existing script scorer (`score.py`), the learning scorer (`learn.py`), `AI_STEP.md` (an earlier design: scoring jobs against a profile, which is NOT what is wanted here).
- `site-scraping-scripts/common.py`, `sources.py`: the shared job table and the source registry.
- `site-scraping-scripts/sample_data/`: real adverts and a real CV (see below), in the same layouts as the live files.

## Rules
- Python 3.11, standard library only. Do not `pip install` anything into the project.
- Never delete job rows. Never overwrite the script score. New output goes in a new table or file.
- Job ids are only unique within a source. The score tables use the site name (`prosple`); some other tables use a label. Check before joining.

## The data
- `sample_data/<site>/*.sqlite`: 120 real job adverts per site (targetjobs, prosple, civilservice) in the real 12-column `jobs` layout. `raw_record` is blanked and email addresses and phone numbers in adverts are removed.
- `sample_data/relevance/scores_<site>.sqlite`: the script scorer's real output for those same jobs.
- `sample_data/cv.json`, `sample_data/master_profile.md`: a real CV and profile. Name, email, phone and links are swapped for a placeholder person (Alex Taylor). Everything else is unchanged.
- `sample_data/user_data/user.sqlite`: the real ratings layout, empty.
