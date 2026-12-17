#!/usr/bin/env python3
"""
Daily pipeline: find roles, build resumes, write apply kits.

    python3 daily.py find | resumes | kits | all
    python3 daily.py applied "Company" [--status S] [--channel C] [--remote-ask A]
    python3 daily.py apps

Settings live in profile.json. Pages are written to output/ (or $ASKREMOTE_OUT).
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import urllib.request
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import radar  # noqa: E402
import pitch  # noqa: E402

PROFILE = radar.PROFILE
LOC = PROFILE["location"]
FILTERS = PROFILE.get("filters", {})
RES = PROFILE.get("resume", {})
DATA = HERE / "data"
OUT = Path(os.environ.get("ASKREMOTE_OUT") or HERE / "output").expanduser()
WORK = HERE / "work"


def _path(p):
    p = Path(p).expanduser()
    return p if p.is_absolute() else HERE / p


TEMPLATE = _path(RES.get("template_tex", "templates/resume.example.tex"))
PDF_STEM = RES.get("pdf_name") or re.sub(r"\W+", "_", PROFILE["name"]).strip("_") + "_Resume"
BODY_MARKER = RES.get("body_marker", "%-----------SUMMARY")
PDFLATEX = (
    os.environ.get("PDFLATEX")
    or shutil.which("pdflatex")
    or next(
        (str(p) for p in sorted(Path.home().glob("Library/TinyTeX/bin/*/pdflatex"))), "pdflatex"
    )
)
SEEN = DATA / "seen.json"
PICKS = PROFILE.get("daily", {}).get("picks_per_day", 5)
MAX_AGE_DAYS = FILTERS.get("max_age_days", 30)
MAX_YEARS = FILTERS.get("max_years_asked", 99)
MAX_CANDIDATES = 70
MY_TZ = LOC.get("timezone")  # e.g. Europe/Lisbon
FLEX_HOURS = LOC.get("flex_hours", [8, 20])  # can go past 24

TODAY = dt.date.today().isoformat()
LOG = DATA / "logs" / f"{TODAY}.log"


def log(*a):
    msg = " ".join(str(x) for x in a)
    print(msg, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(msg + "\n")


def slug(s, n=50):
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:n].strip("-") or "x"


def visible_dir(company, title, found):
    name = f"{found} {company} – {title}"
    name = re.sub(r"[/:\\|]+", "-", re.sub(r"\s+", " ", name)).strip()[:110].rstrip(" -–")
    return OUT / name


def all_picks(date=None):
    metas = []
    for f in WORK.glob("*/*/meta.json"):
        m = json.loads(f.read_text())
        if date is None or m.get("found") == date:
            metas.append((f.parent, m))
    metas.sort(key=lambda x: (x[1]["found"], x[1].get("score") or 0), reverse=True)
    return metas


# bullets containing these are left out of the resume
_NEVER = [x for x in RES.get("never_mention", []) if x.strip()]
EXCLUDE_RE = (
    re.compile("|".join(re.escape(x) for x in _NEVER), re.I) if _NEVER else re.compile(r"(?!x)x")
)


# Step 1: find
NICHE_RE = re.compile(PROFILE.get("niche_regex") or r"(?!x)x", re.I)


def fetch_all():
    srcs = [
        radar.src_remotive,
        radar.src_remoteok,
        radar.src_himalayas,
        radar.src_jobicy,
        radar.src_hn,
        radar.src_watchlist,
        src_yc,
    ]
    # off by default: LinkedIn's terms don't allow automated collection
    if LI.get("enabled"):
        srcs.append(src_linkedin)
    jobs = []
    with cf.ThreadPoolExecutor(8) as ex:
        for f, r in zip(srcs, ex.map(safe_src, srcs)):
            r = r[0] if isinstance(r, tuple) else r
            log(f"  {f.__name__}: {len(r)} postings")
            jobs += r
    return jobs


def safe_src(f):
    try:
        return f()
    except Exception as e:
        log(f"  source {f.__name__} failed: {e}")
        return []


# LinkedIn and YC take a bit more work than the JSON feeds in radar.py
UA = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}


def get_text(url, timeout=25, tries=1, must=None):
    """LinkedIn drops about every other request, so retry when the page is empty or missing `must`."""
    for i in range(tries):
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=UA), timeout=timeout
            ) as r:
                s = r.read().decode("utf-8", "replace")
            if s and (must is None or must in s):
                return s
        except Exception:
            pass
        if i < tries - 1:
            time.sleep(2 + 2 * i)
    return ""


def title_weight(t):
    tl = (t or "").lower()
    return max([wt for k, wt in radar.PROFILE["title_weights"].items() if k in tl] or [0])


def worth_detail(title):
    return (
        title_weight(title) >= 10
        or bool(NICHE_RE.search(title or ""))
        or bool(
            re.search(
                r"forward deploy|\bai engineer|artificial intelligence engineer|gen ?ai engineer",
                title or "",
                re.I,
            )
        )
    )


LI = PROFILE.get("linkedin", {})
LI_QUERIES = LI.get("queries") or PROFILE["search_queries"][:9]
LI_LOCATION = LI.get("location") or LOC["home_country"]


def src_linkedin(max_detail=45):
    """Last week's LinkedIn jobs in your country, searched twice: remote only, then everything."""
    found = {}
    for q in LI_QUERIES:
        for remote in (True, False):
            url = (
                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords="
                + quote(q)
                + "&location="
                + quote(LI_LOCATION)
                + "&f_TPR=r604800&start=0"
                + ("&f_WT=2" if remote else "")
            )
            page = get_text(url, tries=3, must="<li>")
            time.sleep(0.8)
            for card in page.split("<li>")[1:]:
                jid = re.search(r"jobPosting:(\d+)", card)
                title = re.search(r'base-search-card__title">\s*(.*?)\s*<', card, re.S)
                comp = re.search(r'base-search-card__subtitle">.*?>\s*(.*?)\s*<', card, re.S)
                loc = re.search(r'job-search-card__location">\s*(.*?)\s*<', card, re.S)
                when = re.search(r'datetime="([\d-]+)"', card)
                if not (jid and title and comp):
                    continue
                loc = html.unescape(loc.group(1)) if loc else LI_LOCATION
                if (
                    LI_LOCATION.lower() not in loc.lower()
                ):  # a search in your country only returns jobs there
                    loc = f"{loc}, {LI_LOCATION}"
                j = found.get(jid.group(1))
                if j:
                    if remote and "Remote" not in j["location"]:
                        j["location"] = f"Remote ({loc})"
                    continue
                found[jid.group(1)] = dict(
                    id=f"linkedin:{jid.group(1)}",
                    source="LinkedIn",
                    company=html.unescape(comp.group(1)),
                    title=html.unescape(title.group(1)),
                    location=f"Remote ({loc})" if remote else loc,
                    url=f"https://www.linkedin.com/jobs/view/{jid.group(1)}",
                    desc="",
                    posted=when.group(1) if when else None,
                )
    jobs = [j for j in found.values() if worth_detail(j["title"])][:max_detail]

    def detail(j):
        s = get_text(
            f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{j['id'].split(':')[1]}",
            tries=4,
            must="show-more-less-html__markup",
        )
        time.sleep(0.5)
        m = re.search(r"show-more-less-html__markup[^>]*>(.*?)</div>", s, re.S)
        j["desc"] = radar.strip_html(m.group(1)) if m else ""
        crit = re.findall(r"description__job-criteria-text[^>]*>\s*([^<]+?)\s*<", s)
        if len(crit) > 1:
            j["type"] = crit[1]
        return j

    with cf.ThreadPoolExecutor(2) as ex:
        return [j for j in ex.map(detail, jobs) if j["desc"]]


YC = PROFILE.get("yc", {})
YC_PAGES = [
    f"{r}/{l}"
    for r in YC.get(
        "roles", ["software-engineer", "operations", "sales", "product", "data-science"]
    )
    for l in YC.get("locations", ["remote"])
]


def yc_props(url):
    m = re.search(r'data-page="([^"]+)"', get_text(url))
    return json.loads(html.unescape(m.group(1))).get("props", {}) if m else {}


