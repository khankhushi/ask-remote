"""Time-zone overlap and remote precedents, for the remote pitch."""

import datetime as dt
import re
from zoneinfo import ZoneInfo

# location keyword -> time zone. First match wins, so cities go before their country.
TZ_HINTS = [
    (
        r"san francisco|bay area|palo alto|mountain view|menlo park|san jose|oakland|seattle|los angeles|san diego|"
        r"portland|california|\bpst\b|\bpdt\b|pacific time",
        "America/Los_Angeles",
        "Pacific time",
    ),
    (r"denver|boulder|salt lake|phoenix|mountain time", "America/Denver", "Mountain time"),
    (
        r"chicago|austin|dallas|houston|texas|minneapolis|central time|\bcst\b",
        "America/Chicago",
        "Central time",
    ),
    (r"vancouver", "America/Vancouver", "Vancouver"),
    (
        r"new york|\bnyc\b|boston|washington|miami|atlanta|philadelphia|toronto|montreal|eastern time|\best\b|\bedt\b",
        "America/New_York",
        "Eastern time",
    ),
    (r"s[aã]o paulo|brazil", "America/Sao_Paulo", "Sao Paulo"),
    (r"buenos aires|argentina", "America/Argentina/Buenos_Aires", "Buenos Aires"),
    (r"santiago|chile", "America/Santiago", "Santiago"),
    (r"bogot[aá]|colombia|lima|peru", "America/Bogota", "Bogota"),
    (r"mexico", "America/Mexico_City", "Mexico City"),
    (r"lagos|nigeria", "Africa/Lagos", "Lagos"),
    (r"nairobi|kenya", "Africa/Nairobi", "Nairobi"),
    (r"cape town|johannesburg|south africa", "Africa/Johannesburg", "South Africa"),
    (r"cairo|egypt", "Africa/Cairo", "Cairo"),
    (r"istanbul|turkey|t[uü]rkiye", "Europe/Istanbul", "Istanbul"),
    (r"karachi|lahore|pakistan", "Asia/Karachi", "Pakistan"),
    (r"dhaka|bangladesh", "Asia/Dhaka", "Dhaka"),
    (r"manila|philippines", "Asia/Manila", "Manila"),
    (r"jakarta|indonesia", "Asia/Jakarta", "Jakarta"),
    (r"ho chi minh|hanoi|vietnam", "Asia/Ho_Chi_Minh", "Vietnam"),
    (r"bangkok|thailand", "Asia/Bangkok", "Bangkok"),
    (r"kuala lumpur|malaysia", "Asia/Kuala_Lumpur", "Kuala Lumpur"),
    (r"hong kong", "Asia/Hong_Kong", "Hong Kong"),
    (r"seoul|korea", "Asia/Seoul", "Seoul"),
    (r"london|united kingdom|\buk\b|england|scotland|dublin|ireland", "Europe/London", "London"),
    (r"lisbon|portugal|porto", "Europe/Lisbon", "Lisbon"),
    (
        r"helsinki|finland|tallinn|estonia|athens|greece|kyiv|ukraine|bucharest|romania|sofia|bulgaria|\beet\b",
        "Europe/Athens",
        "Eastern Europe",
    ),
    (
        r"berlin|munich|hamburg|germany|paris|france|amsterdam|netherlands|madrid|barcelona|spain|stockholm|sweden|"
        r"copenhagen|denmark|oslo|norway|zurich|switzerland|vienna|austria|warsaw|poland|krak[oó]w|prague|czech|"
        r"brussels|belgium|milan|rome|italy|\bcet\b|\bcest\b|europe|emea",
        "Europe/Berlin",
        "Central Europe",
    ),
    (r"tel aviv|israel", "Asia/Jerusalem", "Israel"),
    (r"dubai|abu dhabi|\buae\b|united arab emirates", "Asia/Dubai", "Dubai"),
    (r"riyadh|saudi", "Asia/Riyadh", "Riyadh"),
    (
        r"india|bengaluru|bangalore|mumbai|delhi|gurugram|gurgaon|noida|hyderabad|pune|chennai|kolkata|\bist\b",
        "Asia/Kolkata",
        "India",
    ),
    (r"singapore", "Asia/Singapore", "Singapore"),
    (r"tokyo|japan", "Asia/Tokyo", "Tokyo"),
    (r"sydney|melbourne|australia", "Australia/Sydney", "Sydney"),
    (r"auckland|new zealand", "Pacific/Auckland", "Auckland"),
    (r"united states|\busa\b|\bu\.s\.|\bus\b", "America/New_York", "US Eastern time"),
]


