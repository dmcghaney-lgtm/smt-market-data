"""Build market feed JSON files for the VRChat world (served from GitHub Pages).

Stdlib only. Usage:
    python build_feeds.py [out_dir]          # live + all replays
    python build_feeds.py out_dir --live     # live only (cron during market hours)
    python build_feeds.py --self-test

Output (prices in integer cents, all tickers aligned to the SPY timeline):
    {"v":1,"id":"live","mode":"live"|"replay","title":str,"lesson":str,"asOf":"2026-12-06T19:30:00Z",
     "secPerBar":int,"t":[unix,...],"tickers":[{"s":"AAPL","n":"Apple","c":[cents,...]}]}
Live feed only, for paper options trading (OptionsBook.cs):
    "mortgageRateBp":int (Freddie Mac PMMS 30-yr, latest weekly), "today":etDay, "settledDay":etDay, "asOfText":"Fri Dec 4, 3:45 PM ET", "dd":[etDay,...] (daily bars)
    ticker += "dc":[daily close cents aligned to dd], "o":[{"e":expiryUnix,"k":[strike cents],
              "cb","ca","pb","pa":[call/put bid/ask cents], "ci","pi":[call/put IV per mille]}]
    etDay = unix // 86400 of the US trading date (Yahoo daily bars open 9:30 ET, expiries are 00:00 UTC).

Data source: Yahoo Finance chart endpoint. Yahoo's terms do not allow redistribution:
private testing only until a provider with display/redistribution rights is chosen (see Docs/DESIGN.md).
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
CHART = "https://query2.finance.yahoo.com/v8/finance/chart/"
TIMEOUT_S = 20
REQUEST_GAP_S = 0.4  # be polite to the endpoint
MAX_LIVE_BARS = 390  # one regular session of 1-minute bars

# Same 8 slots as the simulated market: 5 stocks, 1 ETF, 1 crypto, 1 meme stock.
TICKERS = [
    ("AAPL", "Apple"), ("TSLA", "Tesla"), ("NVDA", "Nvidia"), ("JPM", "JPMorgan Chase"),
    ("XOM", "ExxonMobil"), ("SPY", "S&P 500 ETF"), ("BTC-USD", "Bitcoin"), ("GME", "GameStop"),
]
CLOCK = "SPY"  # timeline every ticker is aligned to
NO_OPTIONS = {"BTC-USD"}
OPTIONS = "https://query2.finance.yahoo.com/v7/finance/options/"
NY = ZoneInfo("America/New_York")
MAX_EXPIRIES = 7      # nearest expiry + Friday expiries
MAX_DTE = 45          # days out for Friday expiries
STRIKES_PER_EXPIRY = 16
CLOSE_FINAL_AFTER = (16, 15)  # ET; daily close treated as final for settlement after this time

REPLAYS = [
    {"id": "covid-2020", "title": "COVID Crash & Recovery (2020)", "start": "2020-01-02", "end": "2020-06-30", "secPerBar": 4,
     "lesson": "Markets fell over 30% in a month, then recovered fast. Stop-losses limited damage; panic selling at the bottom locked in losses."},
    {"id": "meme-2021", "title": "GameStop Short Squeeze (2021)", "start": "2020-12-01", "end": "2021-03-31", "secPerBar": 4,
     "lesson": "Shorts lost big when GME exploded. Shorting has unlimited risk; hype rallies can reverse just as fast."},
    {"id": "bear-2022", "title": "Rate-Hike Bear Market (2022)", "start": "2022-01-03", "end": "2022-10-31", "secPerBar": 3,
     "lesson": "Rising interest rates pushed most stocks down for months. Trend-following and patience beat buying every dip."},
    {"id": "ai-2023", "title": "AI Boom (2023)", "start": "2023-01-03", "end": "2023-12-29", "secPerBar": 3,
     "lesson": "Nvidia tripled on AI demand. Diversify: one sector can lead while others lag."},
]


def fetch_chart(symbol: str, params: dict) -> tuple[list[int], list[float | None]]:
    url = CHART + urllib.parse.quote(symbol) + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        data = json.load(r)
    result = (data.get("chart") or {}).get("result")
    if not result:
        raise RuntimeError(f"{symbol}: no chart result ({(data.get('chart') or {}).get('error')})")
    res = result[0]
    times = res.get("timestamp") or []
    closes = res["indicators"]["quote"][0].get("close") or []
    time.sleep(REQUEST_GAP_S)
    return times, closes


def day_key(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def align(clock_times: list[int], times: list[int], closes: list, daily: bool) -> list[int]:
    """Closes (cents) for each clock timestamp, forward-filled; leading gaps back-filled."""
    key = day_key if daily else (lambda t: t // 60)
    by_key = {key(t): c for t, c in zip(times, closes) if c is not None}
    out, last = [], None
    for t in clock_times:
        c = by_key.get(key(t), last)
        last = c
        out.append(None if c is None else int(round(c * 100)))
    first = next((v for v in out if v is not None), None)
    if first is None:
        raise RuntimeError("no usable prices")
    return [first if v is None else v for v in out]


def build(params: dict, daily: bool) -> tuple[list[int], list[dict]]:
    clock_times, clock_closes = fetch_chart(CLOCK, params)
    clock_times = [t for t, c in zip(clock_times, clock_closes) if c is not None]
    if not daily:  # keep only the most recent session of the clock ticker
        last_day = day_key(clock_times[-1])
        clock_times = [t for t in clock_times if day_key(t) == last_day][-MAX_LIVE_BARS:]
    tickers = []
    for sym, name in TICKERS:
        times, closes = fetch_chart(sym, params)
        tickers.append({"s": sym.replace("-USD", ""), "n": name, "c": align(clock_times, times, closes, daily)})
    return clock_times, tickers


def feed(fid: str, mode: str, title: str, lesson: str, sec_per_bar: int, times: list[int], tickers: list[dict]) -> dict:
    return {"v": 1, "id": fid, "mode": mode, "title": title, "lesson": lesson,
            "asOf": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "secPerBar": sec_per_bar, "t": times, "tickers": tickers}


def validate(f: dict) -> None:
    n = len(f["t"])
    assert n >= 2, f"{f['id']}: too few bars ({n})"
    assert len(f["tickers"]) == len(TICKERS), f"{f['id']}: expected {len(TICKERS)} tickers"
    for tk in f["tickers"]:
        assert len(tk["c"]) == n, f"{f['id']}/{tk['s']}: {len(tk['c'])} prices vs {n} bars"
        assert all(isinstance(c, int) and c > 0 for c in tk["c"]), f"{f['id']}/{tk['s']}: non-positive price"
        if "dc" in tk:
            assert len(tk["dc"]) == len(f["dd"]), f"{tk['s']}: daily closes misaligned"
        for row in tk.get("o", []):
            assert all(len(row[k]) == len(row["k"]) for k in ("cb", "ca", "pb", "pa", "ci", "pi")), f"{tk['s']}: ragged chain"


def write(out_dir: str, f: dict) -> None:
    validate(f)
    os.makedirs(os.path.join(out_dir, "feeds"), exist_ok=True)
    path = os.path.join(out_dir, "feeds", f["id"] + ".json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(f, fh, separators=(",", ":"))
    print(f"wrote {path}: {len(f['t'])} bars")


def unix(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


class YahooSession:
    """Cookie + crumb handshake required by the options endpoint (chart endpoint needs neither)."""

    def __init__(self):
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        for url in ("https://fc.yahoo.com", "https://finance.yahoo.com/quote/SPY"):
            try:
                self.opener.open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=TIMEOUT_S).read()
            except urllib.error.HTTPError:
                pass  # fc.yahoo.com answers 404 but sets the cookie
        req = urllib.request.Request("https://query2.finance.yahoo.com/v1/test/getcrumb", headers={"User-Agent": UA})
        with self.opener.open(req, timeout=TIMEOUT_S) as r:
            self.crumb = r.read().decode().strip()
        if not self.crumb or "<" in self.crumb:
            raise RuntimeError("no crumb")

    def options(self, symbol: str, expiry: int | None = None) -> dict:
        q = {"crumb": self.crumb, **({"date": expiry} if expiry else {})}
        req = urllib.request.Request(OPTIONS + urllib.parse.quote(symbol) + "?" + urllib.parse.urlencode(q),
                                     headers={"User-Agent": UA, "Accept": "application/json"})
        with self.opener.open(req, timeout=TIMEOUT_S) as r:
            data = json.load(r)
        time.sleep(REQUEST_GAP_S)
        return data["optionChain"]["result"][0]


def et_day(dt: datetime) -> int:
    return int(datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc).timestamp()) // 86400


def choose_expiries(expiries: list[int], today: int) -> list[int]:
    """Nearest expiry (may be today) plus each week's last expiry (Friday, or Thursday on holiday weeks) within MAX_DTE."""
    future = sorted(e for e in expiries if e // 86400 >= today)
    week = lambda e: datetime.fromtimestamp(e, timezone.utc).isocalendar()[:2]
    weekly = [e for i, e in enumerate(future) if i + 1 == len(future) or week(future[i + 1]) != week(e)]
    chosen = future[:1] + [e for e in weekly if e // 86400 - today <= MAX_DTE and e not in future[:1]]
    return chosen[:MAX_EXPIRIES]


def nearest_strikes(strikes: list[float], spot: float, n: int) -> list[float]:
    return sorted(sorted(set(strikes), key=lambda k: (abs(k - spot), k))[:n])


def cents(v) -> int:
    return int(round((v or 0) * 100))


def chain_rows(result: dict, spot: float) -> dict:
    opt = result["options"][0]
    calls = {c["strike"]: c for c in opt.get("calls", [])}
    puts = {p["strike"]: p for p in opt.get("puts", [])}
    ks = nearest_strikes(list(calls) + list(puts), spot, STRIKES_PER_EXPIRY)
    row = {"e": opt["expirationDate"], "k": [cents(k) for k in ks]}
    for side, book in (("c", calls), ("p", puts)):
        row[side + "b"] = [cents(book.get(k, {}).get("bid")) for k in ks]
        row[side + "a"] = [cents(book.get(k, {}).get("ask")) for k in ks]
        row[side + "i"] = [int(round((book.get(k, {}).get("impliedVolatility") or 0) * 1000)) for k in ks]
    return row


def add_options(tickers: list[dict], today: int) -> None:
    try:
        ys = YahooSession()
    except Exception as e:  # options are optional: the feed still publishes stock prices
        print(f"options skipped: {e}")
        return
    for (sym, _), tk in zip(TICKERS, tickers):
        if sym in NO_OPTIONS:
            continue
        try:
            first = ys.options(sym)
            spot = tk["c"][-1] / 100
            rows = []
            for e in choose_expiries(first.get("expirationDates") or [], today):
                res = first if first["options"] and first["options"][0]["expirationDate"] == e else ys.options(sym, e)
                rows.append(chain_rows(res, spot))
            tk["o"] = rows
        except Exception as e:
            print(f"options {sym} skipped: {e}")


def add_daily_closes(f: dict) -> None:
    """Daily closes for settling expired options, plus which day's close is final."""
    params = {"interval": "1d", "range": "3mo"}
    times, closes = fetch_chart(CLOCK, params)
    times = [t for t, c in zip(times, closes) if c is not None]
    f["dd"] = [t // 86400 for t in times]
    for (sym, _), tk in zip(TICKERS, f["tickers"]):
        st, sc = fetch_chart(sym, params)
        tk["dc"] = align(times, st, sc, daily=True)
    now = datetime.now(NY)
    today = et_day(now)
    final_today = (now.hour, now.minute) >= CLOSE_FINAL_AFTER
    f["settledDay"] = max([d for d in f["dd"] if d < today or (d == today and final_today)], default=0)


MORTGAGE_CSV = "https://www.freddiemac.com/pmms/docs/PMMS_history.csv"  # Freddie Mac PMMS (source of FRED MORTGAGE30US)


def parse_pmms_latest(csv_text: str) -> int:
    """Latest 30-year fixed rate (column pmms30, percent) as basis points."""
    lines = csv_text.strip().splitlines()
    col = lines[0].split(",").index("pmms30")
    for line in reversed(lines[1:]):
        cells = line.split(",")
        if len(cells) > col and cells[col].strip() not in ("", "."):
            return int(round(float(cells[col]) * 100))
    raise RuntimeError("no values")


def add_mortgage_rate(f: dict) -> None:
    try:
        req = urllib.request.Request(MORTGAGE_CSV, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            f["mortgageRateBp"] = parse_pmms_latest(r.read().decode("utf-8", "replace"))
    except Exception as e:  # world falls back to a default rate
        print(f"mortgage rate skipped: {e}")


def build_live(out_dir: str) -> None:
    # 5d so 24/7 crypto still overlaps the last stock session on weekends/holidays
    times, tickers = build({"interval": "1m", "range": "5d"}, daily=False)
    f = feed("live", "live", "Live Market (delayed)", "Real prices from today's session, refreshed about every 15 minutes.", 0, times, tickers)
    now = datetime.now(NY)
    f["today"] = et_day(now)
    f["asOfText"] = now.strftime("%a %b %-d, %-I:%M %p ET") if os.name != "nt" else now.strftime("%a %b %d, %I:%M %p ET")
    add_daily_closes(f)
    add_options(tickers, f["today"])
    add_mortgage_rate(f)
    write(out_dir, f)


def build_replays(out_dir: str) -> None:
    for r in REPLAYS:
        params = {"interval": "1d", "period1": unix(r["start"]), "period2": unix(r["end"]) + 86400}
        times, tickers = build(params, daily=True)
        write(out_dir, feed(r["id"], "replay", r["title"], r["lesson"], r["secPerBar"], times, tickers))


def self_test() -> None:
    clock = [0, 60, 120, 180]
    assert align(clock, [60, 180], [10.0, 12.5], daily=False) == [1000, 1000, 1000, 1250]  # back + forward fill
    assert align(clock, clock, [1.0, None, 2.0, None], daily=False) == [100, 100, 200, 200]
    f = feed("x", "replay", "t", "l", 3, clock, [{"s": s, "n": n, "c": [1, 2, 3, 4]} for s, n in TICKERS])
    validate(f)
    try:
        validate({**f, "tickers": f["tickers"][:3]})
        raise AssertionError("validate accepted wrong ticker count")
    except AssertionError as e:
        assert "expected" in str(e)
    fri = unix("2026-12-11")
    mon = unix("2026-12-07")
    today = mon // 86400
    thu_holiday = unix("2026-12-24")
    exps = [unix("2026-12-04"), mon, unix("2026-12-09"), fri, unix("2026-12-21"), thu_holiday, unix("2027-03-19")]
    assert choose_expiries(exps, today) == [mon, fri, thu_holiday]  # past, mid-week, >45d dropped; holiday Thursday kept
    assert nearest_strikes([90, 95, 100, 105, 110, 100], 101, 3) == [95, 100, 105]
    assert parse_pmms_latest("date,pmms30,pmms15" + chr(10) + "11/25/2026,7.21,6.54" + chr(10) + "12/3/2026,,6.5" + chr(10)) == 721
    print("self-test passed")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--self-test" in args:
        self_test()
        sys.exit(0)
    out = next((a for a in args if not a.startswith("--")), os.path.join(os.path.dirname(os.path.abspath(__file__)), "site"))
    build_live(out)
    if "--live" not in args:
        build_replays(out)