def rel_date(s):
    """YC dates look like "9 months"."""
    m = re.match(r"(\d+)\s*(minute|hour|day|week|month|year)", s or "")
    if not m:
        return None
    days = (
        int(m.group(1))
        * {"minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30, "year": 365}[m.group(2)]
    )
    return (dt.date.today() - dt.timedelta(days=days)).isoformat()


def src_yc(max_detail=40):
    found = {}
    for p in YC_PAGES:
        for j in yc_props("https://www.ycombinator.com/jobs/role/" + p).get("jobPostings") or []:
            loc, visa = j.get("location") or "", (j.get("visa") or "").lower()
            home = "|".join(re.escape(m) for m in LOC["home_markers"])
            if "only" in visa and not re.search(
                home + r"|remote \((worldwide|global|anywhere)", loc + " " + j["title"], re.I
            ):
                continue
            yrs = re.match(r"(\d+)", j.get("minExperience") or "")
            if yrs and int(yrs.group(1)) > FILTERS.get("max_years_stretch", 99):
                continue
            if worth_detail(j["title"]):
                found[j["id"]] = j
    out = []

    def detail(j):
        pr = yc_props("https://www.ycombinator.com" + j["url"])
        job, co = pr.get("job") or {}, pr.get("company") or {}
        founders = [
            {
                "name": f.get("full_name"),
                "title": f.get("title"),
                "linkedin": f.get("linkedin_url") or "",
                "x": f.get("twitter_url") or "",
            }
            for f in co.get("founders") or []
            if f.get("is_active", True)
        ]
        return dict(
            id=f"yc:{j['id']}",
            source=f"YC jobs ({j.get('companyBatchName', '')})",
            company=j["companyName"],
            title=j["title"],
            location=j.get("location") or "",
            url="https://www.ycombinator.com" + j["url"],
            desc=radar.strip_html(job.get("description") or "")
            + f"\nCompany: {j.get('companyOneLiner', '')}"
            f"\nMinimum experience: {j.get('minExperience', '')}",
            posted=rel_date(j.get("lastActive")) or rel_date(j.get("createdAt")),
            type=j.get("type", ""),
            startup=True,
            founders=founders,
            team_size=co.get("team_size"),
            website=co.get("website") or "",
        )

    with cf.ThreadPoolExecutor(4) as ex:
        out = list(ex.map(detail, list(found.values())[:max_detail]))
    return out


REMOTE_RE = re.compile(r"remote|anywhere|worldwide|work from home|\bwfh\b|distributed", re.I)
_NWR = LOC.get("no_work_rights_regex") or r"(?!x)x"
WORK_AUTH_RE = re.compile(
    rf"(must|need to|required to|should) (be )?(legally )?(authori[sz]ed|eligible|permitted) to work in (the )?({_NWR})\b|"
    rf"\b({_NWR}) citizen(s|ship)?( only| is required| required)|security clearance|green card holders?|"
    rf"must (reside|live|be located|be based) in (the )?({_NWR})\b",
    re.I,
)
MODES = {  # label, score bonus, needs a pitch
    "remote": ("Remote", 25, False),
    "preferred-city": ("Office in a preferred city", 12, False),
    "home-office": (f"Office in {LOC['home_country']} · pitch remote", 6, True),
    "remote-locked": ("Remote, other region · pitch yours", 0, True),
    "abroad-office": ("Office abroad · pitch remote", -5, True),
}
PITCH_MAX = LOC.get("remote_pitch_max_per_day", 2)
PITCH_SLOTS = 20  # office roles that make it to ranking
_BLOCKED = [x for x in FILTERS.get("blocked_companies", []) if x.strip()]
BLOCKED_COMPANY_RE = (
    re.compile("|".join(r"\b" + re.escape(x) + r"\b" for x in _BLOCKED), re.I)
    if _BLOCKED
    else re.compile(r"(?!x)x")
)


def work_mode(loc, desc, lf):
    l = (loc or "").lower()
    if REMOTE_RE.search(l) or (
        not l.strip() and re.search(r"fully remote|100% remote|remote[- ]first", desc or "", re.I)
    ):
        rest = re.sub(r"[^a-z]+", " ", REMOTE_RE.sub(" ", l)).strip()
        ok = LOC.get("ok_remote_regions_regex") or r"(?!x)x"
        if lf == "yes" or not rest or re.fullmatch(rf"({ok}|\s|or|and|only)+", rest):
            return "remote"
        return "remote-locked"
    if any(c in l for c in LOC.get("preferred_cities", [])):
        return "preferred-city"
    if any(m in l for m in LOC["home_markers"]):
        return "home-office"
    return "abroad-office"


CONTRACT_RE = re.compile(
    r"\b(contract(or)?|contractual|freelanc\w*|part[- ]time|temporary|temp|fixed[- ]term|"
    r"hourly|per hour|/hr\b|/hour|c2c|corp[- ]to[- ]corp|1099|consultant \(contract\)|"
    r"independent contractor|gig|project[- ]based|time[- ]tracking|hubstaff|time doctor)\b",
    re.I,
)
BAD_WLB_RE = re.compile(
    r"\b(hustle|grind|996|work hard,? play hard|6 days a week|six days a week|"
    r"long hours|weekends? (as|when) (needed|required)|available 24/7|always[- ]on|"
    r"high[- ]pressure|fast[- ]paced,? high[- ]pressure|rotational shifts?|night shifts?|"
    r"screen monitoring|monitoring software|screenshots of your screen)\b",
    re.I,
)


def full_time_ok(title, desc, jtype=""):
    if not FILTERS.get("full_time_only", False):
        return not (
            FILTERS.get("avoid_poor_work_life_balance", False) and BAD_WLB_RE.search(desc or "")
        )
    t = f"{title} {jtype}"
    if CONTRACT_RE.search(t):
        return False
    d = desc or ""
    if re.search(
        r"(employment|job) type\s*:?\s*(contract|freelance|part[- ]time|temporary)", d, re.I
    ):
        return False
    if re.search(
        r"\b(this is a|this|a) (contract|freelance|part[- ]time|temporary|fixed[- ]term) (role|position|engagement|opportunity)",
        d,
        re.I,
    ):
        return False
    if re.search(
        r"\b(hubstaff|time doctor|independent contractor|paid hourly|hourly rate|per hour|hourly (role|work|position|basis|engagement|contract))\b",
        d,
        re.I,
    ):
        return False
    return not (FILTERS.get("avoid_poor_work_life_balance", False) and BAD_WLB_RE.search(d))


def prefilter(jobs, seen):
    out, dupes = [], set()
    for j in jobs:
        key = (radar.norm(j["company"]), j["title"].lower().strip())
        if key in dupes or j["url"] in seen or "|".join(key) in seen:
            continue
        dupes.add(key)
        t, d = j["title"], j.get("desc") or ""
        tl = t.lower()
        w = max([wt for k, wt in radar.PROFILE["title_weights"].items() if k in tl] or [0])
        niche = bool(NICHE_RE.search(t)) or len(NICHE_RE.findall(d)) >= 3
        if w < 10 and not niche:
            continue
        if radar.title_excluded(t, d):
            continue
        if BLOCKED_COMPANY_RE.search(j["company"] or ""):
            continue
        lf = radar.location_fit(j.get("location", ""))
        if WORK_AUTH_RE.search((j.get("location") or "") + " " + d):
            continue
        mode = work_mode(j.get("location", ""), d, lf)
        if not full_time_ok(t, d, j.get("type") or j.get("employment_type") or ""):
            continue
        need = radar.required_years(t + " experience. " + d)
        if need is not None and need > MAX_YEARS:
            continue
        posted = radar.parse_date(j.get("posted"))
        if posted is None or (radar.NOW - posted).days > MAX_AGE_DAYS:
            continue
        skills = sum(
            1
            for s in radar.PROFILE["skill_keywords"]
            if re.search(r"\b" + re.escape(s) + r"\b", d.lower())
        )
        label, bonus, pitch = MODES[mode]
        pre = (
            w
            + min(30, 3 * skills)
            + bonus
            + (10 if niche else 0)
            + (8 if need is not None else 0)
            + (6 if j.get("startup") else 0)
        )
        out.append(
            {
                "id": f"j{len(out)}",
                "company": j["company"],
                "title": t,
                "location": j.get("location", ""),
                "loc_fit": lf,
                "work_mode": mode,
                "mode_label": label,
                "needs_pitch": pitch,
                "asks_years": need,
                "posted": posted.date().isoformat(),
                "url": j["url"],
                "source": j.get("source", ""),
                "pre": pre,
                "desc": radar.strip_html(d),
                "founders": j.get("founders") or [],
                "team_size": j.get("team_size"),
                "contact": j.get("contact") or "",
                "website": j.get("website") or "",
                "startup": bool(j.get("startup")),
            }
        )
    out.sort(key=lambda x: -x["pre"])
    easy = [c for c in out if not c["needs_pitch"]][: MAX_CANDIDATES - PITCH_SLOTS]
    pitch = [c for c in out if c["needs_pitch"]][:PITCH_SLOTS]
    return sorted(easy + pitch, key=lambda x: -x["pre"])


# Ranking. The numbers are explained in the README.
def score_candidate(c, liked_types):
    have, missing = radar.stack_check(c["title"] + "\n" + c["desc"])
    words = [
        k
        for k in PROFILE["skill_keywords"]
        if re.search(r"\b" + re.escape(k) + r"\b", c["desc"].lower())
    ]
    score = c["pre"] + 6 * len(have) - 10 * len(missing)
    if role_type(c["title"]) in liked_types:
        score += 5
    return score, have, missing, words


def pitch_odds(c):
    """Returns ("high" | "medium" | "low", reasons)."""
    d = c["desc"].lower()
    good = []
    try:
        team = int(c.get("team_size") or 0)
    except ValueError:
        team = 0
    if 0 < team <= 60:
        good.append(f"small team ({team} people)")
    if c.get("startup"):
        good.append("a startup, so the founder can say yes")
    if re.search(
        r"distributed|remote[- ]first|\basync|across time ?zones|global team|international team|team across",
        d,
    ):
        good.append("the posting mentions a distributed team")
    prec = c.get("precedents") or []
    if prec:
        good.append(
            f"already hires remotely for {len(prec)} other role{'s' if len(prec) != 1 else ''}"
        )
    ov = c.get("overlap")
    if ov and ov["hours"] >= 4:
        good.append(f"{ov['hours']:g} hours of overlap with their working day")
    bad = re.search(
        r"on[- ]?site (with|at) (customers|clients)|client site|\d days (a week )?in (the )?office|"
        r"five days in (the )?office|fully on[- ]?site",
        d,
    )
    short = ov is not None and ov["hours"] < 2
    odds = "low" if bad or short or not good else ("high" if len(good) >= 2 else "medium")
    why = "; ".join(good) or "nothing in the posting points to a remote-friendly team"
    if bad:
        why += "; the posting asks for regular office or client-site days"
    if short:
        why += f"; only {ov['hours']:g} hours of overlap with their working day"
    return odds, why


def rank(cands, n, remote_idx=None):
    liked = {a["type"] for a in load_apps() if a.get("status") not in ("not applied", "unsure")}
    for c in cands:
        c["score"], c["have"], c["missing"], c["keywords"] = score_candidate(c, liked)
    cands.sort(key=lambda c: -c["score"])
    keep, pitched, companies = [], 0, set()
    for c in cands:
        ck = radar.norm(c["company"])
        if ck in companies:  # one per company
            continue
        if c["needs_pitch"]:
            if pitched >= PITCH_MAX:
                continue
            pitched += 1
        companies.add(ck)
        extra = [k for k in c["keywords"] if k not in c["have"]]
        c["category"] = role_type(c["title"])
        c["asks"] = (
            f"{c['asks_years']:g}+ years" if c["asks_years"] is not None else "years not stated"
        )
        c["meets"] = ", ".join(c["have"] + extra[:6]) or "title match only"
        c["gaps"] = ", ".join(c["missing"]) or "none found in the stack check"
        c["resume_angle"] = ", ".join(c["keywords"][:4])
        c["overlap"] = pitch.overlap_summary(c["location"], MY_TZ, FLEX_HOURS)
        if c["needs_pitch"]:
            c["precedents"] = [p for p in (remote_idx or {}).get(ck, []) if p["url"] != c["url"]][
                :5
            ]
        c["pitch_odds"], c["remote_pitch"] = pitch_odds(c) if c["needs_pitch"] else ("n/a", "")
        keep.append(c)
        if len(keep) == n:
            break
    return keep


def step_find(limit=PICKS):
    log(f"=== STEP 1 find  {dt.datetime.now():%Y-%m-%d %H:%M} ===")
    seen = set(json.loads(SEEN.read_text())) if SEEN.exists() else set()
    seen |= applied_keys()
    jobs = fetch_all()
    cands = prefilter(jobs, seen)
    nrem = sum(1 for c in cands if not c["needs_pitch"])
    log(
        f"Fetched {len(jobs)} postings, {len(cands)} candidates after filters ({nrem} remote/preferred city, {len(cands) - nrem} pitch-remote)"
    )
    picks = rank(cands, limit, pitch.remote_index(jobs, radar.norm)) if cands else []
    for i, p in enumerate(picks, 1):
        work = WORK / slug(p["company"], 40) / slug(p["title"], 60)
        work.mkdir(parents=True, exist_ok=True)
        vis = visible_dir(p["company"], p["title"], TODAY)
        vis.mkdir(parents=True, exist_ok=True)
        meta = {
            k: p.get(k)
            for k in (
                "company",
                "title",
                "location",
                "url",
                "posted",
                "source",
                "score",
                "category",
                "asks",
                "meets",
                "gaps",
                "resume_angle",
                "work_mode",
                "mode_label",
                "needs_pitch",
                "pitch_odds",
                "remote_pitch",
                "founders",
                "team_size",
                "contact",
                "website",
                "have",
                "missing",
                "keywords",
                "precedents",
                "overlap",
            )
        }
        meta |= {"found": TODAY, "folder": vis.name}
        (work / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False))
        (work / "job-description.txt").write_text(p["desc"].strip() + "\n")
        seen.update({p["url"], radar.norm(p["company"]) + "|" + p["title"].lower().strip()})
        log(
            f"{i}. [{p.get('score')}] {p['company']} | {p['title']} | {p['location']} [{p['mode_label']}] | {p['url']}"
        )
    DATA.mkdir(exist_ok=True)
    SEEN.write_text(json.dumps(sorted(seen), indent=0))
    log(f"Saved {len(picks)} picks. Next: python3 daily.py resumes")
    return len(picks)


