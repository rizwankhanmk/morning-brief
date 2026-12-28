#!/usr/bin/env python3
"""
Gather everything the morning brief needs in one go, so the model reads one
digest instead of making a dozen network calls.

    python3 fetch.py OUTDIR                 # weather, stocks, indices, every feed
    python3 fetch.py OUTDIR --only feeds    # or weather, stocks
    python3 fetch.py article OUTDIR URL...  # plain text of article pages, one file each

Writes OUTDIR/fetch.json (everything, machine-readable) and OUTDIR/digest.txt
(what to read: weather, prices, then feed items per section with date, title,
link and a short description, newest first, within each section's window).
Failures are listed at the top of the digest, never hidden. Python 3 standard
library only; sources come from sources.json next to this file.
"""
import concurrent.futures as cf
import email.utils
import html
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parent
SOURCES = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
SGT = ZoneInfo("Asia/Singapore")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
TIMEOUT = 25

# Section key in sources.json -> (hours of freshness, max items to show in the digest)
WINDOWS = {
    "apple_official": (72, 15),
    "apple_9to5mac": (48, 25),
    "apple_macrumors": (48, 25),
    "singapore": (48, 40),
    "india": (48, 40),
    "world": (48, 40),
    "ai_singapore": (48, 30),
    "ai_startups_sea": (168, 40),
    "ai_worldwide": (48, 60),
}


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def get(url: str, ua: str = UA, timeout: int = TIMEOUT, headers: dict | None = None) -> bytes:
    h = {"User-Agent": ua, "Accept": "*/*"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def try_get(url: str, headers: dict | None = None, **kw):
    """Return (bytes, None) or (None, 'reason')."""
    try:
        return get(url, headers=headers, **kw), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:  # URLError, timeout, TLS
        return None, type(e).__name__ + (f": {e}" if str(e) else "")


# ---------------------------------------------------------------------------
# Weather
# ---------------------------------------------------------------------------

def icon_from_wmo(code: int, icon_map: dict) -> str:
    for rng, icon in icon_map.items():
        lo, _, hi = rng.partition("-")
        if int(lo) <= code <= int(hi or lo):
            return icon
    return "cloudy"


def icon_from_metno(symbol: str, icon_map: dict) -> str:
    base = symbol.split("_")[0]  # strip _day / _night / _polartwilight
    if "thunder" in base:
        return "thunder"
    if base in icon_map:
        return icon_map[base]
    if "rain" in base or "sleet" in base:
        return "rain" if "heavy" in base else "showers"
    if "snow" in base:
        return "rain"
    return "cloudy"


def weather_metno(city: dict, w: dict) -> dict:
    url = w["fallback_api"].format(lat=city["lat"], lon=city["lon"])
    raw = get(url, ua="morning-brief/1.0 github.com/rizwankhanmk/morning-brief")
    return parse_metno(json.loads(raw), city, w)


def parse_metno(data: dict, city: dict, w: dict) -> dict:
    tz = ZoneInfo(city["tz"])
    today = datetime.now(tz).date()
    temps, symbols = [], []
    for ts in data["properties"]["timeseries"]:
        t = datetime.fromisoformat(ts["time"].replace("Z", "+00:00")).astimezone(tz)
        if t.date() != today:
            continue
        d = ts["data"]
        temps.append(d["instant"]["details"]["air_temperature"])
        sym = (d.get("next_6_hours") or d.get("next_1_hours") or {}).get("summary", {}).get("symbol_code")
        if sym and 7 <= t.hour <= 19:
            symbols.append(sym)
    if not temps:
        raise ValueError("met.no returned no hours for today")
    icon = "cloudy"
    if symbols:
        ranked = {s: symbols.count(s) for s in symbols}
        icon = icon_from_metno(max(ranked, key=ranked.get), w["metno_icon_map"])
    return {"city": city["city"], "icon": icon, "high": round(max(temps)), "low": round(min(temps)), "source": "met.no"}


def weather_openmeteo(city: dict, w: dict) -> dict:
    url = w["api"].format(lat=city["lat"], lon=city["lon"], tz=city["tz"])
    return parse_openmeteo(json.loads(get(url)), city, w)


def parse_openmeteo(data: dict, city: dict, w: dict) -> dict:
    if "daily" not in data:
        raise ValueError(data.get("reason") or "no daily block")
    d = data["daily"]
    return {"city": city["city"], "icon": icon_from_wmo(int(d["weather_code"][0]), w["icon_map"]),
            "high": round(float(d["temperature_2m_max"][0])), "low": round(float(d["temperature_2m_min"][0])),
            "source": "Open-Meteo"}


def fetch_weather(failures: list) -> list:
    w = SOURCES["weather"]
    out = []
    for city in w["cities"]:
        for fn in (weather_metno, weather_openmeteo):
            try:
                out.append(fn(city, w))
                break
            except Exception as e:
                failures.append(f"weather {city['city']} via {fn.__name__}: {type(e).__name__}: {str(e)[:80]}")
    return out


# ---------------------------------------------------------------------------
# Stocks and indices
# ---------------------------------------------------------------------------

def parse_yahoo(data: dict) -> dict:
    res = data["chart"]["result"][0]
    tz = ZoneInfo(res["meta"].get("exchangeTimezoneName", "UTC"))
    closes = res["indicators"]["quote"][0]["close"]
    stamps = res["timestamp"]
    rows = [(s, c) for s, c in zip(stamps, closes) if c is not None]
    # Drop a bar for a session still in progress: its timestamp is today and the
    # market has not closed, so prefer the previous complete bar.
    now = datetime.now(tz)
    if len(rows) >= 2 and datetime.fromtimestamp(rows[-1][0], tz).date() == now.date() and res["meta"].get("currentTradingPeriod"):
        close_at = res["meta"]["currentTradingPeriod"]["regular"]["end"]
        if now.timestamp() < close_at:
            rows = rows[:-1]
    if len(rows) < 2:
        raise ValueError("fewer than two closes")
    (t0, prev), (t1, last) = rows[-2], rows[-1]
    return {"price": round(last, 2), "prev": round(prev, 2), "change": round(last - prev, 2),
            "change_pct": round((last - prev) / prev * 100, 2),
            "close_date": datetime.fromtimestamp(t1, tz).strftime("%A %-d %B"),
            "prev_date": datetime.fromtimestamp(t0, tz).strftime("%A %-d %B")}


STOOQ = "https://stooq.com/q/d/l/?s={sym}&i=d"  # daily CSV: Date,Open,High,Low,Close,Volume


def parse_stooq(raw: bytes) -> dict:
    rows = [r.split(",") for r in raw.decode("utf-8", "ignore").strip().splitlines()[1:] if r.count(",") >= 4]
    rows = [r for r in rows if r[4] not in ("", "N/D")]
    if len(rows) < 2:
        raise ValueError("fewer than two closes")
    (d0, *_, c0, _v0), (d1, *_, c1, _v1) = rows[-2], rows[-1]
    prev, last = float(c0), float(c1)
    return {"price": round(last, 2), "prev": round(prev, 2), "change": round(last - prev, 2),
            "change_pct": round((last - prev) / prev * 100, 2),
            "close_date": datetime.fromisoformat(d1).strftime("%A %-d %B"),
            "prev_date": datetime.fromisoformat(d0).strftime("%A %-d %B")}


TWELVE = "https://api.twelvedata.com/time_series?symbol={sym}&interval=1day&outputsize=3{exchange}"


def parse_twelvedata(data: dict) -> dict:
    if data.get("status") == "error" or "values" not in data:
        raise ValueError(str(data.get("message", "no values"))[:80])
    rows = [v for v in data["values"] if v.get("close")]  # newest first
    if len(rows) < 2:
        raise ValueError("fewer than two closes")
    last, prev = float(rows[0]["close"]), float(rows[1]["close"])
    d1, d0 = rows[0]["datetime"][:10], rows[1]["datetime"][:10]
    return {"price": round(last, 2), "prev": round(prev, 2), "change": round(last - prev, 2),
            "change_pct": round((last - prev) / prev * 100, 2),
            "close_date": datetime.fromisoformat(d1).strftime("%A %-d %B"),
            "prev_date": datetime.fromisoformat(d0).strftime("%A %-d %B")}


def quote_twelvedata(t: dict):
    """Twelve Data: key from TWELVEDATA_API_KEY (set it on the task's cloud environment),
    or injected by the network proxy if a secret is saved for api.twelvedata.com."""
    import os
    sym = t.get("twelvedata")
    if not sym:
        return None, "no twelvedata symbol in sources.json"
    exchange = f"&exchange={t['exchange']}" if t.get("exchange") else ""
    url = TWELVE.format(sym=sym, exchange=exchange)
    key = os.environ.get("TWELVEDATA_API_KEY", "").strip()
    headers = {"User-Agent": "morning-brief/1.0", "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"apikey {key}"
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}" + (" (set TWELVEDATA_API_KEY)" if e.code == 401 else "")
    except Exception as e:
        return None, type(e).__name__
    try:
        return parse_twelvedata(json.loads(raw)), None
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:60]}"


