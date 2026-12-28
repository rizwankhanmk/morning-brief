#!/usr/bin/env python3
"""
Render a morning brief from JSON into the fixed HTML email template.

    python3 build.py briefs/2026-10-21.json
    python3 build.py briefs/2026-10-22.json --previous /tmp/previous.json

Writes, next to the JSON:
    DATE.html         the email (send as htmlBody, unmodified)
    DATE.txt          plain-text twin (send as body)
    DATE.short.txt    six-line digest for chat apps
    DATE.spoken.txt   a two-minute read-aloud script

Python 3 standard library only. The look lives in template.html; this file
only lays out the content. Do not restyle here.

After rendering it prints warnings (shape for the weekday, summary lengths,
links, outlet names, repeats from the previous brief). Warnings never block
the build; the scheduled prompt says which ones to fix.
"""
import html
import json
import pathlib
import sys
import urllib.parse
from datetime import date, datetime
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parent
TEMPLATE = (ROOT / "template.html").read_text(encoding="utf-8")
SOURCES = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))

# Tokens (keep in step with template.html)
INK = "#1D1D1F"
SOFT = "#6E6E73"
LINK = "#0071E3"
UP = "#1F8A4C"
DOWN = "#C8372D"
HAIR = "#E5E5EA"
FONT = "-apple-system,BlinkMacSystemFont,'SF Pro Text','Segoe UI',Roboto,Helvetica,Arial,sans-serif"

# Weather shows as a plain emoji (renders natively in every mail app, no images).
WEATHER_EMOJI = {"sun": "☀️", "partly-cloudy": "\U0001f324️", "cloudy": "☁️",
                 "showers": "\U0001f326️", "rain": "\U0001f327️", "thunder": "⛈️", "haze": "\U0001f32b️"}

# One colour per section: used for the section title and its group labels.
SECTION_COLOURS = {
    "The week in five": "#2F6FBF",
    "The week ahead": "#8A6D1F",
    "Apple": "#0071E3",
    "Singapore": "#D23B2F",
    "India": "#E0861B",
    "World": "#1E8E5A",
    "Explainer": "#5B5BD6",
    "AI in Singapore": "#7B4FD9",
    "AI startups in Singapore and Southeast Asia": "#C2367F",
    "AI worldwide": "#0E8C9E",
}

# ---------------------------------------------------------------------------
# Shape of an issue, by weekday. Checked after rendering (warnings only).
#   int                 -> exactly that many items
#   {"_brief": True}    -> a 'brief' paragraph, no items
#   {"_total": n}       -> exactly n items across the groups
#   {"_min": a, "_max": b} -> between a and b items across the groups
#   {label: n, ...}     -> exactly n items in each named group
# ---------------------------------------------------------------------------
WEEKDAY_SHAPE = {
    "Apple": {"9to5Mac": 2, "MacRumors": 2},
    "Singapore": 4,
    "India": 3,
    "World": 3,
    "Explainer": {"_brief": True},
    "AI in Singapore": {"_brief": True},
    "AI worldwide": {"_total": 8},
}
WEEKEND_SHAPE = {
    "Apple": {"9to5Mac": 1, "MacRumors": 1},
    "Singapore": 3,
    "India": 3,
    "World": 3,
    "Explainer": {"_brief": True},
    "AI in Singapore": {"_brief": True},
    "AI worldwide": {"_total": 5},
}
# Sections that appear on one weekday only (0 = Monday ... 6 = Sunday).
DAY_SECTIONS = {
    0: ("AI startups in Singapore and Southeast Asia", {"_min": 3, "_max": 5}),
    4: ("The week in five", 5),
    6: ("The week ahead", {"_min": 3, "_max": 6}),
}
ORDER = ["The week in five", "The week ahead", "Apple", "Singapore", "India", "World", "Explainer",
         "AI in Singapore", "AI startups in Singapore and Southeast Asia", "AI worldwide"]
GROUP_LABELS = {
    "AI startups in Singapore and Southeast Asia": ["Funding", "Hiring", "What they're building"],
    "AI worldwide": ["Models and products", "Money", "Policy and chips"],
}

# Writing rules (words).
ITEM_WORDS = (35, 60)
PARA_WORDS = (45, 65)
EXPLAINER_WORDS = {"weekday": (150, 250), "saturday": (250, 350)}
TODAY_WORDS = (8, 45)
SIGNOFF_WORDS = (6, 30)
NUMBER_TEXT_WORDS = (3, 20)
CLOSED_WORDS = (20, 60)
ANSWER_WORDS = (80, 180)
TRY_WORDS = (30, 70)
QUIZ_N = 5
HEADLINE_WORDS = (5, 16)
MILESTONE_EVERY = 25
BAR_FULL, BAR_EMPTY, BAR_LEN = "\u2587", "\u2581", 7   # ▇ ▁
SPARK = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587"          # ▁▂▃▄▅▆▇
SPARK_DAYS = 7
SUBJECT_WORDS = (4, 12)
QUOTE_WORDS = (5, 35)
ODD_WORDS = (30, 60)
CALL_CLAIM_WORDS = (6, 30)
CORRECTION_WORDS = (8, 60)
PERSON_WORDS = (20, 50)
WEEK_NOTE_WORDS = (15, 50)
MONTH_NOTE_WORDS = (20, 70)
YOU_COULD_LABEL = "You could"
PROFILE_PATH = ROOT / "profile.json"
PROFILE = json.loads(PROFILE_PATH.read_text(encoding="utf-8")) if PROFILE_PATH.exists() else {}


def exam_week(d: date):
    """The label of the exam week (from profile.json 'exam_weeks') that contains d, else None."""
    for w in PROFILE.get("exam_weeks", []):
        try:
            if date.fromisoformat(w["from"]) <= d <= date.fromisoformat(w["to"]):
                return w.get("label") or "Exam week"
        except (KeyError, ValueError):
            continue
    return None
WHY_WORDS = (8, 30)
MAX_WHY = 2
CONFIDENCE = {"single-source": "Single source", "unverified": "Unverified", "contested": "Contested"}

FOOTER = ("Built by your morning-brief agent at {time} Singapore time. "
          "Prices from Yahoo Finance; summaries written from the linked sources. "
          "Reply with 'more X', 'less X' or 'follow X' to steer tomorrow's issue.")