# Step 2: resumes
def template_parts():
    """Split the template at BODY_MARKER into the header we keep and the body we reorder."""
    t = TEMPLATE.read_text()
    if BODY_MARKER not in t:
        raise SystemExit(
            f"Resume template {TEMPLATE} has no '{BODY_MARKER}' line marking where the body starts."
        )
    cut = t.index(BODY_MARKER)
    head = re.sub(r"^% Tailored for .*\n", "", t[:cut], count=1, flags=re.M)
    return head, t[cut:]


def tex_to_text(t):
    t = t[t.find("begin{document}") :] if "begin{document}" in t else t
    t = re.sub(r"(?m)%.*$", "", t)
    t = re.sub(r"\\href\{[^}]*\}", "", t)
    t = (
        t.replace("$\\sim$", "~")
        .replace("--", "–")
        .replace("\\&", "&")
        .replace("\\%", "%")
        .replace("$|$", "|")
    )
    t = re.sub(r"\\[a-zA-Z]+\*?(\[[^]]*\])?", " ", t)
    t = re.sub(r"[{}$]", "", t)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", t)).strip()


def jd_keywords(text):
    out = {}
    for k in PROFILE["skill_keywords"]:
        rx = r"\b" + re.escape(k) + r"\b"
        if re.search(rx, text, re.I):
            out[k] = rx
    for k, rx in radar.TECH.items():
        if k not in out and re.search(rx, text, re.I):
            out[k] = rx
    return out


def relevance(line, kws):
    return sum(1 for rx in kws.values() if re.search(rx, line, re.I))


def single_item(line):
    return bool(re.match(r"\s*\\resumeItem\{", line)) and line.count("{") == line.count("}")