ALPHA = "https://www.alphavantage.co/query?function=TIME_SERIES_DAILY&symbol={sym}&outputsize=compact&apikey={key}"
EODHD = "https://eodhd.com/api/eod/{sym}?period=d&order=d&fmt=json&api_token={key}"


def _two_closes(pairs):
    """pairs: [(date 'YYYY-MM-DD', close float)] newest first."""
    if len(pairs) < 2:
        raise ValueError("fewer than two closes")
    (d1, last), (d0, prev) = pairs[0], pairs[1]
    return {"price": round(last, 2), "prev": round(prev, 2), "change": round(last - prev, 2),
            "change_pct": round((last - prev) / prev * 100, 2),
            "close_date": datetime.fromisoformat(d1).strftime("%A %-d %B"),
            "prev_date": datetime.fromisoformat(d0).strftime("%A %-d %B")}


def parse_alphavantage(data: dict) -> dict:
    series = data.get("Time Series (Daily)")
    if not series:
        raise ValueError(str(data.get("Note") or data.get("Information") or data.get("Error Message") or "no series")[:80])
    pairs = sorted(((d, float(v["4. close"])) for d, v in series.items()), reverse=True)
    return _two_closes(pairs)


def parse_eodhd(data) -> dict:
    if not isinstance(data, list):
        raise ValueError(str(data)[:80])
    rows = [r for r in data if r.get("close") is not None]
    return _two_closes([(r["date"], float(r["close"])) for r in rows[:2]])