def shape_for(d: date) -> dict:
    base = dict(WEEKEND_SHAPE if (d.weekday() >= 5 or exam_week(d)) else WEEKDAY_SHAPE)
    extra = DAY_SECTIONS.get(d.weekday())
    if extra:
        base[extra[0]] = extra[1]
    return base


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def nice_date(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%A, %-d %B %Y")


def short_date(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%a %-d %b")


def singapore_time() -> str:
    return datetime.now(ZoneInfo("Asia/Singapore")).strftime("%-I:%M%p").lower()


def subject_line(data) -> str:
    d = date.fromisoformat(data["date"])
    tail = (data.get("subject_tail") or "").strip().rstrip(".")
    base = f"{d.strftime('%a %-d %b')}: {tail}" if tail else f"Morning Brief, {d.strftime('%a %-d %b')}"
    alerts = [a for a in data.get("alerts", []) if a.get("ticker")]
    if alerts:
        return "Alert " + ", ".join(a["ticker"] for a in alerts) + " | " + base
    return base


def footer_text(data) -> str:
    custom = data.get("footer", "")
    text = custom if "{time}" in custom else FOOTER
    text = text.replace("{time}", singapore_time())
    applied = [a for a in data.get("applied", []) if a]
    if applied:
        text += " From your replies: " + "; ".join(applied) + "."
    if data.get("issue"):
        text = f"Issue {int(data['issue'])}. " + text
    if data.get("milestone"):
        text += " " + data["milestone"].strip()
    return text


ARCHIVE = []   # earlier issues, oldest first, loaded from --archive


def load_archive(path, today_iso: str):
    import re as _re
    out = []
    for p in sorted(pathlib.Path(path).glob("*.json")):
        if not _re.match(r"^\d{4}-\d{2}-\d{2}\.json$", p.name) or p.stem >= today_iso:
            continue
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
            if j.get("stocks"):
                out.append(j)
        except ValueError:
            continue
    return out


def price_series(ticker: str, data) -> list:
    """Closes for a ticker across the archive plus today, oldest first."""
    pts = []
    for j in ARCHIVE + [data]:
        for s in j.get("stocks", []) + j.get("watch_row", []) + j.get("indices", []):
            if s["ticker"] == ticker:
                pts.append((j["date"], float(s["price"])))
    # one point per close date: consecutive equal prices are weekend repeats
    dedup = []
    for d, pr in pts:
        if dedup and dedup[-1][1] == pr:
            continue
        dedup.append((d, pr))
    return dedup


def sparkline(values: list) -> str:
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    return "".join(SPARK[int((v - lo) / span * (len(SPARK) - 1))] for v in values)


def then_and_now(data) -> list:
    """[(ticker, since_date, pct)] from the oldest archived issue that has the ticker."""
    out = []
    for s in data.get("stocks", []) + second_row(data):
        series = price_series(s["ticker"], data)
        if len(series) < 5:
            continue
        (d0, p0), (_, p1) = series[0], series[-1]
        out.append((s["ticker"], d0, (p1 - p0) / p0 * 100))
    return out


def all_items(section):
    items = list(section.get("items", []))
    for g in section.get("groups", []):
        items.extend(g.get("items", []))
    return items


def why_text(s: str) -> str:
    """The 'You could' label is printed by the builder, so strip it if the writer repeated it."""
    s = (s or "").strip()
    low = s.lower()
    for prefix in ("you could:", "you could,", "you could"):
        if low.startswith(prefix):
            rest = s[len(prefix):].strip()
            return rest[0].lower() + rest[1:] if rest and rest[0].isupper() and not rest[:2].isupper() else rest
    return s


def thread_titles(data) -> dict:
    return {t["id"]: t["title"] for t in data.get("threads", []) if t.get("id")}


THREAD_RECENT_DAYS = 2   # a thread shows in the strip only if it had news this recently
THREAD_STRIP_MAX = 3


def live_threads(data) -> list:
    """Threads for the 'Still developing' strip: news within THREAD_RECENT_DAYS, newest
    first, at most THREAD_STRIP_MAX. The day count is computed from 'started', never
    taken from the JSON."""
    issue = date.fromisoformat(data["date"])
    out = []
    for t in data.get("threads", []):
        if not t.get("status"):
            continue
        try:
            started = date.fromisoformat(t["started"])
            last = date.fromisoformat(t.get("last") or t["started"])
        except (KeyError, ValueError):
            continue
        if (issue - last).days > THREAD_RECENT_DAYS:
            continue
        out.append(dict(t, day=(issue - started).days + 1, _last=last))
    out.sort(key=lambda t: t["_last"], reverse=True)
    return out[:THREAD_STRIP_MAX]


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

def render_weather(weather) -> str:
    if not weather:
        return ""
    blocks = []
    for i, w in enumerate(weather):
        emoji = WEATHER_EMOJI.get(w.get("icon", "cloudy"), WEATHER_EMOJI["cloudy"])
        hi = int(round(float(w["high"])))
        lo = int(round(float(w["low"])))
        margin = "0" if i == 0 else "18px"
        blocks.append(
            f"""<span style="display:inline-block;vertical-align:middle;white-space:nowrap;margin:0 0 4px {margin};text-align:left;">"""
            f"""<span style="display:inline-block;vertical-align:middle;font-size:26px;line-height:1;margin-right:7px;">{emoji}</span>"""
            f"""<span style="display:inline-block;vertical-align:middle;line-height:1.25;">"""
            f"""<span style="font-family:{FONT};font-size:11px;font-weight:500;color:{SOFT};">{esc(w['city'])}</span><br>"""
            f"""<span style="font-family:{FONT};font-size:15px;font-weight:600;color:{INK};">{hi}&deg;<span style="font-weight:400;color:{SOFT};"> / {lo}&deg;</span></span>"""
            f"""</span></span>"""
        )
    return "            " + "".join(blocks)


def render_today(today: str) -> str:
    if not today:
        return ""
    return (f"""
            <p style="margin:-14px 0 22px 0;font-family:{FONT};font-size:14px;line-height:1.5;color:{INK};">"""
            f"""<span style="font-weight:600;">Today</span>&nbsp; {esc(today)}</p>""")


def bar(level) -> str:
    n = max(0, min(BAR_LEN, int(level)))
    return BAR_FULL * n + BAR_EMPTY * (BAR_LEN - n)


def render_number(num) -> str:
    if not num or not num.get("value"):
        return ""
    return (f"""
            <p style="margin:-10px 0 22px 0;font-family:{FONT};font-size:14px;line-height:1.5;color:{INK};">"""
            f"""<span style="font-size:22px;font-weight:700;letter-spacing:-0.01em;">{esc(num['value'])}</span> """
            f"""<span style="font-weight:600;">{esc(num.get('label',''))}</span>&nbsp; """
            f"""<span style="font-family:Menlo,Consolas,monospace;font-size:13px;color:{LINK};letter-spacing:1px;">{bar(num.get('bar', 0))}</span>&nbsp; """
            f"""<span style="color:{SOFT};">{esc(num.get('text',''))}</span></p>""")


def render_strip(heading: str, rows: list) -> str:
    """A labelled left-ruled block of (bold lead, meta, text) rows, like the threads strip."""
    if not rows:
        return ""
    out = [f"""
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="margin:0 0 20px 0;border-left:3px solid {HAIR};">
              <tr><td style="padding:0 0 6px 12px;font-family:{FONT};font-size:11px;line-height:1.4;font-weight:600;letter-spacing:0.04em;text-transform:uppercase;color:{SOFT};">{esc(heading)}</td></tr>"""]
    for lead, meta, text, link in rows:
        m = f""" <span style="font-weight:400;color:{SOFT};">{esc(meta)}</span>""" if meta else ""
        l = f""" <a href="{esc(link)}" style="color:{LINK};text-decoration:none;">source</a>""" if link else ""
        out.append(f"""
              <tr><td style="padding:0 0 8px 12px;font-family:{FONT};font-size:13px;line-height:1.5;color:{SOFT};">"""
                   f"""<span style="font-weight:600;color:{INK};">{esc(lead)}</span>{m} &nbsp;{esc(text)}{l}</td></tr>""")
    out.append("""
            </table>""")
    return "".join(out)


def render_closed(closed) -> str:
    return render_strip("Whatever happened to", [(c["title"], "", c["outcome"], c.get("url", "")) for c in closed if c.get("outcome")])


def render_answer(ans) -> str:
    if not ans or not ans.get("text"):
        return ""
    paras = [p.strip() for p in ans["text"].split("\n") if p.strip()]
    srcs = ", ".join(f'<a href="{esc(s["url"])}" style="color:{LINK};text-decoration:none;">{esc(s["name"])}</a>' if s.get("url") else esc(s["name"]) for s in ans.get("sources", []) if s.get("name"))
    body = "".join(f"""
              <tr><td style="padding:0 0 8px 12px;font-family:{FONT};font-size:14px;line-height:1.55;color:{INK};">{esc(p)}</td></tr>""" for p in paras)
    return (f"""
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="margin:0 0 20px 0;border-left:3px solid {HAIR};">
              <tr><td style="padding:0 0 6px 12px;font-family:{FONT};font-size:11px;line-height:1.4;font-weight:600;letter-spacing:0.04em;text-transform:uppercase;color:{SOFT};">You asked</td></tr>
              <tr><td style="padding:0 0 6px 12px;font-family:{FONT};font-size:15px;line-height:1.4;font-weight:600;color:{INK};">{esc(ans.get('question',''))}</td></tr>{body}"""
            + (f"""
              <tr><td style="padding:0 0 4px 12px;font-family:{FONT};font-size:13px;line-height:1.5;color:{SOFT};">Sources: {srcs}</td></tr>""" if srcs else "")
            + """
            </table>""")


def render_block(title: str, subtitle: str, colour: str, inner: str) -> str:
    """A section-styled block for the bottom of the email (quiz, answers, try)."""
    return (f"""
              <tr>
                <td style="padding:24px 0 16px 0;border-top:1px solid {HAIR};">
                  <p style="margin:0;font-family:{FONT};font-size:20px;line-height:1.3;font-weight:600;letter-spacing:-0.01em;color:{colour};">{esc(title)}</p>"""
            + (f"""
                  <p style="margin:4px 0 0 0;font-family:{FONT};font-size:13px;line-height:1.4;color:{SOFT};">{esc(subtitle)}</p>""" if subtitle else "")
            + f"""
                </td>
              </tr>
              <tr><td style="padding:0 0 22px 0;">{inner}</td></tr>""")


def render_quiz(quiz) -> str:
    if not quiz:
        return ""
    qs = "".join(f"""
                  <p style="margin:0 0 10px 0;font-family:{FONT};font-size:15px;line-height:1.5;color:{INK};"><span style="font-weight:600;">{i}.</span> {esc(q)}</p>""" for i, q in enumerate(quiz, 1))
    return render_block("Friday quiz", "Five questions from this week's issues. Reply with your answers; the scores come on Sunday.", "#B0821A", qs)


def render_answers(answers, score) -> str:
    if not answers:
        return ""
    rows = "".join(f"""
                  <p style="margin:0 0 10px 0;font-family:{FONT};font-size:15px;line-height:1.5;color:{INK};"><span style="font-weight:600;">{i}. {esc(a.get('q',''))}</span><br><span style="color:{SOFT};">{esc(a.get('a',''))}</span></p>""" for i, a in enumerate(answers, 1))
    sub = score if score else "Friday's questions, answered."
    return render_block("Quiz answers", sub, "#B0821A", rows)


def render_try(tr) -> str:
    if not tr or not tr.get("title"):
        return ""
    link = f""" <a href="{esc(tr['url'])}" style="color:{LINK};text-decoration:none;">{esc(tr.get('source') or 'Link')}</a>""" if tr.get("url") else ""
    is_build = (tr.get("kind") or "").lower() == "build"
    deadline = f""" &middot; Ship it by {esc(tr['deadline'])}; reply <span style="font-weight:600;">build done</span> or <span style="font-weight:600;">build skipped</span> next Saturday.""" if is_build and tr.get("deadline") else ""
    inner = (f"""
                  <p style="margin:0 0 6px 0;font-family:{FONT};font-size:16px;line-height:1.35;font-weight:600;color:{INK};">{esc(tr['title'])}</p>
                  <p style="margin:0 0 7px 0;font-family:{FONT};font-size:15px;line-height:1.55;color:{SOFT};">{esc(tr.get('text',''))}</p>
                  <p style="margin:0;font-family:{FONT};font-size:13px;line-height:1.4;font-weight:500;color:{SOFT};">{esc((tr.get('kind') or '').capitalize())}{link}{deadline}</p>"""
             + render_build_followup(data_followup(tr)))
    return render_block("A build for the weekend" if is_build else "One thing to try this weekend", "", "#2E8B6E", inner)


_FOLLOWUP = {}


def data_followup(_tr):
    return _FOLLOWUP.get("fu")


def render_exam(label) -> str:
    if not label:
        return ""
    return (f"""
            <p style="margin:-10px 0 22px 0;font-family:{FONT};font-size:12px;line-height:1.5;color:{SOFT};">"""
            f"""<span style="display:inline-block;padding:2px 8px;border:1px solid {HAIR};border-radius:999px;font-weight:600;color:{INK};">{esc(label)}</span>&nbsp; A shorter issue while you have better things to read.</p>""")


def render_quote(q) -> str:
    if not q or not q.get("text"):
        return ""
    who = esc(q.get("who", ""))
    src = f""", <a href="{esc(q['url'])}" style="color:{LINK};text-decoration:none;">{esc(q.get('source') or 'source')}</a>""" if q.get("url") else (f", {esc(q['source'])}" if q.get("source") else "")
    return (f"""
            <p style="margin:-6px 0 22px 0;padding-left:12px;border-left:3px solid {HAIR};font-family:{FONT};font-size:15px;line-height:1.5;font-style:italic;color:{INK};">"""
            f"""&ldquo;{esc(q['text'])}&rdquo; <span style="font-style:normal;font-size:13px;color:{SOFT};">{who}{src}</span></p>""")


def render_odd(odd) -> str:
    if not odd or not odd.get("headline"):
        return ""
    link = f""" <a href="{esc(odd['url'])}" style="color:{LINK};text-decoration:none;">{esc(odd.get('source') or 'source')}</a>""" if odd.get("url") else ""
    inner = (f"""
                  <p style="margin:0 0 6px 0;font-family:{FONT};font-size:16px;line-height:1.35;font-weight:600;color:{INK};">{esc(odd['headline'])}</p>
                  <p style="margin:0 0 7px 0;font-family:{FONT};font-size:15px;line-height:1.55;color:{SOFT};">{esc(odd.get('text',''))}</p>
                  <p style="margin:0;font-family:{FONT};font-size:13px;line-height:1.4;font-weight:500;color:{SOFT};">{link.strip()}</p>""")
    return render_block("The odd one", "Wednesdays: the strangest true story of the week, no lesson attached", "#7A5C99", inner)


def render_call(call) -> str:
    if not call or not call.get("claim"):
        return ""
    inner = (f"""
                  <p style="margin:0 0 6px 0;font-family:{FONT};font-size:16px;line-height:1.35;font-weight:600;color:{INK};">{esc(call['claim'])}</p>
                  <p style="margin:0 0 7px 0;font-family:{FONT};font-size:15px;line-height:1.55;color:{SOFT};">The brief says <span style="font-weight:600;color:{INK};">{int(call.get('probability', 50))} percent</span>. {esc(call.get('why',''))}</p>
                  <p style="margin:0;font-family:{FONT};font-size:13px;line-height:1.4;color:{SOFT};">Reply <span style="font-weight:600;">call 40</span> (any number) with your own. Resolves {esc(call.get('resolves') or 'by Sunday')}.</p>""")
    return render_block("Call it", "Mondays: one prediction for the week, scored on Sunday", "#B04A2E", inner)


def render_call_result(r) -> str:
    if not r or not r.get("claim"):
        return ""
    yours = f" You said {int(r['your_call'])} percent." if r.get("your_call") not in (None, "") else " You did not call it this week."
    inner = (f"""
                  <p style="margin:0 0 6px 0;font-family:{FONT};font-size:16px;line-height:1.35;font-weight:600;color:{INK};">{esc(r['claim'])}</p>
                  <p style="margin:0 0 7px 0;font-family:{FONT};font-size:15px;line-height:1.55;color:{SOFT};"><span style="font-weight:600;color:{INK};">{esc((r.get('outcome') or 'unresolved').capitalize())}.</span> The brief said {int(r.get('probability', 50))} percent.{esc(yours)} {esc(r.get('note',''))}</p>
                  <p style="margin:0;font-family:{FONT};font-size:13px;line-height:1.4;color:{SOFT};">{esc(r.get('record',''))}</p>""")
    return render_block("Call it: the result", "", "#B04A2E", inner)


def render_corrections(cs) -> str:
    cs = [c for c in cs or [] if c.get("what")]
    if not cs:
        return ""
    rows = "".join(f"""
                  <p style="margin:0 0 8px 0;font-family:{FONT};font-size:14px;line-height:1.5;color:{SOFT};"><span style="font-weight:600;color:{INK};">{esc(c['what'])}</span> {esc(c.get('fix',''))}</p>""" for c in cs)
    return render_block("Corrections", "What yesterday's issue got wrong", SOFT, rows)


def render_person(pr) -> str:
    if not pr or not pr.get("line"):
        return ""
    return render_strip("Behind the story", [(pr.get("name", ""), pr.get("role", ""), pr["line"], pr.get("url", ""))])


def render_alerts(alerts) -> str:
    alerts = [a for a in alerts or [] if a.get("line")]
    if not alerts:
        return ""
    rows = "".join(f"""
              <tr><td style="padding:0 0 6px 12px;font-family:{FONT};font-size:14px;line-height:1.5;color:{INK};"><span style="font-weight:600;">{esc(a.get('ticker',''))}</span> {esc(a['line'])}</td></tr>""" for a in alerts)
    return f"""
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="margin:0 0 20px 0;border-left:3px solid {DOWN};">
              <tr><td style="padding:0 0 6px 12px;font-family:{FONT};font-size:11px;line-height:1.4;font-weight:600;letter-spacing:0.04em;text-transform:uppercase;color:{DOWN};">Price alert</td></tr>{rows}
            </table>"""


def render_opening(data) -> str:
    out = [render_alerts(data.get("alerts"))]
    wn = (data.get("week_note") or "").strip()
    if wn:
        out.append(f"""
            <p style="margin:0 0 18px 0;padding:12px 14px;background:#F6F6F4;border-radius:8px;font-family:{FONT};font-size:15px;line-height:1.5;color:{INK};">"""
                   f"""<span style="font-weight:600;">This week</span>&nbsp; {esc(wn)}</p>""")
    mn = (data.get("month_note") or "").strip()
    if mn:
        out.append(f"""
            <p style="margin:0 0 18px 0;padding:12px 14px;background:#F6F6F4;border-radius:8px;font-family:{FONT};font-size:15px;line-height:1.5;color:{INK};">"""
                   f"""<span style="font-weight:600;">Your month</span>&nbsp; {esc(mn)}</p>""")
    return "".join(out)


def render_build_followup(fu) -> str:
    if not fu or not fu.get("title"):
        return ""
    status = (fu.get("status") or "no reply").replace("_", " ")
    return (f"""
                  <p style="margin:14px 0 0 0;padding-top:10px;border-top:1px solid {HAIR};font-family:{FONT};font-size:13px;line-height:1.5;color:{SOFT};">"""
            f"""<span style="font-weight:600;color:{INK};">Last week's build:</span> {esc(fu['title'])} &middot; {esc(status)}. {esc(fu.get('line',''))}</p>""")


def render_signoff(s: str) -> str:
    if not s:
        return ""
    return f"""
            <p style="margin:26px 0 0 0;font-family:{FONT};font-size:16px;line-height:1.5;color:{INK};">{esc(s)}</p>"""


def render_threads(live) -> str:
    if not live:
        return ""
    rows = []
    for t in live:
        day = f""" <span style="font-weight:400;color:{SOFT};">day {int(t['day'])}</span>""" if t.get("day") else ""
        rows.append(f"""
              <tr><td style="padding:0 0 8px 0;font-family:{FONT};font-size:13px;line-height:1.5;color:{SOFT};">"""
                    f"""<span style="font-weight:600;color:{INK};">{esc(t['title'])}</span>{day} &nbsp;{esc(t['status'])}</td></tr>""")
    return f"""
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="margin:0 0 20px 0;border-left:3px solid {HAIR};">
              <tr><td style="padding:0 0 6px 12px;font-family:{FONT};font-size:11px;line-height:1.4;font-weight:600;letter-spacing:0.04em;text-transform:uppercase;color:{SOFT};">Still developing</td></tr>
              {''.join(r.replace('<td style="padding:0 0 8px 0;', '<td style="padding:0 0 8px 12px;') for r in rows)}
            </table>"""


def second_row(data) -> list:
    """The quieter second row of prices: watch_row (KO, ONON), or indices in older issues."""
    return data.get("watch_row") or data.get("indices") or []


def render_indices(row) -> str:
    """A second, quieter row of the stocks table: one cell per ticker, free to wrap."""
    if not row:
        return ""
    width = f"{100 // max(len(row), 1)}%"
    cells = []
    for s in row:
        pct = float(s["change_pct"])
        colour = UP if pct >= 0 else DOWN
        arrow = "&#9650;" if pct >= 0 else "&#9660;"
        cur = esc(s.get("currency", ""))
        cells.append(f"""
            <td width="{width}" valign="top" style="padding:12px 6px 0 0;">
              <p style="margin:0 0 2px 0;font-family:{FONT};font-size:12px;line-height:1.4;font-weight:500;color:{SOFT};">{esc(s['ticker'])}</p>
              <p style="margin:0;font-family:{FONT};font-size:15px;line-height:1.3;font-weight:600;color:{INK};"><span style="font-size:11px;font-weight:500;color:{SOFT};">{cur}</span>{float(s['price']):,.2f} <span style="font-size:12px;font-weight:500;color:{colour};white-space:nowrap;">{arrow} {pct:+.2f}%</span></p>
            </td>""")
    return f"""
              <tr>{''.join(cells)}
              </tr>"""


def render_since(data) -> str:
    rows = then_and_now(data)
    if not rows:
        return ""
    since = date.fromisoformat(rows[0][1]).strftime("%-d %b")
    parts = []
    for ticker, _, pct in rows:
        colour = UP if pct >= 0 else DOWN
        parts.append(f"""<span style="white-space:nowrap;"><span style="font-weight:600;color:{INK};">{esc(ticker)}</span> <span style="color:{colour};">{pct:+.1f}%</span></span>""")
    sep = """<span style="color:#C7C7CC;">&nbsp;&nbsp;|&nbsp;&nbsp;</span>"""
    return f"""
            <p style="margin:0 0 8px 0;font-family:{FONT};font-size:12px;line-height:1.6;color:{SOFT};">Since {esc(since)}, issue {esc(ARCHIVE[0].get('issue') or '1')}: {sep.join(parts)}</p>"""


def sorted_stocks(stocks, second=None) -> list:
    """US tickers first, alphabetical, then the rest (Singapore) alphabetical."""
    rows = list(stocks) + list(second or [])
    return sorted(rows, key=lambda s: (0 if s.get("currency", "") == "US$" else 1, s["ticker"]))


def render_stocks(stocks, note, indices=None, data=None) -> str:
    """One row per stock, a header row naming the columns, no visible table: ticker,
    close, day change, 52-week low. US tickers first, then Singapore."""
    rows = sorted_stocks(stocks, indices)
    hd = f"padding:0 0 6px 0;font-family:{FONT};font-size:11px;line-height:1.4;font-weight:600;letter-spacing:0.04em;text-transform:uppercase;color:{SOFT};"
    head = f"""
              <tr>
                <td style="{hd}">Stock</td>
                <td align="right" style="{hd}">Close</td>
                <td align="right" style="{hd}">Change</td>
                <td align="right" style="{hd}">52w low</td>
              </tr>"""
    body = []
    for s in rows:
        pct = float(s["change_pct"])
        colour = UP if pct >= 0 else DOWN
        arrow = "&#9650;" if pct >= 0 else "&#9660;"
        cur = esc(s.get("currency", ""))
        low = f"""<span style="font-size:11px;font-weight:500;color:{SOFT};">{cur}</span>{float(s['low52']):,.2f}""" if s.get("low52") else "&ndash;"
        body.append(f"""
              <tr>
                <td style="padding:5px 0;font-family:{FONT};font-size:15px;line-height:1.4;font-weight:600;color:{INK};">{esc(s['ticker'])}</td>
                <td align="right" style="padding:5px 0;font-family:{FONT};font-size:15px;line-height:1.4;font-weight:600;color:{INK};white-space:nowrap;"><span style="font-size:11px;font-weight:500;color:{SOFT};">{cur}</span>{float(s['price']):,.2f}</td>
                <td align="right" style="padding:5px 0;font-family:{FONT};font-size:14px;line-height:1.4;font-weight:500;color:{colour};white-space:nowrap;">{arrow} {pct:+.2f}%</td>
                <td align="right" style="padding:5px 0;font-family:{FONT};font-size:14px;line-height:1.4;font-weight:500;color:{SOFT};white-space:nowrap;">{low}</td>
              </tr>""")
    return f"""
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="margin:0 0 8px 0;">{head}{''.join(body)}
            </table>
            <p style="margin:4px 0 26px 0;font-family:{FONT};font-size:12px;line-height:1.5;color:#8E8E93;">{esc(note)}</p>"""


def render_item(item, threads: dict) -> str:
    source = esc(item["source"])
    url = item.get("url", "").strip()
    link = f'<a href="{esc(url)}" style="color:{LINK};text-decoration:none;">{source}</a>' if url else source
    tags = ""
    conf = CONFIDENCE.get(item.get("confidence", ""))
    if conf:
        tags += f"""<span style="color:{SOFT};font-weight:500;"> &middot; {conf}</span>"""
    if item.get("thread") in threads:
        tags += f"""<span style="color:{SOFT};font-weight:500;"> &middot; Part of: {esc(threads[item['thread']])}</span>"""
    extra = ""
    if item.get("why"):
        extra += f"""
                  <p style="margin:0 0 7px 0;font-family:{FONT};font-size:14px;line-height:1.5;color:{INK};"><span style="font-weight:600;">{YOU_COULD_LABEL}</span>&nbsp; {esc(why_text(item['why']))}</p>"""
    if item.get("counter"):
        extra += f"""
                  <p style="margin:0 0 7px 0;font-family:{FONT};font-size:14px;line-height:1.5;color:{SOFT};"><span style="font-weight:600;">Counter-view</span>&nbsp; {esc(item['counter'])}</p>"""
    return f"""
              <tr>
                <td style="padding:0 0 22px 0;">
                  <p style="margin:0 0 6px 0;font-family:{FONT};font-size:16px;line-height:1.35;font-weight:600;color:{INK};">{esc(item['headline'])}</p>
                  <p style="margin:0 0 7px 0;font-family:{FONT};font-size:15px;line-height:1.55;color:{SOFT};">{esc(item['summary'])}</p>{extra}
                  <p style="margin:0;font-family:{FONT};font-size:13px;line-height:1.4;font-weight:500;">{link}{tags}</p>
                </td>
              </tr>"""


def render_brief(brief, colour) -> str:
    srcs = brief.get("sources") or [{"name": brief.get("source", ""), "url": brief.get("url", "")}]
    links = ", ".join(
        f'<a href="{esc(x.get("url",""))}" style="color:{LINK};text-decoration:none;">{esc(x["name"])}</a>' if x.get("url") else esc(x["name"])
        for x in srcs if x.get("name")
    )
    prefix = "Sources: " if len(srcs) > 1 else ""
    label = brief.get("label", "")
    paras = [p.strip() for p in brief["summary"].split("\n") if p.strip()]
    body = "".join(f"""
                  <p style="margin:0 0 10px 0;font-family:{FONT};font-size:15px;line-height:1.55;color:{INK};">{esc(p)}</p>""" for p in paras)
    return (f"""
              <tr>
                <td style="padding:0 0 26px 0;">"""
            + (f"""
                  <p style="margin:0 0 6px 0;font-family:{FONT};font-size:16px;line-height:1.35;font-weight:600;color:{colour};">{esc(label)}</p>""" if label else "")
            + body
            + f"""
                  <p style="margin:0;font-family:{FONT};font-size:13px;line-height:1.5;font-weight:500;color:{SOFT};">{prefix}{links}</p>
                </td>
              </tr>""")


def render_section(section, threads: dict) -> str:
    subtitle = section.get("subtitle", "")
    colour = SECTION_COLOURS.get(section["title"], INK)
    out = [
        f"""
              <tr>
                <td style="padding:24px 0 16px 0;border-top:1px solid {HAIR};">
                  <p style="margin:0;font-family:{FONT};font-size:20px;line-height:1.3;font-weight:600;letter-spacing:-0.01em;color:{colour};">{esc(section['title'])}</p>"""
        + (f"""
                  <p style="margin:4px 0 0 0;font-family:{FONT};font-size:13px;line-height:1.4;color:{SOFT};">{esc(subtitle)}</p>""" if subtitle else "")
        + """
                </td>
              </tr>"""
    ]
    brief = section.get("official") or section.get("brief")
    if brief:
        out.append(render_brief(brief, colour))
    if "groups" in section:
        for group in section["groups"]:
            if not group.get("items"):
                continue
            out.append(
                f"""
              <tr>
                <td style="padding:2px 0 12px 0;">
                  <p style="margin:0;font-family:{FONT};font-size:13px;line-height:1.4;font-weight:600;color:{colour};">{esc(group['label'])}</p>
                </td>
              </tr>"""
            )
            out.extend(render_item(i, threads) for i in group["items"])
    else:
        out.extend(render_item(i, threads) for i in section.get("items", []))
    return "".join(out)


# ---------------------------------------------------------------------------
# Text twins
# ---------------------------------------------------------------------------

def render_text(data, footer) -> str:
    threads = thread_titles(data)
    lines = [f"MORNING BRIEF, {nice_date(data['date'])}", ""]
    for w in data.get("weather", []):
        lines.append(f"{WEATHER_EMOJI.get(w.get('icon',''),'')} {w['city']}: {int(round(float(w['high'])))}° / {int(round(float(w['low'])))}°")
    for a in data.get("alerts", []):
        if a.get("line"):
            lines.append(f"PRICE ALERT {a.get('ticker','')}: {a['line']}")
    if data.get("week_note"):
        lines += ["", "This week: " + data["week_note"]]
    if data.get("month_note"):
        lines += ["", "Your month: " + data["month_note"]]
    lines += ["", data.get("lede", "")]
    if data.get("today"):
        lines.append("Today: " + data["today"])
    num = data.get("number") or {}
    if num.get("value"):
        lines.append(f"{num['value']} {num.get('label','')}  {bar(num.get('bar',0))}  {num.get('text','')}".strip())
    q = data.get("quote") or {}
    if q.get("text"):
        lines.append(f"\u201c{q['text']}\u201d  {q.get('who','')}" + (f", {q['source']}" if q.get("source") else ""))
    pr = data.get("person") or {}
    if pr.get("line"):
        lines.append(f"Behind the story: {pr.get('name','')}" + (f", {pr['role']}" if pr.get("role") else "") + f". {pr['line']}")
    live = live_threads(data)
    if live:
        lines += ["", "STILL DEVELOPING"]
        for t in live:
            lines.append(f"{t['title']}" + (f" (day {int(t['day'])})" if t.get("day") else "") + f": {t['status']}")
    closed = [c for c in data.get("closed", []) if c.get("outcome")]
    if closed:
        lines += ["", "WHATEVER HAPPENED TO"]
        for c in closed:
            lines.append(f"{c['title']}: {c['outcome']}")
    ans = data.get("answer") or {}
    if ans.get("text"):
        lines += ["", "YOU ASKED: " + ans.get("question", ""), ans["text"]]
    lines.append("")
    for s in sorted_stocks(data["stocks"], second_row(data)):
        low = f"  52w low {s.get('currency','')}{float(s['low52']):,.2f}" if s.get("low52") else ""
        lines.append(f"{s['ticker']}  {s.get('currency','')}{float(s['price']):,.2f}  {float(s['change']):+.2f} ({float(s['change_pct']):+.2f}%){low}")
    lines += [data.get("stocks_note", ""), ""]
    for section in data["sections"]:
        lines += [section["title"].upper(), ""]
        brief = section.get("official") or section.get("brief")
        if brief:
            srcs = brief.get("sources") or [{"name": brief.get("source", ""), "url": brief.get("url", "")}]
            if brief.get("label"):
                lines.append(brief["label"])
            lines += [brief["summary"], "Sources: " + "; ".join(f"{x['name']} {x.get('url','')}".strip() for x in srcs), ""]
        groups = section.get("groups") or [{"label": "", "items": section.get("items", [])}]
        for g in groups:
            if not g.get("items"):
                continue
            if g["label"]:
                lines += [g["label"], ""]
            for i in g["items"]:
                lines += [i["headline"], i["summary"]]
                if i.get("why"):
                    lines.append(f"{YOU_COULD_LABEL}: " + why_text(i["why"]))
                if i.get("counter"):
                    lines.append("Counter-view: " + i["counter"])
                tag = []
                if CONFIDENCE.get(i.get("confidence", "")):
                    tag.append(CONFIDENCE[i["confidence"]])
                if i.get("thread") in threads:
                    tag.append("Part of: " + threads[i["thread"]])
                lines += [f"Source: {i['source']} — {i.get('url','')}" + (f"  [{'; '.join(tag)}]" if tag else ""), ""]
    odd = data.get("odd") or {}
    if odd.get("headline"):
        lines += ["THE ODD ONE", "", odd["headline"], odd.get("text", ""), odd.get("url", ""), ""]
    call = data.get("call") or {}
    if call.get("claim"):
        lines += ["CALL IT", "", f"{call['claim']}  (the brief says {int(call.get('probability',50))} percent; reply 'call N' with yours)", ""]
    cr = data.get("call_result") or {}
    if cr.get("claim"):
        lines += ["CALL IT: THE RESULT", "", f"{cr['claim']}: {cr.get('outcome','unresolved')}. {cr.get('note','')} {cr.get('record','')}".strip(), ""]
    cs = [c for c in data.get("corrections", []) if c.get("what")]
    if cs:
        lines += ["CORRECTIONS", ""] + [f"{c['what']} {c.get('fix','')}" for c in cs] + [""]
    tr = data.get("try") or {}
    if tr.get("title"):
        lines += ["A BUILD FOR THE WEEKEND" if (tr.get("kind") or "").lower() == "build" else "ONE THING TO TRY THIS WEEKEND", "", tr["title"], tr.get("text", ""), tr.get("url", "")]
        if tr.get("deadline"):
            lines.append(f"Ship it by {tr['deadline']}; reply 'build done' or 'build skipped' next Saturday.")
        fu = data.get("build_followup") or {}
        if fu.get("title"):
            lines.append(f"Last week's build: {fu['title']}: {fu.get('status','no reply')}. {fu.get('line','')}".strip())
        lines.append("")
    if data.get("quiz"):
        lines += ["FRIDAY QUIZ", ""] + [f"{i}. {q}" for i, q in enumerate(data["quiz"], 1)] + [""]
    if data.get("answers"):
        lines += ["QUIZ ANSWERS", data.get("score", ""), ""] + [f"{i}. {a.get('q','')}\n   {a.get('a','')}" for i, a in enumerate(data["answers"], 1)] + [""]
    if data.get("signoff"):
        lines += [data["signoff"], ""]
    lines += [footer]
    return "\n".join(lines).strip() + "\n"


def render_short(data) -> str:
    """Six-ish lines for a chat app."""
    w = " · ".join(f"{WEATHER_EMOJI.get(x.get('icon',''),'')} {x['city']} {int(round(float(x['high'])))}/{int(round(float(x['low'])))}" for x in data.get("weather", []))
    q = " · ".join(f"{s['ticker']} {float(s['price']):,.2f} ({float(s['change_pct']):+.1f}%)" for s in sorted_stocks(data["stocks"], second_row(data)))
    tops = []
    for section in data["sections"]:
        items = all_items(section)
        if items:
            tops.append(f"- {items[0]['headline']} ({section['title']})")
    lines = [f"Morning Brief, {short_date(data['date'])}", w, data.get("lede", "")]
    if data.get("today"):
        lines.append("Today: " + data["today"])
    lines += [q, "Top:"] + tops[:6]
    return "\n".join(l for l in lines if l) + "\n"


def render_spoken(data) -> str:
    """A read-aloud script of about two minutes, for text-to-speech."""
    out = [f"Good morning. This is your brief for {nice_date(data['date'])}."]
    ws = [f"{x['city']} {int(round(float(x['high'])))} and {int(round(float(x['low'])))} degrees with {x.get('icon','cloud').replace('-', ' ')}" for x in data.get("weather", [])]
    if ws:
        out.append("Weather: " + "; ".join(ws) + ".")
    out.append(data.get("lede", ""))
    if data.get("today"):
        out.append("Today, " + data["today"])
    live = live_threads(data)
    for t in live:
        out.append(f"On {t['title']}: {t['status']}")
    for s in sorted_stocks(data["stocks"]):
        direction = "up" if float(s["change_pct"]) >= 0 else "down"
        out.append(f"{s['name']} closed at {float(s['price']):,.2f}, {direction} {abs(float(s['change_pct'])):.1f} percent.")
    for section in data["sections"]:
        brief = section.get("official") or section.get("brief")
        if section["title"] == "Explainer" and brief:
            out.append(f"Today's explainer, {brief.get('label','')}. {brief['summary'].replace(chr(10), ' ')}")
            continue
        heads = [i["headline"] for i in all_items(section)][:3]
        if heads:
            out.append(f"In {section['title']}: " + " ".join(h.rstrip('.') + "." for h in heads))
    if data.get("signoff"):
        out.append(data["signoff"])
    out.append("That's the brief. Links are in the email.")
    return "\n\n".join(o for o in out if o) + "\n"


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def warn(msg):
    print(f"warning: {msg}")


def check_shape(data):
    d = date.fromisoformat(data["date"])
    shape = shape_for(d)
    seen = [s["title"] for s in data["sections"]]
    for section in data["sections"]:
        title = section["title"]
        if title not in ORDER:
            warn(f"unexpected section '{title}'")
            continue
        want = shape.get(title)
        n = len(all_items(section))
        if want is None:
            # A day-specific section on the wrong day: allowed (the reference shows them all), but say so.
            for wd, (name, _) in DAY_SECTIONS.items():
                if name == title:
                    warn(f"{title}: usually only on {date(2026, 11, 2 + wd).strftime('%A')}s; fine in the reference, drop it in a real issue")
            continue
        labels = GROUP_LABELS.get(title)
        if labels:
            for g in section.get("groups", []):
                if g["label"] not in labels:
                    warn(f"{title}: unknown group label '{g['label']}' (use one of {labels})")
        if isinstance(want, dict) and want.get("_brief"):
            if not (section.get("brief") or section.get("official")):
                warn(f"{title}: expected a 'brief' paragraph")
            if n:
                warn(f"{title}: has {n} items, expected none (it is a paragraph section)")
        elif isinstance(want, dict) and "_total" in want:
            if n != want["_total"]:
                warn(f"{title}: {n} items, expected {want['_total']} across groups")
        elif isinstance(want, dict) and "_min" in want:
            if n < want["_min"] or n > want["_max"]:
                warn(f"{title}: {n} items, expected {want['_min']} to {want['_max']}")
        elif isinstance(want, dict):
            for g in section.get("groups", []):
                m, w = len(g["items"]), want.get(g["label"])
                if w is not None and m != w:
                    warn(f"{title} / {g['label']}: {m} items, expected {w}")
            if title == "Apple" and not section.get("official"):
                warn("Apple: expected the 'official' paragraph")
        else:
            if n != want:
                warn(f"{title}: {n} items, expected {want} on a {d.strftime('%A')}")
    missing = [t for t in shape if t not in seen]
    if missing:
        warn(f"missing sections for a {d.strftime('%A')}: {missing}")
    if seen != [t for t in ORDER if t in seen]:
        warn(f"sections are out of order; expected {[t for t in ORDER if t in seen]}")


def check_writing(data):
    d = date.fromisoformat(data["date"])
    lo, hi = ITEM_WORDS
    today = data.get("today", "")
    if today and not TODAY_WORDS[0] <= len(today.split()) <= TODAY_WORDS[1]:
        warn(f"today line is {len(today.split())} words, want one sentence of {TODAY_WORDS[0]} to {TODAY_WORDS[1]}")
    if today and "!" in today:
        warn("today line uses an exclamation mark")
    wd = d.weekday()
    s = data.get("signoff", "")
    if not s:
        warn("no 'signoff' (one closing sentence)")
    elif not SIGNOFF_WORDS[0] <= len(s.split()) <= SIGNOFF_WORDS[1] or "!" in s:
        warn(f"signoff is {len(s.split())} words, want {SIGNOFF_WORDS[0]} to {SIGNOFF_WORDS[1]} and no exclamation mark")
    num = data.get("number")
    if not num or not num.get("value"):
        warn("no 'number' (one figure of the day: value, label, bar 0 to 7, text)")
    else:
        if not NUMBER_TEXT_WORDS[0] <= len(num.get("text", "").split()) <= NUMBER_TEXT_WORDS[1]:
            warn(f"number text is {len(num.get('text','').split())} words, want {NUMBER_TEXT_WORDS[0]} to {NUMBER_TEXT_WORDS[1]}")
        if not isinstance(num.get("bar", 0), int) or not 0 <= num.get("bar", 0) <= BAR_LEN:
            warn(f"number bar must be an integer 0 to {BAR_LEN}")
    for c in data.get("closed", []):
        n = len(c.get("outcome", "").split())
        if not CLOSED_WORDS[0] <= n <= CLOSED_WORDS[1]:
            warn(f"closed thread '{c.get('title','?')}' outcome is {n} words, want {CLOSED_WORDS[0]} to {CLOSED_WORDS[1]}")
    ans = data.get("answer")
    if ans:
        n = len(ans.get("text", "").split())
        if not ANSWER_WORDS[0] <= n <= ANSWER_WORDS[1]:
            warn(f"answer is {n} words, want {ANSWER_WORDS[0]} to {ANSWER_WORDS[1]}")
        if not ans.get("question"):
            warn("answer has no 'question'")
    quiz = data.get("quiz", [])
    if wd == 4 and len(quiz) != QUIZ_N:
        warn(f"Friday needs a 'quiz' of {QUIZ_N} questions ({len(quiz)} given)")
    if quiz and wd != 4:
        warn("quiz is for Fridays only; fine in the reference, drop it in a real issue")
    answers = data.get("answers", [])
    if wd == 6 and len(answers) != QUIZ_N:
        warn(f"Sunday needs 'answers' to Friday's {QUIZ_N} questions ({len(answers)} given)")
    if answers and wd != 6:
        warn("answers are for Sundays only; fine in the reference, drop them in a real issue")
    tr = data.get("try")
    if wd == 5 and not (tr and tr.get("title")):
        warn("Saturday needs 'try' (one thing to try this weekend: title, text, url, kind)")
    if tr and tr.get("title"):
        n = len(tr.get("text", "").split())
        if not TRY_WORDS[0] <= n <= TRY_WORDS[1]:
            warn(f"try text is {n} words, want {TRY_WORDS[0]} to {TRY_WORDS[1]}")
        if wd != 5:
            warn("try is for Saturdays only; fine in the reference, drop it in a real issue")
    if not data.get("issue"):
        warn("no 'issue' number (from briefs/stats.json)")
    pr = data.get("person")
    if not pr or not pr.get("line"):
        warn("no 'person' (behind the story: name, role, line 20 to 50 words, url)")
    else:
        n = len(pr["line"].split())
        if not PERSON_WORDS[0] <= n <= PERSON_WORDS[1]:
            warn(f"person line is {n} words, want {PERSON_WORDS[0]} to {PERSON_WORDS[1]}")
        if not pr.get("name"):
            warn("person has no 'name'")
    wn = (data.get("week_note") or "").strip()
    if wd == 0 and not wn:
        warn("Monday needs 'week_note' (one or two sentences to the reader about the week ahead, 15 to 50 words)")
    if wn and not WEEK_NOTE_WORDS[0] <= len(wn.split()) <= WEEK_NOTE_WORDS[1]:
        warn(f"week_note is {len(wn.split())} words, want {WEEK_NOTE_WORDS[0]} to {WEEK_NOTE_WORDS[1]}")
    if wn and wd != 0:
        warn("week_note is for Mondays only; fine in the reference, drop it in a real issue")
    mn = (data.get("month_note") or "").strip()
    if d.day == 1 and not mn:
        warn("the first of the month needs 'month_note' (your month: explainers, builds, quiz and call record, 20 to 70 words)")
    if mn and not MONTH_NOTE_WORDS[0] <= len(mn.split()) <= MONTH_NOTE_WORDS[1]:
        warn(f"month_note is {len(mn.split())} words, want {MONTH_NOTE_WORDS[0]} to {MONTH_NOTE_WORDS[1]}")
    if mn and d.day != 1:
        warn("month_note is for the first of the month only; fine in the reference, drop it in a real issue")
    leads = 0
    for section in data["sections"]:
        items = all_items(section)
        for i, item in enumerate(items):
            if item.get("lead"):
                leads += 1
                if i != 0:
                    warn(f"{section['title']}: '{item['headline'][:40]}' is marked lead but is not first in its section")
    if leads > 2:
        warn(f"{leads} items marked lead; at most 2 per issue (the ones that make a reader say 'wait, really?')")
    tr0 = data.get("try") or {}
    if (tr0.get("kind") or "").lower() == "build" and not tr0.get("deadline"):
        warn("a build needs a 'deadline' (for example 'Saturday 3 January')")
    fu = data.get("build_followup")
    if fu and fu.get("title") and fu.get("status") not in ("done", "skipped", "no reply", "no_reply"):
        warn("build_followup status must be done, skipped or no reply")
    for s in data.get("stocks", []) + second_row(data):
        if not s.get("low52"):
            warn(f"stock {s['ticker']} has no 'low52' (copy the 52-week low from the digest's STOCKS or WATCHLIST lines; leave it out only if the digest had none)")
    note_words = len((data.get("stocks_note") or "").split())
    if note_words > 30:
        warn(f"stocks_note is {note_words} words, want one sentence of at most 30 (which day's close, and why if not yesterday)")
    for a in data.get("alerts", []):
        if not a.get("ticker") or not a.get("line"):
            warn("each alert needs 'ticker' and 'line' (copy them from the fetch digest's ALERTS list)")
    st = (data.get("subject_tail") or "").strip()
    if not st:
        warn("no 'subject_tail' (4 to 12 words after the date in the subject line)")
    elif not SUBJECT_WORDS[0] <= len(st.split()) <= SUBJECT_WORDS[1] or "!" in st:
        warn(f"subject_tail is {len(st.split())} words, want {SUBJECT_WORDS[0]} to {SUBJECT_WORDS[1]} and no exclamation mark")
    q = data.get("quote")
    if q and q.get("text"):
        n = len(q["text"].split())
        if not QUOTE_WORDS[0] <= n <= QUOTE_WORDS[1]:
            warn(f"quote is {n} words, want {QUOTE_WORDS[0]} to {QUOTE_WORDS[1]}")
        if not q.get("who"):
            warn("quote has no 'who'")
    odd = data.get("odd")
    if wd == 2 and not (odd and odd.get("headline")):
        warn("Wednesday needs 'odd' (the odd one: headline, text, source, url)")
    if odd and odd.get("headline"):
        n = len(odd.get("text", "").split())
        if not ODD_WORDS[0] <= n <= ODD_WORDS[1]:
            warn(f"odd text is {n} words, want {ODD_WORDS[0]} to {ODD_WORDS[1]}")
        if wd != 2:
            warn("odd is for Wednesdays only; fine in the reference, drop it in a real issue")
    call = data.get("call")
    if wd == 0 and not (call and call.get("claim")):
        warn("Monday needs 'call' (claim, probability 0 to 100, why, resolves)")
    if call and call.get("claim"):
        n = len(call["claim"].split())
        if not CALL_CLAIM_WORDS[0] <= n <= CALL_CLAIM_WORDS[1]:
            warn(f"call claim is {n} words, want {CALL_CLAIM_WORDS[0]} to {CALL_CLAIM_WORDS[1]}")
        if not isinstance(call.get("probability"), int) or not 1 <= call["probability"] <= 99:
            warn("call probability must be an integer from 1 to 99")
        if wd != 0:
            warn("call is for Mondays only; fine in the reference, drop it in a real issue")
    cr = data.get("call_result")
    if wd == 6 and not (cr and cr.get("claim")):
        warn("Sunday needs 'call_result' (claim, probability, outcome yes/no/unresolved, your_call, note, record)")
    if cr and cr.get("claim") and cr.get("outcome") not in ("yes", "no", "unresolved"):
        warn("call_result outcome must be yes, no or unresolved")
    if cr and cr.get("claim") and wd != 6:
        warn("call_result is for Sundays only; fine in the reference, drop it in a real issue")
    for c in data.get("corrections", []):
        n = len((c.get("what", "") + " " + c.get("fix", "")).split())
        if not CORRECTION_WORDS[0] <= n <= CORRECTION_WORDS[1]:
            warn(f"correction '{c.get('what','?')[:40]}' is {n} words, want {CORRECTION_WORDS[0]} to {CORRECTION_WORDS[1]}")
    for t in data.get("threads", []):
        n = len(t.get("status", "").split())
        if t.get("status") and not 15 <= n <= 60:
            warn(f"thread '{t.get('title','?')}' status is {n} words, want 15 to 60")
        for k in ("id", "title", "started", "last"):
            if not t.get(k):
                warn(f"thread '{t.get('title') or t.get('id') or '?'}' is missing '{k}' (the strip needs id, title, started, last, status)")
    shown = live_threads(data)
    if data.get("threads") and not shown:
        warn("no thread has news in the last 2 days, so the 'Still developing' strip will be empty; that is fine if true")
    whys = 0
    for section in data["sections"]:
        title = section["title"]
        brief = section.get("official") or section.get("brief")
        if brief:
            n = len(brief["summary"].split())
            if title == "Explainer":
                lo_e, hi_e = EXPLAINER_WORDS["saturday" if d.weekday() == 5 else "weekday"]
                if not lo_e <= n <= hi_e:
                    warn(f"Explainer is {n} words, want {lo_e} to {hi_e} on a {d.strftime('%A')}")
                if not brief.get("label"):
                    warn("Explainer needs a 'label' (its heading)")
            elif not PARA_WORDS[0] <= n <= PARA_WORDS[1]:
                warn(f"{title}: paragraph is {n} words, want {PARA_WORDS[0]} to {PARA_WORDS[1]}")
        for item in all_items(section):
            n = len(item["summary"].split())
            if not lo <= n <= hi:
                warn(f"{title}: '{item['headline'][:50]}' summary is {n} words, want {lo} to {hi}")
            if "!" in item["headline"] or "!" in item["summary"]:
                warn(f"{title}: '{item['headline'][:50]}' uses an exclamation mark")
            hw = len(item["headline"].split())
            if not HEADLINE_WORDS[0] <= hw <= HEADLINE_WORDS[1]:
                warn(f"{title}: headline '{item['headline'][:50]}' is {hw} words, want {HEADLINE_WORDS[0]} to {HEADLINE_WORDS[1]}")
            if item.get("why"):
                whys += 1
                m = len(item["why"].split())
                if not WHY_WORDS[0] <= m <= WHY_WORDS[1]:
                    warn(f"{title}: 'For you' line on '{item['headline'][:40]}' is {m} words, want {WHY_WORDS[0]} to {WHY_WORDS[1]}")
            if item.get("confidence") and item["confidence"] not in CONFIDENCE:
                warn(f"{title}: unknown confidence '{item['confidence']}' (use {list(CONFIDENCE)})")
            if item.get("thread") and item["thread"] not in thread_titles(data):
                warn(f"{title}: '{item['headline'][:40]}' names thread '{item['thread']}' which is not in 'threads'")
    if whys > MAX_WHY:
        warn(f"{whys} 'For you' lines; at most {MAX_WHY} per issue")


def check_links_and_sources(data):
    names = set(SOURCES.get("outlet_names", []))
    aliases = {k.lower(): v for k, v in SOURCES.get("outlet_aliases", {}).items()}
    seen_urls = {}
    for section in data["sections"]:
        title = section["title"]
        refs = [(i["source"], i.get("url", ""), i["headline"]) for i in all_items(section)]
        brief = section.get("official") or section.get("brief")
        if brief:
            for x in brief.get("sources") or [{"name": brief.get("source", ""), "url": brief.get("url", "")}]:
                refs.append((x.get("name", ""), x.get("url", ""), "(paragraph source)"))
        for source, url, headline in refs:
            if source.lower() in aliases:
                warn(f"{title}: source '{source}' should be written '{aliases[source.lower()]}'")
            elif names and source not in names:
                warn(f"{title}: source '{source}' is not in sources.json outlet_names (fine if it is a new outlet; otherwise use the listed spelling)")
            if not url:
                warn(f"{title}: '{headline[:50]}' has no url")
                continue
            path = urllib.parse.urlparse(url).path.strip("/")
            if len(path) < 8:
                warn(f"{title}: '{headline[:50]}' links to a homepage or section page, not an article: {url}")
            recap = title in ("Explainer", "The week in five", "The week ahead")
            if url in seen_urls and seen_urls[url] != headline and not recap:
                warn(f"{title}: url already used for '{seen_urls[url][:40]}': {url}")
            if not recap:
                seen_urls.setdefault(url, headline)


BALANCE_EXEMPT = {"Apple", "Explainer", "AI in Singapore"}   # Apple's groups are outlets by design


def check_balance(data):
    """No single outlet may supply more than half of a news section's items."""
    for section in data["sections"]:
        title = section["title"]
        if title in BALANCE_EXEMPT:
            continue
        items = all_items(section)
        if len(items) < 3:
            continue
        counts = {}
        for i in items:
            counts[i["source"]] = counts.get(i["source"], 0) + 1
        top, n = max(counts.items(), key=lambda kv: kv[1])
        if n * 2 > len(items):
            warn(f"{title}: {n} of {len(items)} items are from {top}; no outlet may supply more than half a section, swap at least {n - len(items) // 2} for another outlet")


def check_previous(data, previous_path):
    try:
        prev = json.loads(pathlib.Path(previous_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        warn(f"could not read previous brief {previous_path}: {e}")
        return
    if prev.get("date") == data.get("date"):
        warn(f"previous brief has the same date ({prev.get('date')}); skipping repeat check")
        return
    old_urls, old_heads = {}, {}
    for section in prev.get("sections", []):
        if section["title"] in ("The week in five", "The week ahead"):
            continue
        for i in all_items(section):
            old_urls[i.get("url", "").strip()] = i["headline"]
            old_heads[i["headline"].strip().lower()] = section["title"]
    for section in data["sections"]:
        if section["title"] in ("The week in five", "The week ahead"):
            continue
        for i in all_items(section):
            url = i.get("url", "").strip()
            if url and url in old_urls:
                warn(f"{section['title']}: '{i['headline'][:50]}' repeats the previous brief ({prev.get('date')}) by url")
            elif i["headline"].strip().lower() in old_heads:
                warn(f"{section['title']}: '{i['headline'][:50]}' repeats a headline from the previous brief ({prev.get('date')})")


# ---------------------------------------------------------------------------

def main(path: str, previous, archive=None):
    global ARCHIVE
    src = pathlib.Path(path)
    data = json.loads(src.read_text(encoding="utf-8"))
    if archive:
        ARCHIVE = load_archive(archive, data["date"])
    footer = footer_text(data)
    threads = thread_titles(data)
    _FOLLOWUP["fu"] = data.get("build_followup")

    html_out = (
        TEMPLATE.replace("{{TITLE}}", esc(f"Morning brief, {nice_date(data['date'])}"))
        .replace("{{DATE_LINE}}", esc(nice_date(data["date"])))
        .replace("{{WEATHER}}", render_weather(data.get("weather", [])))
        .replace("{{OPENING}}", render_opening(data))
        .replace("{{LEDE}}", esc(data.get("lede", "")) + "</p>" + render_today(data.get("today", "")).lstrip("\n")
                 + render_exam(exam_week(date.fromisoformat(data["date"]))).lstrip("\n")
                 + render_number(data.get("number")).lstrip("\n")
                 + render_quote(data.get("quote")).lstrip("\n")
                 + render_person(data.get("person")).lstrip("\n")
                 + render_threads(live_threads(data)).lstrip("\n")
                 + render_closed(data.get("closed", [])).lstrip("\n")
                 + render_answer(data.get("answer")).lstrip("\n") + "<p style=\"display:none;\">")
        .replace("{{STOCKS}}", render_stocks(data["stocks"], data.get("stocks_note", ""), second_row(data), data))
        .replace("{{SECTIONS}}", "".join(render_section(s, threads) for s in data["sections"])
                 + render_odd(data.get("odd")) + render_try(data.get("try")) + render_call(data.get("call"))
                 + render_quiz(data.get("quiz", [])) + render_call_result(data.get("call_result"))
                 + render_answers(data.get("answers", []), data.get("score", "")) + render_corrections(data.get("corrections")))
        .replace("{{SIGNOFF}}", render_signoff(data.get("signoff", "")))
        .replace("{{FOOTER}}", esc(footer))
    )
    src.with_suffix(".html").write_text(html_out, encoding="utf-8")
    src.with_suffix(".txt").write_text(render_text(data, footer), encoding="utf-8")
    src.with_suffix(".short.txt").write_text(render_short(data), encoding="utf-8")
    src.with_suffix(".spoken.txt").write_text(render_spoken(data), encoding="utf-8")
    src.with_suffix(".subject.txt").write_text(subject_line(data) + "\n", encoding="utf-8")

    check_shape(data)
    check_writing(data)
    check_links_and_sources(data)
    check_balance(data)
    if previous:
        check_previous(data, previous)
    size = len(html_out.encode("utf-8"))
    if size > 100_000:
        warn(f"html is {size:,} bytes; Gmail clips messages above about 102 KB")
    label = exam_week(date.fromisoformat(data["date"]))
    if label:
        print(f"note: {label} per profile.json, so the lighter weekend shape applies")
    print(f"subject: {subject_line(data)}")
    print(f"wrote {src.with_suffix('.html')} ({size:,} bytes), .txt, .short.txt, .spoken.txt and .subject.txt"
          + (f"; {len(ARCHIVE)} archived issues read" if ARCHIVE else ""))


if __name__ == "__main__":
    args = sys.argv[1:]
    previous = archive = None
    if "--previous" in args:
        i = args.index("--previous")
        previous = args[i + 1] if i + 1 < len(args) else None
        del args[i:i + 2]
    if "--archive" in args:
        i = args.index("--archive")
        archive = args[i + 1] if i + 1 < len(args) else None
        del args[i:i + 2]
    if len(args) != 1:
        sys.exit("usage: python3 build.py briefs/YYYY-MM-DD.json [--previous PATH.json] [--archive DIR]")
    main(args[0], previous, archive)
