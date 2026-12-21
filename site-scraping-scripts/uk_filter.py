"""UK / Not UK / Unclear label for every job, from the location text only. One rule set for all sites.
Run:  python uk_filter.py        (adds/refreshes the `uk` column in jobs_browse.sqlite and prints counts per site)

Rules, in order, for each place in a location (places are split on ; | and newlines):
  1. a UK word (UK, United Kingdom, England, Scotland, Wales, Northern Ireland, Great Britain) -> UK
  2. a foreign country word                                                                     -> Not UK
  3. a bare place name: looked up in places LEARNED from the rows of rules 1 and 2 (e.g. "Staines" appears next to "UK").
     Used only when the place is (almost) always UK or (almost) always foreign in the data.
  A job is UK if ANY of its places is UK; Not UK if every place is Not UK; otherwise Unclear."""
import os
import re
import sqlite3
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "jobs_browse.sqlite")

UK_RE = re.compile(r"\b(uk|u\.k\.|united kingdom|great britain|gb|england|scotland|wales|northern ireland|"
                   r"eng|sct|wls|nir|britain)\b")
FOREIGN = """united states|usa|u.s.a.|u.s.|america|canada|mexico|brazil|argentina|chile|colombia|peru|uruguay|venezuela|
costa rica|panama|ecuador|bolivia|paraguay|guatemala|puerto rico|jamaica|bahamas|bermuda|cayman islands|
ireland|republic of ireland|france|germany|deutschland|spain|espana|españa|italy|italia|portugal|netherlands|nederland|
the netherlands|holland|belgium|belgique|belgie|luxembourg|switzerland|schweiz|suisse|austria|osterreich|österreich|
sweden|sverige|norway|norge|denmark|danmark|finland|suomi|iceland|poland|polska|czech republic|czechia|slovakia|
hungary|romania|bulgaria|greece|croatia|serbia|slovenia|estonia|latvia|lithuania|ukraine|russia|turkey|türkiye|cyprus|
malta|liechtenstein|jersey|guernsey|isle of man|gibraltar|
china|taiwan|japan|south korea|korea|malaysia|thailand|vietnam|indonesia|philippines|india|
pakistan|bangladesh|sri lanka|nepal|kazakhstan|uzbekistan|
australia|new zealand|fiji|
united arab emirates|uae|saudi arabia|qatar|kuwait|bahrain|oman|jordan|lebanon|israel|egypt|morocco|
tunisia|algeria|nigeria|ghana|kenya|south africa|ethiopia|tanzania|uganda|zambia|zimbabwe|mauritius|senegal|
afghanistan|iraq|iran|syria|yemen|libya|sudan|somalia|congo|mali|niger|chad|malawi|madagascar|haiti|cuba|dominican republic|honduras|el salvador|nicaragua|trinidad|barbados|albania|bosnia|north macedonia|moldova|belarus|georgia country|armenia|azerbaijan|mongolia|myanmar|cambodia|laos|brunei|papua new guinea|cote d'ivoire|côte d'ivoire|cameroon|rwanda|namibia|botswana|mozambique|angola""".replace("\n", "").split("|")
FOREIGN_RE = re.compile(r"\b(" + "|".join(re.escape(c.strip()) for c in FOREIGN if c.strip()) + r")\b")
SPLIT = re.compile(r"[;|\n]+")
ALPHA = re.compile(r"[^\W\d_]+")
MIN_SHARE = 0.75   # a bare place counts as UK / foreign when at least this share of its explicit rows say so
MIN_ROWS = 2


POSTCODE = re.compile(r"\b[a-z]{1,2}\d[a-z\d]?\s?(\d[a-z]{2})?\b")  # UK postcode, or just its first half (HX1, M14DZ, EC3M 6BL)
FULL_POSTCODE = re.compile(r"\b[a-z]{1,2}\d[a-z\d]?\s?\d[a-z]{2}\b")
CITY_FOREIGN = {"singapore", "hong kong", "dubai", "abu dhabi", "monaco", "macau", "doha", "tokyo", "shanghai", "beijing"}
STRONG_ROWS = 50   # a single word in free text must be this common, and ~always UK, to count


def segments(loc):
    return [s.strip() for s in SPLIT.split((loc or "").lower()) if s.strip()]


def parts_of(seg):
    return [p.strip() for p in re.split(r",|\s&\s|\s/\s", seg) if p.strip()]


def clean(part):
    """A place name with country words removed, letters only."""
    part = FOREIGN_RE.sub(" ", UK_RE.sub(" ", part))
    return " ".join(ALPHA.findall(part))