def quote_keyed(t: dict, field: str, env: str, url_tpl: str, parser):
    """A keyed provider: symbol from sources.json field, key from the environment."""
    import os
    sym = t.get(field)
    key = os.environ.get(env, "").strip()
    if not sym:
        return None, f"no {field} symbol"
    if not key:
        return None, f"no {env}"
    raw, err = try_get(url_tpl.format(sym=sym, key=key), headers=JSON_HEADERS if "JSON_HEADERS" in globals() else None)
    if err:
        return None, err
    try:
        return parser(json.loads(raw)), None
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:60]}"


def quote_one(t: dict):
    """Yahoo (two hosts, one retry on 429), then whichever keyed provider has a key
    (Twelve Data, Alpha Vantage, EODHD), then Stooq where it carries the symbol."""
    import time
    errs = []
    for host in ("query1", "query2"):
        url = SOURCES["stocks"]["yahoo_chart"].format(yahoo=t["yahoo"]).replace("query1", host)
        raw, err = try_get(url)
        if err and "429" in err:
            time.sleep(2.5)
            raw, err = try_get(url)
        if err:
            errs.append(f"yahoo {host}: {err}")
            continue
        try:
            return parse_yahoo(json.loads(raw)), None
        except Exception as e:
            errs.append(f"yahoo {host}: {type(e).__name__}: {str(e)[:60]}")
    q, err = quote_twelvedata(t)
    if q:
        return q, None
    errs.append(f"twelvedata: {err}")
    for name, field, env, tpl, parser in (("alphavantage", "alphavantage", "ALPHAVANTAGE_API_KEY", ALPHA, parse_alphavantage),
                                          ("eodhd", "eodhd", "EODHD_API_KEY", EODHD, parse_eodhd)):
        q, err = quote_keyed(t, field, env, tpl, parser)
        if q:
            return q, None
        errs.append(f"{name}: {err}")
    if t.get("stooq"):
        raw, err = try_get(STOOQ.format(sym=t["stooq"]))
        if not err:
            try:
                return parse_stooq(raw), None
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:60]}"
        errs.append(f"stooq: {err}")
    return None, "; ".join(errs)


