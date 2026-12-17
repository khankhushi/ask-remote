#!/usr/bin/env python3
"""
Company radar: ranks companies by their best matching role, checks for recent funding,
and keeps track of founder emails and follow-ups.

    python3 radar.py fetch
    python3 radar.py top [-n 20]
    python3 radar.py show|draft|prep <company>
    python3 radar.py mark <company> <status> [--contact X] [--note X]
    python3 radar.py due
    python3 radar.py drill
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import html
import json
import os
import random
import re
import sqlite3
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROFILE_PATH = Path(os.environ.get("ASKREMOTE_PROFILE") or ROOT / "profile.json")
if not PROFILE_PATH.exists():
    sys.exit("No profile.json yet. Run:  cp profile.example.json profile.json  and edit it.")
PROFILE = json.loads(PROFILE_PATH.read_text())
LOC = PROFILE["location"]
FILTERS = PROFILE.get("filters", {})
WATCH = json.loads((ROOT / "watchlist.json").read_text())["companies"]
DB = ROOT / "data" / "radar.db"
UA = {"User-Agent": "Mozilla/5.0 (askremote)"}
NOW = dt.datetime.now(dt.timezone.utc)
TODAY = dt.date.today()
FOLLOWUP_DAYS = (4, 9)  # days after the first email


# Helpers
def get_json(url, timeout=25):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
            return json.load(r)
    except Exception as e:
        print(f"  ! {url[:90]} -> {e}", file=sys.stderr)
        return None


def strip_html(s):
    s = html.unescape(s or "")
    s = re.sub(r"<(br|p|li|/li|/p|h\d)[^>]*>", "\n", s, flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", " ", s))


def norm(name):
    n = re.sub(
        r"\b(inc|llc|ltd|gmbh|pvt|private|limited|technologies|labs|hq)\b\.?",
        "",
        (name or "").lower(),
    )
    return re.sub(r"[^a-z0-9]+", "", n) or (name or "").lower()


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def parse_date(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)):
            return dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, dt.timezone.utc)
        d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00").replace(" ", "T"))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


# Scoring
def location_fit(loc):
    """yes, maybe or no."""
    t = (loc or "").lower()
    if any(m in t for m in LOC["home_markers"]) or any(m in t for m in LOC["anywhere_markers"]):
        return "yes"
    if any(m in t for m in LOC["blocked_markers"]):
        return "no"
    if not t.strip() or any(m in t for m in LOC["maybe_markers"]):
        return "maybe"
    return "no"


def category(title):
    cats = PROFILE.get("categories") or {}
    for name, rx in cats.items():
        if re.search(rx, title, re.I) and name in PROFILE["proof_points"]:
            return name
    return next(iter(PROFILE["proof_points"]))


YEARS_RE = re.compile(
    r"(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?\+?\s*(?:years?|yrs?)\b(?=(.{0,80}))",
    re.I | re.S,
)
WORDNUM = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "ten": 10,
}


def required_years(desc):
    """The highest "N years" the text asks for, or None."""
    d = re.sub(
        r"\b(one|two|three|four|five|six|seven|eight|ten)\b(?=\s*\+?\s*(?:\(\d+\)\s*)?(?:years?|yrs?))",
        lambda m: str(WORDNUM[m.group(1).lower()]),
        desc or "",
        flags=re.I,
    )
    vals = []
    for m in YEARS_RE.finditer(d):
        y, after = float(m.group(1)), m.group(2).lower()
        before = d[max(0, m.start() - 60) : m.start()].lower()
        ctx = before + " " + after
        near = d[max(0, m.start() - 15) : m.start()].lower() + " " + after[:20]
        if y > 15 or re.search(
            r"founded|\bago\b|\bold\b|history|warrant|contract|duration|vesting|anniversar|over the (past|last)|in business",
            near,
        ):
            continue
        if re.search(
            r"experience|exp\b|working|background|track record|hands-on|professional|industry|in (a|an|the)? ?(data|sales|crm|marketing|software|engineering|role)",
            ctx,
        ):
            vals.append(y)
    return max(vals) if vals else None


# Tools we can spot in a job description. Concepts like ETL don't count.
TECH = {
    "sql": r"\bsql\b|postgres|mysql|t-sql|pl/sql|relational database",
    "python": r"\bpython\b|pandas|pyspark",
    "salesforce data cloud": r"data cloud|data 360|salesforce cdp|\bcdp module|customer 360 audiences",
    "salesforce marketing cloud": r"marketing cloud|\bsfmc\b|exacttarget|journey builder|email studio",
    "salesforce": r"\bsalesforce\b|sales cloud|service cloud",
    "tableau": r"\btableau\b",
    "google analytics": r"google analytics|\bga4\b",
    "html/css": r"\bhtml5?\b|\bcss\b",
    "figma": r"\bfigma\b",
    "ampscript": r"ampscript",
    "apex": r"\bapex\b",
    "lwc/visualforce": r"\blwc\b|lightning web|visualforce|aura components",
    "pardot": r"pardot|account engagement",
    "interaction studio": r"interaction studio|marketing cloud personalization",
    "hubspot": r"hubspot",
    "marketo": r"marketo",
    "braze": r"\bbraze\b",
    "zoho": r"\bzoho\b",
    "dynamics 365": r"dynamics 365|power platform|power apps",
    "power bi": r"power ?bi\b",
    "looker": r"\blooker\b",
    "dbt": r"\bdbt\b",
    "snowflake": r"snowflake",
    "databricks": r"databricks",
    "spark": r"\bspark\b",
    "airflow": r"airflow|luigi|prefect|dagster",
    "kafka": r"kafka|rabbitmq|kinesis|pub/sub",
    "bigquery": r"bigquery",
    "redshift": r"redshift",
    "aws": r"\baws\b|amazon web services|\bs3\b|\bglue\b|lambda",
    "gcp": r"\bgcp\b|google cloud",
    "azure": r"\bazure\b|synapse|data factory|\bfabric\b",
    "hadoop": r"hadoop|\bhive\b",
    "scala": r"\bscala\b",
    "java": r"\bjava\b",
    "javascript": r"javascript|typescript|node\.?js|react",
    "go": r"\bgolang\b",
    "docker/k8s": r"docker|kubernetes|\bk8s\b",
    "terraform": r"terraform",
    "informatica": r"informatica|talend|\bssis\b|\bhvr\b",
    "mulesoft": r"mulesoft",
    "sap": r"\bsap\b",
    "oracle": r"\boracle\b",
    "mongodb": r"mongodb|nosql",
    "r": r"\br\b(?= |,|/)",
    "n8n/make/zapier": r"\bn8n\b|\bmake\.com|\bmake\b(?=,| or)|zapier",
    "r-shiny": r"r-shiny|\bshiny\b",
    "segment": r"\bsegment\.(com|io)|twilio segment",
    "fivetran": r"fivetran|airbyte|stitch",
}
OPTIONAL_RE = re.compile(
    r"nice[- ]to[- ]have|good[- ]to[- ]have|preferred|bonus|\bplus\b|optional|is a plus|desirable|ideally",
    re.I,
)
SECTION_RE = re.compile(
    r"\n\s*(?:what we offer|benefits|perks|about us|about the company|why join|compensation)\b",
    re.I,
)


def stack_check(desc):
    """Returns (tools you have, required tools you don't)."""
    text = desc or ""
    cut = SECTION_RE.search(text)
    text = text[: cut.start()] if cut and cut.start() > 300 else text
    known = set(PROFILE["my_stack"])
    have, missing = set(), set()
    REQUIRED_HDR = re.compile(
        r"^\W*(requirements?|qualifications|required|must[- ]have|minimum|responsibilit|what you.ll (do|bring|need)|who you are|you have|key skills)",
        re.I,
    )
    opt_mode = False
    chunks = []
    for line in re.split(r"\n|(?<=[.;])\s", text):
        if not line.strip():
            continue
        if REQUIRED_HDR.search(line) and not OPTIONAL_RE.search(line[:60]):
            opt_mode = False
        m = OPTIONAL_RE.search(line)
        if m:
            chunks.append((line[: m.start()], opt_mode))
            chunks.append((line[m.start() :], True))
            opt_mode = True
        else:
            chunks.append((line, opt_mode))
    for line, optional in chunks:
        groups = re.findall(r"\(([^)]*)\)", line) + re.findall(
            r"(?:such as|e\.g\.?|including|like)\s+([^.;]+)", line, re.I
        )
        grouped = set()
        for g in groups:
            techs = {k for k, rx in TECH.items() if re.search(rx, g, re.I)}
            if len(techs) > 1:
                grouped |= techs
                hit = techs & known
                if hit:
                    have |= hit
                elif not optional:
                    missing.add(" or ".join(sorted(techs)))
        for k, rx in TECH.items():
            if k in grouped or not re.search(rx, line, re.I):
                continue
            if k in known:
                have.add(k)
            elif not optional:
                mm = re.search(rx, line, re.I)
                win = line[max(0, mm.start() - 35) : mm.end() + 35]
                if re.search(r"\bor\b|/", win) and any(
                    re.search(TECH[t], win, re.I) for t in known
                ):
                    continue  # e.g. "Python or R" and you know Python
                missing.add(k)
    # drop alternatives you already cover
    missing = {m for m in missing if not (set(m.split(" or ")) & have)}
    return sorted(have), sorted(missing)


def title_excluded(title, desc=""):
    ex, keep = FILTERS.get("exclude_titles"), FILTERS.get("keep_titles")
    if not ex:
        return False
    m = re.search(r"seniority: (\w+)", (desc or "").lower())
    hit = re.search(ex, title or "", re.I) or (m and re.search(ex, m.group(1), re.I))
    return bool(hit) and not (keep and re.search(keep, title or "", re.I))


def score_job(title, desc, loc_fit, startup, posted):
    t, d = title.lower(), (desc or "").lower()
    reasons = []
    hits = [(k, w) for k, w in PROFILE["title_weights"].items() if k in t]
    if not hits or max(w for _, w in hits) < 10:
        return None, []
    k, w = max(hits, key=lambda x: x[1])
    score = w
    reasons.append(f"title:{k}")
    skills = [s for s in PROFILE["skill_keywords"] if re.search(r"\b" + re.escape(s) + r"\b", d)]
    score += min(30, 3 * len(skills))
    if skills:
        reasons.append("skills:" + ",".join(skills[:8]))
    exp = PROFILE["experience_years"]
    if title_excluded(title, desc):
        return None, []
    need = required_years(title + " experience. " + (desc or ""))
    if need is not None:
        if need > FILTERS.get("max_years_stretch", 99):
            return None, []
        if need <= exp + 0.5:
            score += 12
            reasons.append(f"asks {need:g}y: fits")
        else:
            score -= 8
            reasons.append(f"asks {need:g}y: stretch")
    elif (
        re.search(r"\b(junior|associate|entry|graduate|fresher|i)\b", t) or "seniority: entry" in d
    ):
        score += 8
        reasons.append("junior/entry")
    else:
        reasons.append("years not stated")
    have, missing = stack_check(title + "\n" + (desc or ""))
    if len(have) < FILTERS.get("min_stack_overlap", 0) or len(missing) > FILTERS.get(
        "max_missing_tech", 99
    ):
        return None, []
    score += 6 * len(have) - 10 * len(missing)
    reasons.append(
        "stack:"
        + ",".join(have)
        + (" | MISSING:" + ",".join(missing) if missing else " | full match")
    )
    if posted is None or (NOW - posted).days > FILTERS.get("max_age_days", 30):
        return None, []
    if loc_fit == "yes":
        score += 15
        reasons.append("home country/worldwide ok")
    if loc_fit == "no":
        score -= 100
    if startup:
        score += 8
        reasons.append("startup")
    if posted and (NOW - posted).days <= 7:
        score += 5
        reasons.append("fresh")
    return score, reasons


# Sources
def src_remotive():
    out = []
    for q in PROFILE["search_queries"]:
        d = (
            get_json(
                "https://remotive.com/api/remote-jobs?limit=100&search=" + urllib.parse.quote(q)
            )
            or {}
        )
        for j in d.get("jobs", []):
            out.append(
                dict(
                    id=f"remotive:{j['id']}",
                    source="Remotive",
                    company=j["company_name"],
                    title=j["title"],
                    location=j.get("candidate_required_location", ""),
                    url=j["url"],
                    desc=strip_html(j.get("description")),
                    posted=j.get("publication_date"),
                )
            )
    return out


def src_remoteok():
    d = get_json("https://remoteok.com/api") or []
    return [
        dict(
            id=f"remoteok:{j['id']}",
            source="RemoteOK",
            company=j.get("company", ""),
            title=j.get("position", ""),
            location=j.get("location", ""),
            url=j.get("url", ""),
            desc=strip_html(j.get("description")) + " " + " ".join(j.get("tags", [])),
            posted=j.get("date"),
        )
        for j in d[1:]
        if isinstance(j, dict) and j.get("position")
    ]


def src_himalayas():
    out = []
    for q in PROFILE["search_queries"]:
        for sen, page in (("Entry-level", 1), ("Mid-level", 1), ("Mid-level", 2)):
            d = (
                get_json(
                    f"https://himalayas.app/jobs/api/search?country={urllib.parse.quote(LOC['home_country'])}&seniority={sen}&page={page}&q="
                    + urllib.parse.quote(q)
                )
                or {}
            )
            for j in d.get("jobs", []):
                locs = j.get("locationRestrictions") or []
                home = LOC["home_country"]
                loc = "Worldwide" if not locs else (home if home in locs else ", ".join(locs))
                out.append(
                    dict(
                        id=f"himalayas:{j.get('guid') or j.get('applicationLink') or j['title'] + j['companyName']}",
                        source="Himalayas",
                        company=j["companyName"],
                        title=j["title"],
                        location=loc,
                        url=j.get("applicationLink")
                        or f"https://himalayas.app/companies/{j.get('companySlug')}",
                        desc=strip_html(j.get("description") or j.get("excerpt"))
                        + "\nSeniority: "
                        + ", ".join(j.get("seniority") or []),
                        posted=j.get("pubDate"),
                    )
                )
    return out


def src_jobicy():
    out = []
    for tag in PROFILE.get("jobicy_tags") or ("data", "data-engineer", "engineering", "marketing"):
        d = get_json(f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={tag}") or {}
        for j in d.get("jobs", []):
            out.append(
                dict(
                    id=f"jobicy:{j['id']}",
                    source="Jobicy",
                    company=j["companyName"],
                    title=html.unescape(j["jobTitle"]),
                    location=j.get("jobGeo", ""),
                    url=j["url"],
                    desc=strip_html(j.get("jobDescription")),
                    posted=j.get("pubDate"),
                )
            )
    return out


def src_hn():
    """Latest "Ask HN: Who is hiring?" thread."""
    d = (
        get_json(
            "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=5"
        )
        or {}
    )
    story = next((h for h in d.get("hits", []) if "who is hiring" in h["title"].lower()), None)
    if not story:
        return []
    thread = get_json(f"https://hn.algolia.com/api/v1/items/{story['objectID']}", timeout=60) or {}
    out = []
    for c in thread.get("children", []):
        text = strip_html(c.get("text"))
        if not text or "remote" not in text.lower():
            continue
        head = text.strip().split("\n")[0][:220]
        company = head.split("|")[0].strip()[:60]
        emails = [e.rstrip(".") for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", text)]
        out.append(
            dict(
                id=f"hn:{c['id']}",
                source="HN Who's Hiring",
                company=company,
                title=head,
                location=head,
                url=f"https://news.ycombinator.com/item?id={c['id']}",
                desc=text,
                posted=c.get("created_at"),
                contact=(emails[0] if emails else "")
                + (f" (HN: {c.get('author')})" if c.get("author") else ""),
                startup=True,
            )
        )
    return out


def src_watchlist():
    def one(w):
        a, s, rows = w["ats"], w["slug"], []
        if a == "greenhouse":
            d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs?content=true") or {}
            for j in d.get("jobs", []):
                rows.append(
                    (
                        j["id"],
                        j["title"],
                        (j.get("location") or {}).get("name", ""),
                        j["absolute_url"],
                        strip_html(j.get("content")),
                        j.get("first_published") or j.get("updated_at"),
                    )
                )
        elif a == "lever":
            for j in get_json(f"https://api.lever.co/v0/postings/{s}?mode=json") or []:
                cat = j.get("categories") or {}
                loc = cat.get("location", "") + (
                    " remote" if j.get("workplaceType") == "remote" else ""
                )
                rows.append(
                    (
                        j["id"],
                        j["text"],
                        loc,
                        j["hostedUrl"],
                        j.get("descriptionPlain", ""),
                        j.get("createdAt"),
                    )
                )
        elif a == "ashby":
            d = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{s}") or {}
            for j in d.get("jobs", []):
                loc = (
                    j.get("location", "")
                    + " "
                    + " ".join(x.get("location", "") for x in j.get("secondaryLocations", []))
                )
                if j.get("isRemote") and "remote" not in loc.lower():
                    loc += " remote"
                rows.append(
                    (
                        j["id"],
                        j["title"],
                        loc,
                        j.get("jobUrl", ""),
                        j.get("descriptionPlain", ""),
                        j.get("publishedAt"),
                    )
                )
        return w, rows

    out, sizes = [], {}
    with cf.ThreadPoolExecutor(12) as ex:
        for w, rows in ex.map(one, WATCH):
            sizes[w["name"]] = len(rows)
            for jid, title, loc, url, desc, posted in rows:
                out.append(
                    dict(
                        id=f"{w['ats']}:{w['slug']}:{jid}",
                        source=f"{w['name']} careers",
                        company=w["name"],
                        title=title,
                        location=loc,
                        url=url,
                        desc=desc,
                        posted=posted,
                        startup=w["tier"] == "startup",
                        why=w["why"],
                    )
                )
    return out, sizes


# Database
def db():
    DB.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.executescript(
        """
    create table if not exists jobs(id text primary key, source text, company text, ckey text, title text,
      location text, loc_fit text, url text, description text, posted text, score int, reasons text,
      first_seen text, last_seen text);
    create table if not exists companies(ckey text primary key, name text, status text default 'new',
      contact text default '', why text default '', open_roles int default 0, funding text default '',
      funding_url text default '', signals_checked text default '', emailed_on text default '',
      followups int default 0, notes text default '', updated text);
    """
    )
    return c


def upsert(c, j, open_roles):
    posted = parse_date(j.get("posted"))
    fit = location_fit(j["location"])
    score, reasons = score_job(j["title"], j["desc"], fit, j.get("startup"), posted)
    if score is None:
        c.execute("delete from jobs where id=?", (j["id"],))
        return False
    ckey = norm(j["company"])
    now = NOW.isoformat(timespec="seconds")
    c.execute(
        """insert into jobs values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
      on conflict(id) do update set score=excluded.score, reasons=excluded.reasons, last_seen=excluded.last_seen,
      loc_fit=excluded.loc_fit""",
        (
            j["id"],
            j["source"],
            j["company"],
            ckey,
            j["title"][:300],
            j["location"][:200],
            fit,
            j["url"],
            j["desc"][:20000],
            posted.isoformat() if posted else "",
            score,
            "; ".join(reasons),
            now,
            now,
        ),
    )
    c.execute(
        "insert or ignore into companies(ckey,name,updated) values(?,?,?)",
        (ckey, j["company"], now),
    )
    if j.get("contact"):
        c.execute(
            "update companies set contact=? where ckey=? and contact=''", (j["contact"], ckey)
        )
    if j.get("why"):
        c.execute("update companies set why=? where ckey=?", (j["why"], ckey))
    if j["company"] in open_roles:
        c.execute(
            "update companies set open_roles=? where ckey=?", (open_roles[j["company"]], ckey)
        )
    return True


def funding_signal(name):
    """Looks for a funding headline about the company on HN in the last year."""
    since = int((NOW - dt.timedelta(days=365)).timestamp())
    for q in (f"{name} raises", f"{name} funding", f"{name} series"):
        d = (
            get_json(
                "https://hn.algolia.com/api/v1/search?tags=story&hitsPerPage=10&numericFilters=created_at_i>"
                f"{since}&query=" + urllib.parse.quote(q)
            )
            or {}
        )
        for h in d.get("hits", []):
            t = h.get("title") or ""
            if re.search(r"\b" + re.escape(name.lower()) + r"\b", t.lower()) and re.search(
                r"rais|fund|series [a-e]|seed|\$\d+", t, re.I
            ):
                return (
                    f"{t} ({h['created_at'][:10]})",
                    h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
                )
    return "", ""


def best_rows(c, n=None, include_skipped=False):
    q = (
        """select co.*, j.title, j.url, j.score, j.reasons, j.location, j.loc_fit, j.source, j.posted,
             (select count(*) from jobs j2 where j2.ckey=co.ckey and j2.score>0) as matches
           from companies co join jobs j on j.id = (select id from jobs j3 where j3.ckey=co.ckey order by score desc limit 1)
           where j.score > 0 """
        + ("" if include_skipped else "and co.status not in ('skip','rejected') ")
        + "order by j.score desc"
        + (f" limit {int(n)}" if n else "")
    )
    return c.execute(q).fetchall()


# Commands
def cmd_fetch(a):
    c = db()
    print("Fetching sources...")
    sizes = {}
    jobs = []
    with cf.ThreadPoolExecutor(6) as ex:
        futs = {
            ex.submit(f): f.__name__
            for f in (src_remotive, src_remoteok, src_himalayas, src_jobicy, src_hn, src_watchlist)
        }
        for f in cf.as_completed(futs):
            r = f.result()
            if futs[f] == "src_watchlist":
                r, sizes = r
            print(f"  {futs[f][4:]:<10} {len(r):>5} postings")
            jobs += r
    seen, kept = set(), 0
    for j in jobs:
        if j["id"] in seen:
            continue
        seen.add(j["id"])
        kept += upsert(c, j, sizes)
    c.commit()
    print(f"Kept {kept} relevant postings.")
    # funding checks are cached for a week
    top = best_rows(c, a.signals)
    stale = [
        r
        for r in top
        if not r["signals_checked"]
        or (TODAY - dt.date.fromisoformat(r["signals_checked"])).days > 7
    ]
    if stale:
        print(f"Checking funding signals for {len(stale)} companies...")
        with cf.ThreadPoolExecutor(6) as ex:
            for r, (f, u) in zip(stale, ex.map(lambda r: funding_signal(r["name"]), stale)):
                c.execute(
                    "update companies set funding=?, funding_url=?, signals_checked=? where ckey=?",
                    (f, u, TODAY.isoformat(), r["ckey"]),
                )
        c.commit()
    write_report(c)
    cmd_top(argparse.Namespace(n=15))
    print(f"\nFull report: {ROOT / 'report.html'}")


def cmd_top(a):
    c = db()
    for i, r in enumerate(best_rows(c, a.n), 1):
        flag = "$" if r["funding"] else " "
        print(
            f"{i:>2}. {r['score']:>3} {flag} {r['name'][:24]:<24} [{r['status']}] {r['title'][:70]}"
        )
        print(f"         {r['loc_fit']:<5} {r['location'][:40]:<40} {r['source']}  {r['url']}")


def find_company(c, name):
    rows = c.execute(
        "select * from companies where ckey=? or lower(name) like ?",
        (norm(name), f"%{name.lower()}%"),
    ).fetchall()
    if not rows:
        sys.exit(f"No company matching '{name}'. Run `top` to see names.")
    return rows[0]


def cmd_show(a):
    c = db()
    co = find_company(c, a.company)
    print(f"{co['name']}  status={co['status']}  contact={co['contact'] or '-'}")
    print(
        f"why: {co['why'] or '-'}\nfunding: {co['funding'] or 'none found on HN'} {co['funding_url']}"
    )
    print(f"open roles on their board: {co['open_roles'] or '?'}\n")
    for j in c.execute(
        "select * from jobs where ckey=? and score>0 order by score desc", (co["ckey"],)
    ):
        print(
            f"{j['score']:>3} {j['title'][:80]}\n    {j['location'][:60]} | {j['reasons']}\n    {j['url']}"
        )


def founder_links(name):
    q = urllib.parse.quote
    return [
        f"LinkedIn: https://www.linkedin.com/search/results/people/?keywords={q(name + ' founder')}",
        f"Google:   https://www.google.com/search?q={q(chr(34) + name + chr(34) + ' founder OR CEO OR cofounder')}",
        f"X:        https://x.com/search?q={q(name + ' founder')}&f=user",
        f"Funding:  https://www.google.com/search?q={q(name + ' raises funding 2026')}",
    ]


def cmd_draft(a):
    c = db()
    co = find_company(c, a.company)
    j = c.execute(
        "select * from jobs where ckey=? order by score desc limit 1", (co["ckey"],)
    ).fetchone()
    cat = category(j["title"])
    p1, p2 = PROFILE["proof_points"][cat]
    role = (
        re.split(r"\s*[|(–-]\s*", j["title"])[0].strip()
        if j["source"] != "HN Who's Hiring"
        else "the role you posted on HN"
    )
    hook = "[LINE 1: one specific thing they shipped or said recently, and why it made you write]"
    gh = PROFILE["links"]["github"]
    FIRST = PROFILE["name"].split()[0]
    body = f"""Subject: {role} · {PROFILE['outreach']['subject_hook']}

Hi [founder first name],

{hook}
{p1}
{p2}
Proof: {gh} [swap in the most relevant repo, or a 1-page doc on how you'd approach their problem]
Open to a 15 min call this week?

{FIRST}
{PROFILE['links']['linkedin']}"""
    fu1 = f"""Hi [name], bumping this in case it got buried. Happy to send a 2-minute Loom on how I'd approach [their specific problem] if that's useful.

{FIRST}"""
    fu2 = f"""Hi [name], last nudge from me. If {role} isn't the right fit right now, I'd still love to hear who on your team owns {PROFILE['outreach']['domain']}, and I'll leave it there.

{FIRST}"""
    out = ROOT / "outreach" / f"{slugify(co['name'])}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        f"""# {co['name']}: outreach

- **Best match:** [{j['title']}]({j['url']}) · score {j['score']} · {j['location']}
- **Why them:** {co['why'] or j['reasons']}
- **Growth check:** {co['funding'] or 'no funding news found on HN; check Crunchbase/LinkedIn headcount manually'} {co['funding_url']}
- **Open roles on their board:** {co['open_roles'] or '?'}
- **Known contact:** {co['contact'] or 'none yet: find the founder (links below)'}

## Find the founder
{chr(10).join('- ' + l for l in founder_links(co['name']))}

## Email (5 lines, send from your personal Gmail)
```
{body}
```

## Follow-up 1 (send on day {FOLLOWUP_DAYS[0]}, reply in the same thread)
```
{fu1}
```

## Follow-up 2 (send on day {FOLLOWUP_DAYS[1]})
```
{fu2}
```

After sending: `python3 radar.py mark "{co['name']}" emailed --contact "<name/email>"`
"""
    )
    c.execute(
        "update companies set status=case when status='new' then 'shortlisted' else status end where ckey=?",
        (co["ckey"],),
    )
    c.commit()
    print(out)


def cmd_mark(a):
    c = db()
    co = find_company(c, a.company)
    sets, vals = ["status=?", "updated=?"], [a.status, NOW.isoformat(timespec="seconds")]
    if a.status == "emailed":
        if co["status"] == "emailed":  # emailed twice = follow-up
            sets.append("followups=followups+1")
        else:
            sets.append("emailed_on=?")
            vals.append(TODAY.isoformat())
    if a.contact:
        sets.append("contact=?")
        vals.append(a.contact)
    if a.note:
        sets.append("notes=notes || ?")
        vals.append(f"[{TODAY}] {a.note}\n")
    c.execute(f"update companies set {', '.join(sets)} where ckey=?", (*vals, co["ckey"]))
    c.commit()
    print(f"{co['name']} -> {a.status}")


def cmd_due(a):
    c = db()
    rows = c.execute("select * from companies where status='emailed' and emailed_on!=''").fetchall()
    any_due = False
    for r in rows:
        days = (TODAY - dt.date.fromisoformat(r["emailed_on"])).days
        n = r["followups"]
        if n < len(FOLLOWUP_DAYS) and days >= FOLLOWUP_DAYS[n]:
            any_due = True
            print(
                f"- {r['name']}: follow-up #{n + 1} due (emailed {days} days ago, contact {r['contact'] or '?'})"
                f"\n   text: outreach/{slugify(r['name'])}.md, then run: radar.py mark \"{r['name']}\" emailed"
            )
        elif n >= len(FOLLOWUP_DAYS) and days >= FOLLOWUP_DAYS[-1] + 7:
            print(f"- {r['name']}: no reply after 2 follow-ups. Mark it `skip` and move on.")
    sent = c.execute(
        "select count(*) from companies where status in ('emailed','replied','interview','offer')"
    ).fetchone()[0]
    print(
        ("" if any_due else "No follow-ups due today.\n")
        + f"Founders contacted so far: {sent}/10 target."
    )


def cmd_prep(a):
    c = db()
    co = find_company(c, a.company)
    j = c.execute(
        "select * from jobs where ckey=? order by score desc limit 1", (co["ckey"],)
    ).fetchone()
    desc = j["description"] or ""
    lines = [l.strip(" -•*\t") for l in desc.split("\n") if 25 < len(l.strip()) < 300]
    bank = PROFILE["skills_bank"]
    pairs, used = [], set()
    for l in lines:
        ll = l.lower()
        for k, v in bank.items():
            if k not in used and re.search(r"\b" + re.escape(k) + r"\b", ll):
                pairs.append((l, v))
                used.add(k)
                break
        if len(pairs) == 10:
            break
    skills_md = (
        "\n".join(
            f"{i}. **They want:** {req}\n   **You:** {you}" for i, (req, you) in enumerate(pairs, 1)
        )
        or "_No JD text captured. Paste the JD below and match it by hand._"
    )
    story = "\n".join(f"{i}. {s}" for i, s in enumerate(PROFILE["story"], 1))
    out = ROOT / "prep" / f"{slugify(co['name'])}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        f"""# Interview prep: {co['name']}, {j['title']}
JD: {j['url']}

## Research (1 hour the night before, 15 min refresh right before)
- [ ] What they shipped in the last 90 days (changelog, blog, founder's X/LinkedIn)
- [ ] Funding / growth: {co['funding'] or 'check Crunchbase + LinkedIn headcount'}
- [ ] Who you're meeting: their background, anything they've posted
- [ ] **Take-home or final round only:** 3 competitors in detail (pricing, positioning, where {co['name']} wins)

## Opening: set the agenda (use when the interviewer is drifting)
> "I want to be mindful of your time. Would it work if I walked through how my experience lines up with the role,
> heard a bit about your vision for it, and saved my questions for the end?"

## Your story, in order
{story}

## Skills mapped to the JD ({len(pairs)} found: talk to exactly these, no extras)
{skills_md}

## 4 questions to ask (specific, slightly obscure; no team-structure or culture questions)
1. [About their product or data: a hard problem only someone inside would know about]
2. [About a recent launch / tradeoff you read about]
3. [About what this role owns in the first 90 days vs. what's still unsolved]
4. [Something only someone who read their docs/changelog would ask]
{'5. (Values-driven company only) "Why did you choose to join ' + co['name'] + '?"' }

## In the room
- Sit back, speak casually, stay controlled. Aim for at least 2 genuine laughs.
- They need someone good as much as you need the job: you're there to figure out fit too.
- Rejection after a great interview happens. Log it (`mark "{co['name']}" rejected`) and keep going.

## Notes
"""
    )
    print(out)


TOPICS = [
    "the last thing you bought online and why",
    "why maps apps get you lost",
    "a skill everyone should learn by 25",
    "what your city does better than any other",
    "why meetings run long",
    "explain your job to a ten-year-old",
    "a product you'd kill and why",
    "the worst advice you've followed",
    "how you'd fix airport security lines",
    "your favourite dashboard",
    "if spreadsheets disappeared tomorrow",
    "the best tool you use that nobody knows about",
    "a mistake you made at work and what changed after",
    "the perfect playlist for debugging",
]


def cmd_drill(a):
    print(
        f"Topic: {random.choice(TOPICS)}\nTalk for 3 minutes. Pick a point, give an example, land a conclusion."
    )


# Report
def write_report(c):
    rows = best_rows(c, 150)
    e = html.escape
    trs = "\n".join(
        f"""<tr class="{e(r['status'])}"><td class="num">{r['score']}</td><td><b>{e(r['name'])}</b>
<div class="sub">{e(r['why'] or '')}</div></td><td><a href="{e(r['url'])}" target="_blank">{e(r['title'][:110])}</a>
<div class="sub">{e(r['reasons'] or '')}</div></td><td>{e(r['location'][:50])}<div class="sub fit-{r['loc_fit']}">{r['loc_fit']}</div></td>
<td>{('<a href="' + e(r['funding_url']) + '" target="_blank">Funded: ' + e(r['funding'][:70]) + '</a>') if r['funding'] else ''}
<div class="sub">{r['open_roles'] or ''}{' open roles' if r['open_roles'] else ''}</div></td>
<td>{e(r['contact'] or '')}</td><td>{e(r['status'])}</td><td class="sub">{e(r['source'])}</td></tr>"""
        for r in rows
    )
    (ROOT / "report.html").write_text(
        f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Company radar</title><style>
:root{{--bg:#fbfaf7;--fg:#1d1d1b;--mut:#6b6a66;--line:#e6e3dc;--acc:#1f5fbf;--ok:#1d7a46;--warn:#a35d00}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151514;--fg:#ecebe6;--mut:#9c9a93;--line:#2c2b28;--acc:#7fb0ff;--ok:#5fcf8f;--warn:#f0a94a}}}}
body{{background:var(--bg);color:var(--fg);font:14px/1.45 -apple-system,system-ui,sans-serif;margin:0;padding:24px 16px}}
h1{{font-size:22px;margin:0 0 4px}} p{{color:var(--mut);margin:0 0 16px}} a{{color:var(--acc);text-decoration:none}}
.wrap{{overflow-x:auto}} table{{border-collapse:collapse;width:100%;min-width:900px}}
th,td{{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line)}} th{{font-size:12px;color:var(--mut)}}
.num{{font-variant-numeric:tabular-nums;font-weight:600}} .sub{{font-size:12px;color:var(--mut)}}
.fit-yes{{color:var(--ok)}} .fit-maybe{{color:var(--warn)}} tr.emailed td,tr.replied td,tr.interview td{{background:color-mix(in srgb,var(--acc) 8%,transparent)}}
</style></head><body><h1>Company radar</h1><p>Updated {NOW:%d %b %Y %H:%M} UTC. Best role per company, {len(rows)} companies.
Growth shows funding news from the last 12 months.</p><div class="wrap"><table><tr><th>Score</th><th>Company</th><th>Best match</th>
<th>Location</th><th>Growth</th><th>Contact</th><th>Status</th><th>Source</th></tr>{trs}</table></div></body></html>"""
    )


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    s = p.add_subparsers(dest="cmd", required=True)
    f = s.add_parser("fetch")
    f.add_argument("--signals", type=int, default=30, help="companies to check for funding")
    t = s.add_parser("top")
    t.add_argument("-n", type=int, default=20)
    for name in ("show", "draft", "prep"):
        s.add_parser(name).add_argument("company")
    m = s.add_parser("mark")
    m.add_argument("company")
    m.add_argument(
        "status",
        choices=[
            "new",
            "shortlisted",
            "emailed",
            "replied",
            "interview",
            "offer",
            "rejected",
            "skip",
        ],
    )
    m.add_argument("--contact")
    m.add_argument("--note")
    s.add_parser("due")
    s.add_parser("drill")
    a = p.parse_args()
    globals()["cmd_" + a.cmd](a)


if __name__ == "__main__":
    main()