def explicit(seg):
    """'uk' / 'foreign' / None by country words (UK word or postcode anywhere; foreign country word in the LAST part)."""
    if UK_RE.search(seg) or FULL_POSTCODE.search(seg):
        return "uk"
    parts = parts_of(seg)
    if parts and FOREIGN_RE.search(parts[-1]):
        return "foreign"
    return None


def learn(locations):
    """locations: iterable of (location, count). Returns {place: [uk_rows, foreign_rows]}."""
    seen = defaultdict(lambda: [0, 0])
    for loc, n in locations:
        for seg in segments(loc):
            parts = parts_of(seg)
            e = explicit(seg)
            if e and len(parts) <= 3:   # long lists mix places: not trusted for learning
                for p in parts:
                    k = clean(p)
                    if k and len(k) > 2:
                        seen[k][0 if e == "uk" else 1] += n
    return seen


def known(place, seen, min_rows=MIN_ROWS):
    v = seen.get(place)
    if not v or v[0] + v[1] < min_rows:
        return None
    if v[0] >= MIN_SHARE * (v[0] + v[1]):
        return "uk"
    if v[1] >= MIN_SHARE * (v[0] + v[1]):
        return "foreign"
    return None


def part_label(part, seen):
    k = clean(part)
    if not k:
        return None
    if k in CITY_FOREIGN:
        return "foreign"
    w = k.split()
    best, best_rows = None, 0
    for n in range(len(w), 0, -1):      # the whole name, then its last words ("right formula london" -> "london")
        g = " ".join(w[-n:])
        e = known(g, seen)
        if e and sum(seen[g]) > best_rows:
            best, best_rows = e, sum(seen[g])
    return best


def segment_label(seg, seen):
    parts = parts_of(seg)
    e = explicit(seg)
    if e == "uk":
        return "uk"
    if e == "foreign" and len(parts) <= 3:
        return "foreign"
    labs = [part_label(p, seen) for p in parts]
    if "uk" in labs:
        return "uk"
    if e == "foreign":
        return "foreign"
    if labs and all(l == "foreign" for l in labs):   # one unknown part ("Washington, Tyne & Wear") -> not sure
        return "foreign"
    for w in ALPHA.findall(seg):        # free text: a very common, always-UK word anywhere
        v = seen.get(w)
        if v and v[0] >= STRONG_ROWS and v[0] >= 0.98 * (v[0] + v[1]):
            return "uk"
    return None


def classify(loc, seen):
    marks = [segment_label(s, seen) for s in segments(loc)]
    if "uk" in marks:
        return "UK"
    if marks and all(m == "foreign" for m in marks):
        return "Not UK"
    return "Unclear"


def apply(db=DB, verbose=True):
    con = sqlite3.connect(db)
    cols = [r[1] for r in con.execute("PRAGMA table_info(jobs)")]
    if "uk" not in cols:
        con.execute("ALTER TABLE jobs ADD COLUMN uk TEXT")
    locs = con.execute("SELECT location, COUNT(*) FROM jobs GROUP BY location").fetchall()
    seen = learn(locs)
    label = {loc: classify(loc, seen) for loc, _ in locs}
    con.execute("DROP TABLE IF EXISTS uk_map")
    con.execute("CREATE TABLE uk_map(loc TEXT PRIMARY KEY, uk TEXT) WITHOUT ROWID")
    con.executemany("INSERT INTO uk_map VALUES(?,?)", [(k if k is not None else "", v) for k, v in label.items()])
    con.execute("UPDATE jobs SET uk=(SELECT uk FROM uk_map WHERE loc=COALESCE(jobs.location,''))")
    con.execute("DROP TABLE uk_map")
    con.execute("CREATE INDEX IF NOT EXISTS ix_uk ON jobs(uk)")
    con.commit()
    if verbose:
        print(f"{'site':22}{'UK':>9}{'Not UK':>9}{'Unclear':>9}")
        tot = Counter()
        for site, uk, n in con.execute("SELECT site, uk, COUNT(*) FROM jobs GROUP BY site, uk ORDER BY site"):
            tot[(site, uk)] = n
        for site in sorted({s for s, _ in tot}, key=lambda s: -sum(tot[(s, u)] for u in ("UK", "Not UK", "Unclear"))):
            print(f"{site:22}{tot[(site, 'UK')]:>9,}{tot[(site, 'Not UK')]:>9,}{tot[(site, 'Unclear')]:>9,}")
        print(f"{'ALL':22}" + "".join(f"{sum(v for (s, u), v in tot.items() if u == k):>9,}" for k in ("UK", "Not UK", "Unclear")))
    con.close()
    return label


if __name__ == "__main__":
    apply()