def fetch_quotes(entries: list, failures: list, kind: str) -> list:
    out = []
    for t in entries:
        q, err = quote_one(t)
        if err:
            failures.append(f"{kind} {t['display']}: {err}")
            continue
        out.append({"ticker": t["display"], "name": t["name"], "currency": t.get("currency", ""), **q})
    return out


# ---------------------------------------------------------------------------
# Watchlist: 52-week lows and highs
# ---------------------------------------------------------------------------

def parse_yahoo_history(data: dict) -> list:
    """[(date, close)] oldest first from a range=1y chart response."""
    res = data["chart"]["result"][0]
    tz = ZoneInfo(res["meta"].get("exchangeTimezoneName", "UTC"))
    out = []
    for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c is not None:
            out.append((datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d"), float(c)))
    return out


def history_one(t: dict) -> tuple:
    """A year of daily closes: Yahoo range=1y, then Twelve Data, Alpha Vantage full, EODHD, Stooq."""
    import os
    errs = []
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{t['yahoo']}?range=1y&interval=1d"
        raw, err = try_get(url)
        if not err:
            try:
                return parse_yahoo_history(json.loads(raw)), None
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:50]}"
        errs.append(f"yahoo {host}: {err}")
    key = os.environ.get("TWELVEDATA_API_KEY", "").strip()
    if t.get("twelvedata") and key:
        ex = f"&exchange={t['exchange']}" if t.get("exchange") else ""
        raw, err = try_get(f"https://api.twelvedata.com/time_series?symbol={t['twelvedata']}&interval=1day&outputsize=260{ex}",
                           headers={"Authorization": f"apikey {key}", "Accept": "application/json"})
        if not err:
            try:
                d = json.loads(raw)
                return sorted((v["datetime"][:10], float(v["close"])) for v in d["values"] if v.get("close")), None
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:50]}"
        errs.append(f"twelvedata: {err}")
    key = os.environ.get("ALPHAVANTAGE_API_KEY", "").strip()
    if t.get("alphavantage") and key:
        raw, err = try_get(ALPHA.format(sym=t["alphavantage"], key=key).replace("outputsize=compact", "outputsize=full"), headers=JSON_HEADERS)
        if not err:
            try:
                series = json.loads(raw)["Time Series (Daily)"]
                return sorted((d, float(v["4. close"])) for d, v in series.items())[-260:], None
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:50]}"
        errs.append(f"alphavantage: {err}")
    key = os.environ.get("EODHD_API_KEY", "").strip()
    if t.get("eodhd") and key:
        raw, err = try_get(EODHD.format(sym=t["eodhd"], key=key).replace("order=d", "order=a"), headers=JSON_HEADERS)
        if not err:
            try:
                return [(r["date"], float(r["close"])) for r in json.loads(raw) if r.get("close") is not None][-260:], None
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:50]}"
        errs.append(f"eodhd: {err}")
    if t.get("stooq"):
        raw, err = try_get(STOOQ.format(sym=t["stooq"]))
        if not err:
            try:
                rows = [r.split(",") for r in raw.decode("utf-8", "ignore").strip().splitlines()[1:] if r.count(",") >= 4]
                return [(r[0], float(r[4])) for r in rows if r[4] not in ("", "N/D")][-260:], None
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:50]}"
        errs.append(f"stooq: {err}")
    return None, "; ".join(errs)