def reorder_items(body, kws):
    """Move the bullets that match the posting to the top of each list."""
    out, group = [], []

    def flush():
        group.sort(key=lambda l: -relevance(l, kws))  # sort is stable, so ties keep your order
        out.extend(group)
        group.clear()

    for line in body.split("\n"):
        if single_item(line):
            group.append(line)
        else:
            flush()
            out.append(line)
    flush()
    return "\n".join(out)


def reorder_skills(body, kws):
    """Same idea for the skills section, which has one group per line."""
    sec = re.escape(RES.get("skills_section", "Skills"))
    m = re.search(r"\\section\{" + sec + r"\}.*?\\item\{[ \t]*\n(.*?)\n[ \t]*\}\}", body, re.S)
    if not m:
        return body
    rows = [r for r in m.group(1).split("\n") if r.strip()]
    if len(rows) < 2 or not all(r.strip().startswith("\\textbf") for r in rows):
        return body
    rows = [re.sub(r"\s*\\\\\s*$", "", r) for r in rows]
    rows.sort(key=lambda r: -relevance(r, kws))
    new = "\n".join(r + (" \\\\" if i < len(rows) - 1 else "") for i, r in enumerate(rows))
    return body[: m.start(1)] + new + body[m.end(1) :]


def drop_never_mention(body):
    if not _NEVER:
        return body
    return "\n".join(l for l in body.split("\n") if not (single_item(l) and EXCLUDE_RE.search(l)))


def keyword_report(body, kws):
    text = tex_to_text(body)
    have = [k for k, rx in kws.items() if re.search(rx, text, re.I)]
    return have, [k for k in kws if k not in have]


def compile_tex(tex, build_dir):
    """Returns (pdf path or None, page count, error text)."""
    build_dir.mkdir(parents=True, exist_ok=True)
    (build_dir / f"{PDF_STEM}.tex").write_text(tex)
    r = subprocess.run(
        [PDFLATEX, "-interaction=nonstopmode", "-halt-on-error", f"{PDF_STEM}.tex"],
        cwd=build_dir,
        capture_output=True,
        text=True,
        timeout=240,
    )
    logf = build_dir / f"{PDF_STEM}.log"
    logtxt = logf.read_text(errors="ignore") if logf.exists() else r.stdout
    pdf = build_dir / f"{PDF_STEM}.pdf"
    m = re.search(r"Output written on .*?\((\d+) pages?", logtxt.replace("\n", ""))
    if r.returncode != 0 or not pdf.exists() or not m:
        err = "\n".join(l for l in logtxt.splitlines() if l.startswith("!") or l.startswith("l."))[
            -1500:
        ]
        return None, 0, err or logtxt[-1500:]
    return pdf, int(m.group(1)), ""


def build_resume(work, meta):
    head, body = template_parts()
    jd = re.sub(r"\s+", " ", (work / "job-description.txt").read_text())
    kws = jd_keywords(meta["title"] + " " + jd)
    comment = f"% Tailored for {meta['company']}, {meta['title']}. {meta['url']}\n"
    head = head.replace(
        "%------------------------\n\n\\documentclass",
        "%------------------------\n" + comment + "\n\\documentclass",
        1,
    )
    new = reorder_skills(reorder_items(drop_never_mention(body), kws), kws)
    build = work / "latex"
    pdf, pages, err = compile_tex(head + new, build)
    if not pdf:
        raise RuntimeError("LaTeX did not compile: " + err[:300])
    if pages > 1:
        log(
            f"  {pages} pages: your template itself runs past one page, so trim it once and every resume will fit"
        )
    vis = OUT / meta["folder"]
    vis.mkdir(parents=True, exist_ok=True)
    shutil.copy(pdf, vis / f"{PDF_STEM}.pdf")
    shutil.copy(build / f"{PDF_STEM}.tex", vis / "resume.tex")
    meta["resume_keywords"], meta["missing_keywords"] = keyword_report(new, kws)
    meta["pages"], meta["resume_built"] = pages, dt.datetime.now().isoformat(timespec="minutes")
    (work / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False))
    return pages


def step_resumes(date=None, redo=False, only=None):
    log(f"=== STEP 2 resumes  {dt.datetime.now():%Y-%m-%d %H:%M} ===")
    if not Path(PDFLATEX).exists() and not shutil.which(PDFLATEX):
        raise SystemExit(
            "pdflatex not found. Install TinyTeX or MacTeX (see README) or set PDFLATEX=/path/to/pdflatex"
        )
    picks = all_picks(date)
    if only:
        picks = [x for x in picks if only.lower() in x[1]["company"].lower()]
    todo = [(w, m) for w, m in picks if redo or not m.get("resume_built")]
    log(f"{len(todo)} resumes to build")
    ok = 0
    for work, meta in todo:
        try:
            log(f"Resume: {meta['company']} / {meta['title']}")
            pages = build_resume(work, meta)
            log(
                f"  -> {OUT / meta['folder'] / (PDF_STEM + '.pdf')} ({pages} page{'s' if pages != 1 else ''})"
            )
            ok += 1
        except Exception as e:
            log(f"  failed: {e}\n{traceback.format_exc()}")
    log(f"Built {ok}/{len(todo)}. Next: python3 daily.py kits")
    return ok, len(todo)


# Step 3: apply kits and pages
# Default messages. Override them with kit_templates in profile.json (fields are listed in the README).
KIT_TEMPLATES = {
    "cover_note": """Hi {company} team,

I'm applying for the {title} role. {proof_1}

{proof_2}

[FILL IN: one or two lines on why {company}: something they built, shipped or wrote that you care about.]

Thanks for reading,
{name}""",
    "founder_dm": """Hi {founder_first}, I just applied for the {title} role at {company}. {proof_1}
[FILL IN: one line on why {company} in particular.]
Would you be open to a 15-minute call this week?""",
    "recruiter": """Hi [FILL IN: first name], I'm {name}, {headline}.
{proof_1}
I've applied for the {title} role and would love to talk. {linkedin}""",
    "remote_pitch": """Hi {founder_first},

I've applied for the {title} role. It's listed as {mode_phrase}, and I'd like to ask whether I could do it remotely from {lives_in}. {precedent_sentence}Here's how I'd make that easy:

- {overlap_sentence}
- I send short written updates and can demo what I shipped every week.
- I can join full-time through an employer-of-record such as Deel or Remote.com, so you wouldn't need a local entity.
- I'm happy to start with a paid trial project of two to four weeks, and to travel for onboarding.

I've put this on one page: [FILL IN: link to your Remote proposal, or attach it as a PDF]

Would that work for you?

{name}""",
}


MODE_PHRASES = {
    "home-office": "an office role",
    "abroad-office": "an office role in another country",
    "remote-locked": "remote, but only for people in another region",
}


class SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def overlap_sentence(meta):
    ov = meta.get("overlap")
    if ov and ov.get("hours", 0) > 0:
        return (
            f"I can cover {ov['hours']:g} hours of your working day: {ov['their_window']} your time "
            f"({ov['label']}), which is {ov['my_window']} for me."
        )
    return f"I can work {LOC.get('overlap') or '[FILL IN: the hours you can overlap]'}."


def precedent_sentence(meta):
    prec = meta.get("precedents") or []
    if not prec:
        return ""
    names = [p["title"] for p in prec[:2]]
    return f"I noticed you already hire remotely for roles like {' and '.join(names)}. "


def kit_fields(meta):
    pts = PROFILE["proof_points"][radar.category(meta["title"])]
    founders = [f for f in meta.get("founders") or [] if f.get("name")]
    return SafeDict(
        name=PROFILE["name"],
        first_name=PROFILE["name"].split()[0],
        headline=PROFILE.get("headline", ""),
        positioning=PROFILE.get("positioning", ""),
        years=PROFILE["experience_years"],
        company=meta["company"],
        title=meta["title"],
        proof_1=pts[0],
        proof_2=pts[1] if len(pts) > 1 else "",
        founder_first=founders[0]["name"].split()[0] if founders else "[FILL IN: first name]",
        lives_in=LOC["lives_in"],
        overlap=LOC.get("overlap") or "[FILL IN: the hours you can overlap]",
        mode_label=meta.get("mode_label", ""),
        mode_phrase=MODE_PHRASES.get(meta.get("work_mode"), "an office role"),
        linkedin=PROFILE["links"].get("linkedin", ""),
        github=PROFILE["links"].get("github", ""),
        overlap_sentence=overlap_sentence(meta),
        precedent_sentence=precedent_sentence(meta),
    )