def guess_tz(location):
    t = (location or "").lower()
    for rx, tz, label in TZ_HINTS:
        if re.search(rx, t):
            return tz, label
    return None, None


def _hours(d):
    return d.total_seconds() / 3600


def overlap(their_tz, my_tz, my_hours, their_hours=(9, 17), day=None):
    """Longest part of their 9-5 that falls inside my_hours. my_hours can go past 24, e.g. (14, 26)."""
    day = day or dt.date.today()
    tz_a, tz_b = ZoneInfo(their_tz), ZoneInfo(my_tz)
    a0 = dt.datetime.combine(day, dt.time(0), tz_a) + dt.timedelta(hours=their_hours[0])
    a1 = dt.datetime.combine(day, dt.time(0), tz_a) + dt.timedelta(hours=their_hours[1])
    best = None
    for shift in (-1, 0, 1):  # their day can fall on our yesterday or tomorrow
        midnight = dt.datetime.combine(day + dt.timedelta(days=shift), dt.time(0), tz_b)
        b0, b1 = midnight + dt.timedelta(hours=my_hours[0]), midnight + dt.timedelta(
            hours=my_hours[1]
        )
        s, e = max(a0, b0), min(a1, b1)
        if e > s and (best is None or e - s > best[1] - best[0]):
            best = (s, e)
    if not best:
        return 0, None, None
    return _hours(best[1] - best[0]), best[0], best[1]


def my_hours_on_their_clock(their_tz, my_tz, my_hours, day=None):
    """My hours on their 24h clock, split at midnight."""
    day = day or dt.date.today()
    midnight_b = dt.datetime.combine(day, dt.time(0), ZoneInfo(my_tz))
    start = (midnight_b + dt.timedelta(hours=my_hours[0])).astimezone(ZoneInfo(their_tz))
    h0 = start.hour + start.minute / 60
    length = my_hours[1] - my_hours[0]
    if h0 + length <= 24:
        return [(h0, h0 + length)]
    return [(h0, 24), (0, h0 + length - 24)]


def overlap_summary(location, my_tz, my_hours, their_hours=(9, 17)):
    tz, label = guess_tz(location)
    if not tz or not my_tz:
        return None
    hrs, s, e = overlap(tz, my_tz, my_hours, their_hours)
    out = {
        "tz": tz,
        "label": label,
        "hours": round(hrs, 1),
        "their_hours": list(their_hours),
        "mine_on_their_clock": my_hours_on_their_clock(tz, my_tz, my_hours),
    }
    if s:
        out["their_window"] = (
            f"{s.astimezone(ZoneInfo(tz)):%H:%M}-{e.astimezone(ZoneInfo(tz)):%H:%M}"
        )
        out["my_window"] = (
            f"{s.astimezone(ZoneInfo(my_tz)):%H:%M}-{e.astimezone(ZoneInfo(my_tz)):%H:%M}"
        )
    return out


REMOTE_RE = re.compile(r"remote|anywhere|worldwide|distributed|work from home", re.I)


def remote_index(jobs, norm):
    """Remote postings per company, so a pitch can say "you already hire remotely"."""
    idx = {}
    for j in jobs:
        if not REMOTE_RE.search(j.get("location") or ""):
            continue
        rows = idx.setdefault(norm(j["company"]), [])
        title = re.sub(r"\s+", " ", j["title"])[:90]
        if all(r["title"] != title for r in rows):
            rows.append(
                {
                    "title": title,
                    "location": (j.get("location") or "")[:60],
                    "url": j.get("url", ""),
                }
            )
    return idx