def fetch_watch(failures: list, cache_path) -> dict:
    """Quotes for the watch list, 52-week context from the cache (refreshed from history
    when stale), and the alerts the rules in sources.json produce."""
    rules = SOURCES["stocks"].get("watch_rules", {})
    near = float(rules.get("near_low_pct", 3))
    drop = float(rules.get("day_drop_pct", 5))
    refresh = int(rules.get("refresh_days", 7))
    cache = {}
    if cache_path:
        try:
            cache = json.loads(pathlib.Path(cache_path).read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            cache = {}
    today = datetime.now(SGT).date()
    rows, alerts = [], []
    for t in SOURCES["stocks"].get("watch", []):
        sym = t["display"]
        entry = cache.get(sym) or {}
        stale = True
        if entry.get("as_of"):
            try:
                stale = (today - datetime.fromisoformat(entry["as_of"]).date()).days >= refresh
            except ValueError:
                stale = True
        if stale:
            hist, err = history_one(t)
            if hist:
                year = [c for _, c in hist][-252:]
                entry = {"low52": round(min(year), 2), "low52_date": min(hist[-252:], key=lambda x: x[1])[0],
                         "high52": round(max(year), 2), "as_of": today.isoformat(), "days": len(year)}
                cache[sym] = entry
            else:
                failures.append(f"watch {sym} history: {err}")
        q, err = quote_one(t)
        if err:
            failures.append(f"watch {sym}: {err}")
            continue
        close = q["price"]
        flags = []
        low = entry.get("low52")
        if low is not None:
            if close <= low:
                flags.append("new 52-week low")
                entry["low52"], entry["low52_date"] = close, q.get("close_date", "")
                cache[sym] = entry
            elif close <= low * (1 + near / 100):
                flags.append(f"within {near:g}% of its 52-week low")
        if q["change_pct"] <= -drop:
            flags.append(f"down {abs(q['change_pct']):.1f}% in a day")
        above = ((close - low) / low * 100) if low else None
        row = {"ticker": sym, "name": t["name"], "currency": t.get("currency", ""), "close": close, "change_pct": q["change_pct"],
               "close_date": q.get("close_date", ""), "low52": low, "low52_date": entry.get("low52_date"), "high52": entry.get("high52"),
               "pct_above_low": round(above, 1) if above is not None else None, "flags": flags}
        rows.append(row)
        if flags:
            alerts.append({"ticker": sym, "name": t["name"], "kind": flags[0],
                           "line": f"{t['name']} ({sym}) closed at {t.get('currency','')}{close:,.2f} on {q.get('close_date','')}, {', '.join(flags)}"
                                   + (f"; the 52-week low is {t.get('currency','')}{low:,.2f} from {entry.get('low52_date','')}" if low else "") + "."})
    if cache_path:
        try:
            pathlib.Path(cache_path).write_text(json.dumps(cache, indent=1), encoding="utf-8")
        except OSError as e:
            failures.append(f"watch cache not written: {e}")
    return {"rows": rows, "alerts": alerts}


# ---------------------------------------------------------------------------
# Feeds
# ---------------------------------------------------------------------------

TAG = re.compile(r"<[^>]+>")
WS = re.compile(r"\s+")


def clean(text: str, limit: int = 220) -> str:
    text = html.unescape(TAG.sub(" ", text or ""))
    text = WS.sub(" ", text).strip()
    return text[:limit].rsplit(" ", 1)[0] + "…" if len(text) > limit else text


def parse_date(value: str):
    if not value:
        return None
    try:
        return email.utils.parsedate_to_datetime(value).astimezone(timezone.utc)
    except Exception:
        pass
    try:
        v = value.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(v)
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except Exception:
        return None


def local(el, *names):
    """First child whose local tag name is one of names, ignoring namespaces.
    (Elements without children are falsy, so never chain these with `or`.)"""
    for name in names:
        for child in el:
            if child.tag.split("}")[-1] == name:
                return child
    return None


def text_of(el) -> str:
    return (el.text or "") if el is not None else ""


def parse_feed(raw: bytes) -> list:
    root = ET.fromstring(raw)
    items = []
    channel = local(root, "channel")
    if channel is not None:  # RSS 2.0
        for it in channel:
            if it.tag.split("}")[-1] != "item":
                continue
            items.append({"title": clean(text_of(local(it, "title")), 200),
                          "link": text_of(local(it, "link")).strip(),
                          "date": parse_date(text_of(local(it, "pubDate", "date"))),
                          "desc": clean(text_of(local(it, "description")))})
    else:  # Atom
        for it in root:
            if it.tag.split("}")[-1] != "entry":
                continue
            href = ""
            for l in it:
                if l.tag.split("}")[-1] == "link" and l.get("rel", "alternate") == "alternate":
                    href = l.get("href", ""); break
            items.append({"title": clean(text_of(local(it, "title")), 200), "link": href,
                          "date": parse_date(text_of(local(it, "published", "updated"))),
                          "desc": clean(text_of(local(it, "summary", "content")))})
    return items


ITEM_RX = re.compile(r"(?is)<item[\s>].*?</item>")
FIELD_RX = {k: re.compile(rf"(?is)<{k}[^>]*>(.*?)</{k}>") for k in ("title", "link", "pubDate", "description")}
CDATA = re.compile(r"(?s)<!\[CDATA\[(.*?)\]\]>")


def parse_feed_lenient(raw: bytes) -> list:
    """Regex pass for feeds whose XML does not parse (unescaped ampersands, stray bytes)."""
    text = raw.decode("utf-8", "ignore")
    items = []
    for block in ITEM_RX.findall(text):
        f = {}
        for k, rx in FIELD_RX.items():
            m = rx.search(block)
            v = m.group(1) if m else ""
            cm = CDATA.search(v)
            f[k] = (cm.group(1) if cm else v).strip()
        if not f["title"]:
            continue
        items.append({"title": clean(f["title"], 200), "link": f["link"], "date": parse_date(f["pubDate"]), "desc": clean(f["description"])})
    return items


def fetch_feed(key: str, url: str):
    raw, err = try_get(url)
    if err:
        return key, url, None, err
    try:
        items = parse_feed(raw)
    except ET.ParseError as e:
        items = parse_feed_lenient(raw)
        if not items:
            return key, url, None, f"not a feed ({e})"
    return key, url, items, None


def fetch_feeds(failures: list) -> dict:
    jobs = [(k, u) for k in WINDOWS for u in SOURCES.get(k, []) if u.startswith("http")]
    now = datetime.now(timezone.utc)
    out = {k: [] for k in WINDOWS}
    with cf.ThreadPoolExecutor(8) as ex:
        for key, url, items, err in ex.map(lambda j: fetch_feed(*j), jobs):
            if err:
                failures.append(f"feed {key} {url}: {err}")
                continue
            hours, _ = WINDOWS[key]
            host = re.sub(r"^www\.", "", url.split("/")[2])
            fresh = [dict(i, feed=host) for i in items if i["date"] and now - i["date"] <= timedelta(hours=hours)]
            if not fresh:
                failures.append(f"feed {key} {url}: reachable but nothing in the last {hours}h")
            out[key].extend(fresh)
    for k in out:
        seen = set(); dedup = []
        for i in sorted(out[k], key=lambda i: i["date"], reverse=True):
            if i["link"] in seen:
                continue
            seen.add(i["link"]); dedup.append(i)
        out[k] = dedup
    return out


# ---------------------------------------------------------------------------
# Articles
# ---------------------------------------------------------------------------

def article_text(raw: bytes, limit: int = 6000) -> str:
    t = raw.decode("utf-8", errors="ignore")
    t = re.sub(r"(?is)<(script|style|noscript|svg|header|footer|nav|aside)[^>]*>.*?</\1>", " ", t)
    m = re.search(r"(?is)<article[^>]*>(.*?)</article>", t)
    body = m.group(1) if m else t
    paras = [clean(p, 10_000) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", body)]
    paras = [p for p in paras if len(p) > 40]
    text = "\n".join(paras) if paras else clean(body, limit)
    return text[:limit]


def fetch_articles(outdir: pathlib.Path, urls: list):
    outdir.mkdir(parents=True, exist_ok=True)
    for n, url in enumerate(urls, 1):
        raw, err = try_get(url)
        path = outdir / f"article-{n}.txt"
        if err:
            path.write_text(f"FAILED {url}\n{err}\n", encoding="utf-8")
            print(f"{path}: FAILED {err} {url}")
            continue
        text = article_text(raw)
        path.write_text(f"{url}\n\n{text}\n", encoding="utf-8")
        print(f"{path}: {len(text)} chars {url}")


# ---------------------------------------------------------------------------
# Digest
# ---------------------------------------------------------------------------

def digest(data: dict) -> str:
    out = [f"MORNING BRIEF FETCH, {datetime.now(SGT).strftime('%A %-d %B %Y %H:%M')} Singapore time", ""]
    if data["failures"]:
        out += ["FAILURES (use web search for anything listed here):"] + [f"  - {f}" for f in data["failures"]] + [""]
    out.append("WEATHER")
    for w in data["weather"]:
        out.append(f"  {w['city']}: {w['icon']} {w['high']}/{w['low']} ({w['source']})")
    out += ["", "STOCKS (most recent completed close, previous close; first three are the big row, then the second row)"]
    for s in data["stocks"] + data.get("watch_row", []) + data["indices"]:
        low = f"  52w low {s['currency']}{s['low52']:,.2f} ({s.get('low52_date','')})" if s.get("low52") else "  52w low unknown"
        out.append(f"  {s['ticker']:8} {s['currency']}{s['price']:,.2f}  {s['change']:+.2f} ({s['change_pct']:+.2f}%)  close {s['close_date']}, previous {s['prev_date']}{low}")
    w = data.get("watch") or {}
    if w.get("rows") or w.get("alerts"):
        out += ["", "WATCHLIST (close, day change, 52-week low and how far above it)"]
        for r in w["rows"]:
            lo = f"low {r['currency']}{r['low52']:,.2f} ({r['low52_date']}), {r['pct_above_low']:+.1f}% above" if r.get("low52") else "52-week low unknown"
            out.append(f"  {r['ticker']:6} {r['currency']}{r['close']:,.2f}  {r['change_pct']:+.2f}%  {lo}" + (f"  <-- {', '.join(r['flags'])}" if r["flags"] else ""))
        out += ["", "ALERTS (copy these into the JSON 'alerts' list and send a push notification):" if w.get("alerts") else "ALERTS: none today"]
        for a in w.get("alerts", []):
            out.append(f"  - {a['line']}")
    for key, items in data["feeds"].items():
        hours, limit = WINDOWS[key]
        out += ["", f"== {key.upper()}  ({len(items)} fresh items in the last {hours}h; showing {min(len(items), limit)})"]
        for i in items[:limit]:
            when = i["date"].astimezone(SGT).strftime("%a %d %b %H:%M")
            out.append(f"  [{when}] {i['title']}  <{i['feed']}>")
            out.append(f"      {i['link']}")
            if i["desc"]:
                out.append(f"      {i['desc']}")
    return "\n".join(out) + "\n"


def main(argv):
    if argv and argv[0] == "article":
        if len(argv) < 3:
            sys.exit("usage: python3 fetch.py article OUTDIR URL...")
        fetch_articles(pathlib.Path(argv[1]), argv[2:])
        return
    if not argv:
        sys.exit("usage: python3 fetch.py OUTDIR [--only weather|stocks|feeds|watch] [--watch-cache PATH]")
    outdir = pathlib.Path(argv[0]); outdir.mkdir(parents=True, exist_ok=True)
    only = argv[argv.index("--only") + 1] if "--only" in argv else None
    watch_cache = argv[argv.index("--watch-cache") + 1] if "--watch-cache" in argv else None
    failures = []
    data = {"generated": datetime.now(SGT).isoformat(timespec="minutes"), "weather": [], "stocks": [], "watch_row": [], "indices": [], "watch": {}, "feeds": {}, "failures": failures}
    if only in (None, "weather"):
        data["weather"] = fetch_weather(failures)
    if only in (None, "stocks"):
        data["stocks"] = fetch_quotes(SOURCES["stocks"]["tickers"], failures, "stock")
        data["indices"] = fetch_quotes(SOURCES["stocks"].get("indices", []), failures, "index")
        data["watch_row"] = fetch_quotes(SOURCES["stocks"].get("watch_row", []), failures, "stock")
    if only in (None, "watch", "stocks"):
        data["watch"] = fetch_watch(failures, watch_cache)
        lows = {r["ticker"]: (r.get("low52"), r.get("low52_date")) for r in data["watch"].get("rows", []) if r.get("low52")}
        for s in data["stocks"] + data.get("watch_row", []):
            if s["ticker"] in lows:
                s["low52"], s["low52_date"] = lows[s["ticker"]]
    if only in (None, "feeds"):
        data["feeds"] = fetch_feeds(failures)
    text = digest(data)
    (outdir / "digest.txt").write_text(text, encoding="utf-8")
    (outdir / "fetch.json").write_text(json.dumps(data, default=str, indent=1, ensure_ascii=False), encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main(sys.argv[1:])