def make_kit(work, meta):
    t = KIT_TEMPLATES | PROFILE.get("kit_templates", {})
    f = kit_fields(meta)
    have = ", ".join(meta.get("have") or []) or "[FILL IN]"
    missing_kw = ", ".join(meta.get("missing_keywords") or []) or "none"
    parts = [
        ("Cover note", t["cover_note"]),
        ("Founder DM", t["founder_dm"]),
        ("Message to recruiter / hiring manager", t["recruiter"]),
    ]
    if meta.get("needs_pitch"):
        parts.append(("Remote pitch", t["remote_pitch"]))
    parts.append(
        (
            "Screening answers",
            f"""- Total experience: {{years}} years.
- Tools from this posting I use: {have}.
- Why this role: [FILL IN]
- Notice period / start date: [FILL IN]
- Location and setup: I'm based in {{lives_in}} and work remotely. I can work {{overlap}}.
- Expected salary: [FILL IN]""",
        )
    )
    parts.append(
        (
            "Before you apply",
            f"""- They ask for: {meta.get('asks') or 'not stated'}.
- Gaps to prepare for: {meta.get('gaps') or 'none found'}.
- In the posting but not on your resume: {missing_kw}. Add any that are true for you before sending.
- Scam check: confirm this role is on the company's own website or careers page before sending anything.
- Contract check: ask whether this is full-time employment (direct, or through an employer-of-record like Deel or Remote.com) with paid leave and holidays.""",
        )
    )
    kit = "\n\n".join(f"## {h}\n{body.format_map(f)}" for h, body in parts)
    (work / "apply-kit.md").write_text(kit + "\n")


PAGE_CSS = (HERE / "templates" / "style.css").read_text()
COPY_JS = """<script>document.querySelectorAll('section.kit').forEach(s=>{const b=document.createElement('button');b.className='copy';b.textContent='Copy';
b.onclick=()=>{const c=s.cloneNode(true);c.querySelectorAll('h2,button').forEach(e=>e.remove());navigator.clipboard.writeText(c.innerText.trim());b.textContent='Copied';setTimeout(()=>b.textContent='Copy',1500)};
s.querySelector('h2').prepend(b)})</script>"""


def esc(s):
    return html.escape(str(s or ""))


def md_to_html(md):
    def inline(t):
        t = esc(t)
        t = re.sub(r"\[(FILL IN[^\]]*)\]", r'<span class="fill">[\1]</span>', t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
        t = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"<i>\1</i>", t)
        t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', t)
        t = re.sub(r'(?<!")(https?://[^\s<]+)', r'<a href="\1">\1</a>', t)
        return t

    out, para, lst, open_sec = [], [], False, False

    def flush():
        nonlocal para
        if para:
            out.append("<p>" + "<br>".join(inline(x) for x in para) + "</p>")
            para = []

    for line in md.splitlines():
        s = line.rstrip()
        if s.startswith("## "):
            flush()
            if lst:
                out.append("</ul>")
                lst = False
            if open_sec:
                out.append("</section>")
            out.append(f'<section class="kit card"><h2>{inline(s[3:])}</h2>')
            open_sec = True
        elif s.startswith("# "):
            continue
        elif re.match(r"^\s*[-*] ", s):
            flush()
            if not lst:
                out.append("<ul>")
                lst = True
            out.append("<li>" + inline(re.sub(r"^\s*[-*] ", "", s)) + "</li>")
        elif not s.strip():
            flush()
            if lst:
                out.append("</ul>")
                lst = False
        else:
            if lst:
                out.append("</ul>")
                lst = False
            para.append(s)
    flush()
    if lst:
        out.append("</ul>")
    if open_sec:
        out.append("</section>")
    return "\n".join(out)


def mode_badge(m):
    if not m.get("mode_label"):
        return ""
    c = "#0a7a3d" if not m.get("needs_pitch") else "#8a5a00"
    return (
        f'<span style="font-size:12px;border:1px solid {c};color:{c};border-radius:20px;padding:1px 8px;'
        f'white-space:nowrap">{esc(m["mode_label"])}</span>'
    )


def overlap_row(m):
    ov = m.get("overlap")
    if not ov:
        return ""
    txt = (
        f"{ov['hours']:g} hours of their day ({ov['their_window']} {ov['label']}, {ov['my_window']} yours)"
        if ov.get("hours")
        else f"no overlap with a 9-5 in {ov['label']} inside your flexible hours"
    )
    return f'<div class="row"><b>Overlap</b> {esc(txt)}</div>'


def pitch_row(m):
    if not m.get("needs_pitch"):
        return ""
    return (
        f'<div class="row"><b>Remote ask</b> odds {esc(m.get("pitch_odds") or "?")}: {esc(m.get("remote_pitch"))} '
        f"(see the Remote pitch below)</div>"
    )


def reach_card(m):
    co, links = m["company"], []
    for f in m.get("founders") or []:
        bits = [
            f'<a href="{esc(u)}">{lbl}</a>'
            for lbl, u in (("LinkedIn", f.get("linkedin")), ("X", f.get("x")))
            if u
        ]
        links.append(
            f"<li><b>{esc(f.get('name'))}</b>, {esc(f.get('title') or 'founder')} {' · '.join(bits)}</li>"
        )
    if m.get("contact"):
        links.append(f"<li>Posted by: {esc(m['contact'])}</li>")
    li = "https://www.linkedin.com/search/results/people/?keywords="
    links += [
        f'<li><a href="{li}{quote(co + " founder")}">Find the founder on LinkedIn</a> · '
        f'<a href="https://x.com/search?q={quote(co + " founder")}&f=user">on X</a></li>',
    ]
    warm = [
        f'<a href="{li}{quote(co + " " + k)}">people at {esc(co)} linked to {esc(k)}</a>'
        for k in PROFILE.get("warm_intro_keywords", [])
    ]
    if warm:
        links.append("<li>Warm intro: " + " · ".join(warm) + "</li>")
    size = f" · team of {esc(m['team_size'])}" if m.get("team_size") else ""
    site = f' · <a href="{esc(m["website"])}">website</a>' if m.get("website") else ""
    return (
        f'<div class="card"><b>Reach a person, not the portal</b>{size}{site}<ul style="margin:8px 0 0;padding-left:20px">'
        f'{"".join(links)}</ul><div class="meta">Order: founder DM the same day you apply, then a warm intro if you find one, '
        f'then one follow-up after 4-5 days. Then log it: <code>python3 daily.py applied "{esc(co)}" --channel "founder DM"</code></div></div>'
    )


PROPOSAL_DEFAULTS = {
    "visibility": [
        "A short written update at the end of each day: what I did, what's next, what's blocking me.",
        "A demo of what I shipped every week, live or recorded.",
        "Camera on for meetings, and I answer messages within the hours above.",
    ],
    "employment": "I'd join full-time through an employer-of-record such as Deel or Remote.com. They employ me "
    "locally and handle contracts, payroll, tax and benefits, so you don't need to set up a company "
    "in my country.",
    "trial": "If it helps, we can start with a paid trial project of two to four weeks. If it doesn't work for you, "
    "we stop there. I'm also happy to travel for onboarding.",
}


def overlap_svg(ov):
    x = lambda h: 70 + h * 17
    bars = [
        f'<rect x="{x(a):.1f}" y="36" width="{(b - a) * 17:.1f}" height="14" rx="3" fill="var(--acc)" opacity=".55"/>'
        for a, b in ov["mine_on_their_clock"]
    ]
    t0, t1 = ov["their_hours"]
    ticks = "".join(
        f'<text x="{x(h):.1f}" y="68" font-size="10" text-anchor="middle" fill="var(--mut)">{h:02d}</text>'
        for h in range(0, 25, 3)
    )
    return f"""<svg viewBox="0 0 484 72" width="100%" role="img" aria-label="Working hours overlap">
<text x="0" y="22" font-size="11" fill="var(--fg)">Your team</text><text x="0" y="47" font-size="11" fill="var(--fg)">Me</text>
<line x1="{x(0)}" y1="56" x2="{x(24)}" y2="56" stroke="var(--line)"/>
<rect x="{x(t0):.1f}" y="11" width="{(t1 - t0) * 17:.1f}" height="14" rx="3" fill="var(--fg)" opacity=".7"/>
{''.join(bars)}{ticks}</svg>
<p class="meta">Hours shown in {esc(ov['label'])}.</p>"""


