"""Build market feed JSON files for the VRChat world (served from GitHub Pages).

Stdlib only. Usage:
    python build_feeds.py [out_dir]          # live + all replays
    python build_feeds.py out_dir --live     # live only (cron during market hours)
    python build_feeds.py --self-test

Output (prices in integer cents, all tickers aligned to the SPY timeline):
    {"v":1,"id":"live","mode":"live"|"replay","title":str,"lesson":str,"asOf":"2026-12-06T19:30:00Z",
     "secPerBar":int,"t":[unix,...],"tickers":[{"s":"AAPL","n":"Apple","c":[cents,...]}]}

Data source: Yahoo Finance chart endpoint. Yahoo's terms do not allow redistribution:
private testing only until a provider with display/redistribution rights is chosen (see Docs/DESIGN.md).
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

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


def write(out_dir: str, f: dict) -> None:
    validate(f)
    os.makedirs(os.path.join(out_dir, "feeds"), exist_ok=True)
    path = os.path.join(out_dir, "feeds", f["id"] + ".json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(f, fh, separators=(",", ":"))
    print(f"wrote {path}: {len(f['t'])} bars")


def unix(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def build_live(out_dir: str) -> None:
    # 5d so 24/7 crypto still overlaps the last stock session on weekends/holidays
    times, tickers = build({"interval": "1m", "range": "5d"}, daily=False)
    write(out_dir, feed("live", "live", "Live Market (delayed)", "Real prices from today's session, refreshed about every 15 minutes.", 0, times, tickers))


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