def write_proposal(work, meta):
    cfg = PROPOSAL_DEFAULTS | PROFILE.get("proposal", {})
    ov = meta.get("overlap")
    hours = (
        f"<p>{esc(overlap_sentence(meta))}</p>{overlap_svg(ov)}"
        if ov and ov.get("hours", 0) > 0
        else f"<p>{esc(overlap_sentence(meta))}</p>"
    )
    prec = meta.get("precedents") or []
    prec_html = (
        (
            "<h2>You already hire remotely</h2><ul>"
            + "".join(f'<li>{esc(p["title"])} ({esc(p["location"])})</li>' for p in prec)
            + "</ul>"
        )
        if prec
        else ""
    )
    pts = PROFILE["proof_points"][radar.category(meta["title"])]
    links = " · ".join(
        f'<a href="{esc(u)}">{esc(k.title() if k != "x" else "X")}</a>'
        for k, u in PROFILE["links"].items()
        if u
    )
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Remote proposal: {esc(meta['company'])}</title><style>{PAGE_CSS}
@media print{{body{{background:#fff;color:#000}}.card{{border-color:#ccc}}a{{color:#000}}}}</style></head><body><main>
<h1>Working remotely on the {esc(meta['title'])} role</h1>
<p class="sub">{esc(PROFILE['name'])}, {esc(PROFILE.get('headline', ''))} · for {esc(meta['company'])} · based in {esc(LOC['lives_in'])}</p>
<div class="card"><h2>Hours</h2>{hours}</div>
<div class="card"><h2>How you'll see my work</h2><ul>{''.join(f'<li>{esc(v)}</li>' for v in cfg['visibility'])}</ul></div>
<div class="card"><h2>Employment</h2><p>{esc(cfg['employment'])}</p></div>
<div class="card"><h2>A low-risk start</h2><p>{esc(cfg['trial'])}</p></div>
{f'<div class="card">{prec_html}</div>' if prec_html else ''}
<div class="card"><h2>What I've done</h2><ul>{''.join(f'<li>{esc(p)}</li>' for p in pts)}</ul></div>
<p class="meta">{links}</p>
</main></body></html>"""
    (OUT / meta["folder"] / "Remote proposal.html").write_text(page)


def write_kit_html(work):
    m = json.loads((work / "meta.json").read_text())
    kit = (
        (work / "apply-kit.md").read_text()
        if (work / "apply-kit.md").exists()
        else "## Apply kit\nNot generated, see the log."
    )
    jd = (
        (work / "job-description.txt").read_text()
        if (work / "job-description.txt").exists()
        else ""
    )
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(m['company'])}: Apply kit</title><style>{PAGE_CSS}</style></head><body><main>
<h1>{esc(m['title'])}</h1><p class="sub">{esc(m['company'])} · {esc(m['location'])} · {mode_badge(m)} · score {esc(m.get('score'))} · found {esc(m['found'])}</p>
<div class="btns"><a class="btn primary" href="{esc(m['url'])}">Open the job posting to apply</a>
<a class="btn" href="{quote(PDF_STEM)}.pdf">Your resume for this job (PDF)</a>{'<a class="btn" href="Remote%20proposal.html">Remote proposal (one page)</a>' if m.get('needs_pitch') else ''}<a class="btn" href="resume.tex">LaTeX source (for Overleaf)</a><a class="btn" href="../START HERE.html">All roles</a></div>
<div class="card"><div class="row"><b>They ask</b> {esc(m.get('asks'))}</div><div class="row"><b>You meet</b> {esc(m.get('meets'))}</div>
<div class="row"><b>Gaps</b> {esc(m.get('gaps'))}</div>{pitch_row(m)}
{overlap_row(m)}<div class="row"><b>Not on resume</b> {esc(", ".join(m.get("missing_keywords") or []) or "nothing missing")}</div></div>
{reach_card(m)}
{md_to_html(kit)}
<details><summary>Full job description</summary><div class="card"><pre>{esc(jd)}</pre></div></details>
<p class="meta">Highlighted <span class="fill">[FILL IN]</span> bits are things only you know. Each section has a Copy button.</p>
</main>{COPY_JS}</body></html>"""
    (OUT / m["folder"] / "Apply kit.html").write_text(page)


def write_index():
    metas = []
    for f in WORK.glob("*/*/meta.json"):
        m = json.loads(f.read_text())
        if (OUT / m["folder"]).exists():
            metas.append(m)
    metas.sort(key=lambda m: (m["found"], m.get("score") or 0), reverse=True)
    body, day = [], None
    done = applied_keys()
    for m in metas:
        if m["found"] != day:
            day = m["found"]
            body.append(f"<h2>{dt.date.fromisoformat(day):%A, %d %B}</h2>")
        f = quote(m["folder"])
        badge = (
            ' <span style="font-size:12px;border:1px solid #0a7a3d;color:#0a7a3d;border-radius:20px;padding:1px 8px">Applied</span>'
            if (radar.norm(m["company"]) + "|" + m["title"].lower().strip()) in done
            or m["url"] in done
            else ""
        )
        body.append(
            f"""<div class="card"><b>{esc(m['title'])}</b> at <b>{esc(m['company'])}</b>{badge}
<div class="meta">{esc(m['location'])} {mode_badge(m)} · score {esc(m.get('score'))} · asks: {esc(m.get('asks'))}</div>
<div class="btns"><a class="btn primary" href="{f}/Apply%20kit.html">Apply kit</a><a class="btn" href="{f}/{quote(PDF_STEM)}.pdf">Resume PDF</a>
<a class="btn" href="{esc(m['url'])}">Job posting</a></div></div>"""
        )
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Jobs to apply</title><style>{PAGE_CSS}</style></head><body><main><h1>Jobs to apply</h1>
<div class="btns"><a class="btn primary" href="My%20applications.html">My applications log</a>
<a class="btn" href="Remote%20playbook.html">Remote playbook (what worked for others)</a></div>
<p class="sub">{len(metas)} roles · newest first · updated {dt.datetime.now():%d %b, %H:%M}. Open a role's apply kit, copy what you need, upload the resume.</p>
{''.join(body) or '<p>No roles yet.</p>'}</main></body></html>"""
    (OUT / "START HERE.html").write_text(page)
    write_playbook()


PLAYBOOK = [
    ("LinkedIn", "A daily source. Apply, then message the hiring manager as well."),
    (
        "Referrals and old colleagues",
        "Each apply kit links people at the company who share your past employers or college.",
    ),
    ("The founder", "Each apply kit has a short founder message. Send it the day you apply."),
    (
        "YC jobs board",
        "A daily source. Founders are listed by name, so your message goes straight to them.",
    ),
    (
        "Wellfound",
        "No public feed. Check it by hand once or twice a week, filtered to remote roles that hire in your country.",
    ),
    (
        "Job boards",
        "Worth a look, but confirm each role on the company's own site before you apply.",
    ),
    (
        "Your public work",
        "Post what you build once a week. It makes every message you send more convincing.",
    ),
]


def write_playbook():
    rows = "".join(f"<tr><td>{esc(c)}</td><td>{esc(w)}</td></tr>" for c, w in PLAYBOOK)
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Remote playbook</title><style>{PAGE_CSS}
table{{width:100%;border-collapse:collapse;font-size:15px}}td,th{{border-bottom:1px solid var(--line);padding:8px 6px;vertical-align:top;text-align:left}}
li{{margin:4px 0}}</style></head><body><main>
<p><a href="START%20HERE.html">Back to jobs</a></p><h1>Remote playbook</h1>
<p class="sub">Where to look, who to reach, and a routine that fits in under an hour a day.</p>
<h2>Where to look and who to reach</h2><div class="card" style="overflow-x:auto"><table><tr><th>Channel</th><th>How to use it</th></tr>{rows}</table></div>
<h2>Your edge</h2><div class="card"><p>{esc(PROFILE.get("positioning") or "Add a positioning line to profile.json.")}</p>
<p>Lead with this in every message. Office roles that fit you well are marked "pitch remote": apply, then send the remote pitch and the proposal page.</p></div>
<h2>Daily routine</h2><div class="card"><ol>
<li>Open today's picks and apply to each with its resume.</li>
<li>The same day, send the founder message from the kit. For roles marked "pitch remote", send the remote pitch to the hiring manager.</li>
<li>Check the warm introduction links. One message from someone who knows you counts for a lot.</li>
<li>Log it with the channel: <code>python3 daily.py applied "Company" --channel "founder DM"</code>. For office roles, add <code>--remote-ask asked</code>.</li>
<li>Follow up once after four or five days.</li>
</ol></div>
<h2>Weekly</h2><div class="card"><ul>
<li>Post one thing you built or learned.</li>
<li>Check Wellfound by hand.</li>
<li>Look at the applications page and spend more time on the channel that gets replies.</li>
</ul></div>
<h2>Watch out</h2><div class="card"><ul>
<li>Some "remote" jobs abroad are contractor gigs with no paid leave. Ask for full-time employment, either direct or through an employer-of-record such as Deel or Remote.com.</li>
<li>Turn on filters.full_time_only to drop contract and screen-monitored roles, and list companies to avoid in filters.blocked_companies.</li>
<li>Fake listings exist. Confirm each role on the company's own site.</li>
</ul></div>
</main></body></html>"""
    (OUT / "Remote playbook.html").write_text(page)


def notify(title, message, open_path=None):
    """A dialog with an Open button. A normal notification opens Script Editor when clicked."""
    if sys.platform != "darwin":
        return
    q = lambda x: x.replace("\\", "").replace('"', "'")
    target = str(open_path or (OUT / "START HERE.html"))
    script = (
        f'display dialog "{q(message)}" with title "{q(title)}" '
        f'buttons {{"Later", "Open list"}} default button "Open list" giving up after 21600\n'
        f'if button returned of result is "Open list" then do shell script "open " & quoted form of "{q(target)}"'
    )
    subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], capture_output=True, timeout=10)
    subprocess.Popen(
        ["osascript", "-e", script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def step_kits(date=None, notify_me=True):
    log(f"=== STEP 3 kits  {dt.datetime.now():%Y-%m-%d %H:%M} ===")
    OUT.mkdir(exist_ok=True)
    picks = all_picks(date)
    for work, meta in picks:
        if not (work / "apply-kit.md").exists() and meta.get("resume_built"):
            try:
                log(f"Apply kit: {meta['company']} / {meta['title']}")
                make_kit(work, meta)
            except Exception as e:
                log(f"  apply kit failed: {e}")
    for work, meta in all_picks():
        write_kit_html(work)
        if meta.get("needs_pitch") and (OUT / meta["folder"]).exists():
            write_proposal(work, meta)
    write_index()
    write_apps_page()
    ready = [m for _, m in picks if m.get("resume_built")]
    missing = [m for _, m in picks if not m.get("resume_built")]
    log(f"Pages refreshed: {OUT / 'START HERE.html'}")
    if notify_me:
        notify(
            f"{len(ready)} resumes ready" + (f", {len(missing)} not built" if missing else ""),
            f"{', '.join(m['company'] for m in ready) or 'none'}. Click Open list to see them.",
        )


# Applications log
APPS = DATA / "applications.json"
STATUSES = [
    "applied",
    "replied",
    "interviewing",
    "offer",
    "rejected",
    "no response",
    "not applied",
    "unsure",
]
CHANNELS = ["portal", "founder DM", "referral", "recruiter", "inbound", "other"]
REMOTE_ASKS = ["not asked", "asked", "agreed", "declined"]
ROLE_TYPES = [tuple(x) for x in PROFILE.get("role_types", [])]


def role_type(title, hint=""):
    for text in (title, hint):
        for label, rx in ROLE_TYPES:
            if text and re.search(rx, text, re.I):
                return label
    return "Other"


def load_apps():
    return json.loads(APPS.read_text()) if APPS.exists() else []


def save_apps(apps):
    DATA.mkdir(exist_ok=True)
    APPS.write_text(json.dumps(apps, indent=1, ensure_ascii=False))
    write_apps_page(apps)


def applied_keys():
    keys = set()
    for a in load_apps():
        if a.get("status") != "not applied":
            keys.add(radar.norm(a["company"]) + "|" + a["role"].lower().strip())
            if a.get("link"):
                keys.add(a["link"])
    return keys


def applied_summary():
    apps = [a for a in load_apps() if a.get("status") not in ("not applied",)]
    if not apps:
        return "none logged yet"
    by = {}
    for a in apps:
        by.setdefault(a["type"], []).append(f"{a['company']} ({a['role']}, {a['status']})")
    return "\n".join(f"- {t}: " + "; ".join(v) for t, v in by.items())


def cmd_applied(
    company,
    role=None,
    status="applied",
    date=None,
    rtype=None,
    link=None,
    note=None,
    location=None,
    channel=None,
    mode=None,
    remote_ask=None,
):
    apps = load_apps()
    # fill in details from a saved pick
    pick = next(
        (
            m
            for _, m in all_picks()
            if company.lower() in m["company"].lower()
            and (not role or role.lower() in m["title"].lower())
        ),
        None,
    )
    if pick:
        company, role = pick["company"], role or pick["title"]
        link, location = link or pick["url"], location or pick["location"]
    if not role:
        raise SystemExit("Give the role with --role (no saved pick matched this company).")
    existing = next(
        (
            a
            for a in apps
            if a["company"].lower() == company.lower() and a["role"].lower() == role.lower()
        ),
        None,
    )
    a = existing or {"company": company, "role": role, "added": TODAY}
    a["status"] = status
    a["date"] = date or a.get("date") or TODAY
    a["type"] = rtype or a.get("type") or role_type(role, note or "")
    for k, v in (
        ("link", link),
        ("location", location),
        ("note", note),
        ("channel", channel),
        ("remote_ask", remote_ask),
    ):
        if v:
            a[k] = v
    a.setdefault("channel", "portal")
    if mode or (pick and pick.get("mode_label")) or not a.get("mode"):
        a["mode"] = (
            mode
            or (pick or {}).get("mode_label")
            or a.get("mode")
            or guess_mode(a.get("location", ""))
        )
    if a["mode"] != "Remote" and "pitch" in a["mode"]:
        a.setdefault("remote_ask", "not asked")
    if pick:
        a["folder"] = pick["folder"]
        if pick.get("needs_pitch"):
            a.setdefault("pitch_odds", pick.get("pitch_odds"))
    a["updated"] = TODAY
    if not existing:
        apps.append(a)
    save_apps(apps)
    log(
        f"Logged: {company}: {role} [{status}] ({a['type']}; {a['channel']}; {a['mode']}"
        + (f"; remote ask: {a['remote_ask']}" if a.get("remote_ask") else "")
        + ")"
    )


def guess_mode(loc):
    lf = radar.location_fit(loc)
    return MODES[work_mode(loc, "", lf)][0] if loc else "unknown"


STATUS_COLOR = {
    "applied": "#1a4fa0",
    "replied": "#0a6a7a",
    "interviewing": "#8a5a00",
    "offer": "#0a7a3d",
    "rejected": "#a01a1a",
    "no response": "#6b6b70",
    "not applied": "#6b6b70",
    "unsure": "#8a5a00",
}


REPLIED = ("replied", "interviewing", "offer")


def pct(a, b):
    return f"{round(100 * a / b)}%" if b else "-"


def channel_scoreboard(live):
    by = {}
    for a in live:
        r = by.setdefault(a.get("channel") or "portal", [0, 0, 0])
        r[0] += 1
        r[1] += a["status"] in REPLIED
        r[2] += a["status"] in ("interviewing", "offer")
    if not by:
        return "", ""
    rows = "".join(
        f"<tr><td>{esc(c)}</td><td>{n}</td><td>{k} ({pct(k, n)})</td><td>{i} ({pct(i, n)})</td></tr>"
        for c, (n, k, i) in sorted(by.items(), key=lambda x: -x[1][0])
    )
    table = (
        f'<div class="card" style="overflow-x:auto"><table><tr><th>Channel</th><th>Sent</th><th>Replies</th>'
        f"<th>Interviews</th></tr>{rows}</table></div>"
    )
    enough = {c: v for c, v in by.items() if v[0] >= 3}
    if len(enough) < 2:
        return (
            table,
            '<p class="meta">Log at least 3 applications in two channels to compare them.</p>',
        )
    best = max(enough, key=lambda c: enough[c][1] / enough[c][0])
    worst = min(enough, key=lambda c: enough[c][1] / enough[c][0])
    b, w = enough[best], enough[worst]
    return table, (
        f"<p>So far, <b>{esc(best)}</b> gets a reply {pct(b[1], b[0])} of the time, against "
        f"{pct(w[1], w[0])} for {esc(worst)}. Put more of your time into {esc(best)}.</p>"
    )


def odds_check(apps):
    asked = [
        a
        for a in apps
        if a.get("remote_ask") in ("asked", "agreed", "declined") and a.get("pitch_odds")
    ]
    if not asked:
        return ""
    rows = ""
    for level in ("high", "medium", "low"):
        grp = [a for a in asked if a["pitch_odds"] == level]
        if grp:
            yes = sum(a["remote_ask"] == "agreed" for a in grp)
            done = sum(a["remote_ask"] in ("agreed", "declined") for a in grp)
            rows += f"<tr><td>{level}</td><td>{len(grp)}</td><td>{yes} of {done} answered ({pct(yes, done)})</td></tr>"
    return (
        f'<h2>Remote asks: were the odds right?</h2><div class="card"><table><tr><th>Estimated odds</th>'
        f"<th>Asked</th><th>Said yes</th></tr>{rows}</table></div>"
    )


def write_apps_page(apps=None):
    apps = sorted(
        apps if apps is not None else load_apps(), key=lambda a: a.get("date", ""), reverse=True
    )
    live = [a for a in apps if a["status"] not in ("not applied", "unsure")]
    types = {}
    for a in live:
        types[a["type"]] = types.get(a["type"], 0) + 1
    counts = {s: sum(1 for a in apps if a["status"] == s) for s in STATUSES}
    chips = "".join(
        f'<span class="chip"><b>{n}</b> {esc(t)}</span>'
        for t, n in sorted(types.items(), key=lambda x: -x[1])
    )
    stat = " · ".join(f"{n} {s}" for s, n in counts.items() if n)
    ch_table, verdict = channel_scoreboard(live)
    odds_table = odds_check(apps)
    asks = [a for a in apps if a.get("remote_ask")]
    ask_rows = "".join(
        f'<div class="card app"><b>{esc(a["company"])}</b> · {esc(a["role"])} · {esc(a.get("mode", ""))}'
        f'<span class="status">{esc(a["remote_ask"])}</span></div>'
        for a in asks
    )
    rows = []
    for a in apps:
        c = STATUS_COLOR.get(a["status"], "#6b6b70")
        links = []
        if a.get("link"):
            links.append(f'<a href="{esc(a["link"])}">posting</a>')
        if a.get("folder") and (OUT / a["folder"]).exists():
            links.append(f'<a href="{quote(a["folder"])}/{quote(PDF_STEM)}.pdf">resume</a>')
        rows.append(
            f"""<div class="card app"><div><b>{esc(a['company'])}</b> · {esc(a['role'])}
<span class="status" style="border-color:{c};color:{c}">{esc(a['status'])}</span></div>
<div class="meta">{esc(a.get('date'))} · {esc(a['type'])} · via {esc(a.get('channel') or 'portal')}{' · ' + esc(a['mode']) if a.get('mode') else ''}{' · remote ask: ' + esc(a['remote_ask']) if a.get('remote_ask') else ''}{' · ' + esc(a['location']) if a.get('location') else ''}{' · ' + ' · '.join(links) if links else ''}</div>
{f'<div class="meta">{esc(a["note"])}</div>' if a.get('note') else ''}</div>"""
        )
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>My applications</title><style>{PAGE_CSS}
.chip{{display:inline-block;border:1px solid var(--line);border-radius:20px;padding:4px 11px;margin:3px 6px 3px 0;font-size:14px}}
.status{{font-size:12px;border:1px solid;border-radius:20px;padding:1px 8px;margin-left:6px;white-space:nowrap}}
.app{{padding:12px 16px}}table{{width:100%;border-collapse:collapse}}
td,th{{border-bottom:1px solid var(--line);padding:6px;text-align:left}}</style></head><body><main>
<p><a href="START%20HERE.html">Back to jobs</a></p><h1>My applications</h1>
<p class="sub">{len(apps)} logged · {stat} · updated {dt.datetime.now():%d %b, %H:%M}</p>
<h2>What I'm applying for</h2><div>{chips or '<span class="meta">Nothing marked applied yet.</span>'}</div>
<h2>Which channel works for you</h2>{ch_table or '<p class="meta">Nothing yet.</p>'}{verdict}
{odds_table}
<h2>Remote asks (office roles I'm pitching remote for)</h2>{ask_rows or '<p class="meta">None yet. Log with --remote-ask asked.</p>'}
<h2>All applications</h2>{''.join(rows) or '<p>None yet.</p>'}
<p class="meta">To update it, run <code>python3 daily.py applied "Company" --status applied --channel "founder DM" [--remote-ask asked]</code>.</p>
</main></body></html>"""
    OUT.mkdir(exist_ok=True)
    (OUT / "My applications.html").write_text(page)


# CLI
def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find", help="STEP 1: find + rank today's roles")
    f.add_argument("--limit", type=int, default=PICKS)
    r = sub.add_parser("resumes", help="STEP 2: build LaTeX resumes for saved picks")
    r.add_argument(
        "--date", help="only picks found on this date (YYYY-MM-DD); default: all without a resume"
    )
    r.add_argument("--redo", action="store_true", help="rebuild even if a resume exists")
    r.add_argument("--only", help="only companies whose name contains this")
    k = sub.add_parser("kits", help="STEP 3: apply kits, START HERE page, notification")
    k.add_argument("--date")
    k.add_argument("--quiet", action="store_true", help="no notification")
    ap_ = sub.add_parser("applied", help="log an application (or update its status)")
    ap_.add_argument("company")
    ap_.add_argument("--role")
    ap_.add_argument("--status", default="applied", choices=STATUSES)
    ap_.add_argument("--date", help="YYYY-MM-DD, default today")
    ap_.add_argument(
        "--type", dest="rtype", help="role type label; guessed from the title if omitted"
    )
    ap_.add_argument("--link")
    ap_.add_argument("--note")
    ap_.add_argument("--location")
    ap_.add_argument("--channel", choices=CHANNELS, help="how you reached them (default portal)")
    ap_.add_argument(
        "--mode",
        help="work mode label, e.g. Remote / Office in a preferred city / Office abroad · pitch remote",
    )
    ap_.add_argument(
        "--remote-ask",
        dest="remote_ask",
        choices=REMOTE_ASKS,
        help="for office roles: did you ask for remote?",
    )
    sub.add_parser("apps", help="print the applications log")
    a_ = sub.add_parser("all", help="1 -> 2 -> 3")
    a_.add_argument("--limit", type=int, default=PICKS)
    a = ap.parse_args()

    if a.cmd == "find":
        step_find(a.limit)
    elif a.cmd == "resumes":
        step_resumes(a.date, a.redo, a.only)
    elif a.cmd == "kits":
        step_kits(a.date, not a.quiet)
    elif a.cmd == "applied":
        cmd_applied(
            a.company,
            a.role,
            a.status,
            a.date,
            a.rtype,
            a.link,
            a.note,
            a.location,
            a.channel,
            a.mode,
            a.remote_ask,
        )
    elif a.cmd == "apps":
        for x in sorted(load_apps(), key=lambda x: x.get("date", ""), reverse=True):
            print(
                f"{x.get('date')}  {x['status']:<12} {x.get('channel', 'portal'):<11} {x['type']:<30} {x['company']}: {x['role']}"
                + (f"  [remote ask: {x['remote_ask']}]" if x.get("remote_ask") else "")
            )
        print("\nApplying for:\n" + applied_summary())
    elif a.cmd == "all":
        if step_find(a.limit) == 0:
            notify("askremote", "No new roles passed the filters today.")
            return
        step_resumes(TODAY)
        step_kits(TODAY)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log("FATAL:", e, traceback.format_exc())
        raise
