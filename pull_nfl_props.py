#!/usr/bin/env python3
"""
Pull ALL FanDuel NFL player props for every game this week using The Odds API.

Usage (basic):
  python pull_nfl_props.py --api-key YOUR_KEY

Common options:
  --days-from 8                 # look ahead 8 days (default)
  --days-back 0                 # include games from the past N days
  --book fanduel               # bookmaker to filter (default=fanduel)
  --markets player_rushing_yards,player_receiving_yards,player_passing_yards,player_touchdowns,player_rushing_attempts,player_receptions
  --outfile week5_props.csv     # where to save
  --sport americanfootball_nfl  # default

Notes:
- FanDuel “Game Specials / Each Quarter” aren’t always exposed via aggregator APIs.
  This script focuses on standard player-prop markets that ARE returned.
"""

import argparse
import csv
import datetime as dt
import json
import sys
import time
from typing import Dict, List, Any, Optional

import urllib.parse
import urllib.request


BASE = "https://api.the-odds-api.com/v4"

DEFAULT_MARKETS = [
    "player_rushing_yards",
    "player_receiving_yards",
    "player_passing_yards",
    "player_rushing_attempts",
    "player_receptions",
    "player_touchdowns",            # check availability per book/event
    # Add more markets here as you discover them are supported for FanDuel
]

def http_get(url: str, params: Dict[str, Any]) -> (Any, Dict[str, Any]):
    """Simple GET with urllib so you can run this anywhere (no extra deps)."""
    qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    full = f"{url}?{qs}"
    req = urllib.request.Request(full)
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        headers = {k.lower(): v for k, v in resp.getheaders()}
    return data, headers


def american_to_prob(odds: int) -> Optional[float]:
    """Convert American odds to implied probability (no vig removed)."""
    try:
        o = int(odds)
    except Exception:
        return None
    if o > 0:
        return 100.0 / (o + 100.0)
    elif o < 0:
        A = abs(o)
        return A / (A + 100.0)
    return None


def iso_to_local(iso_str: str) -> str:
    """Pretty print commence_time to local ISO without timezone math."""
    # API times are ISO8601 Zulu. We just return it as-is or truncate seconds.
    try:
        return iso_str.replace("Z", "")
    except Exception:
        return iso_str


def fetch_events(api_key: str, sport: str, days_from: int, days_back: int) -> List[Dict[str, Any]]:
    """List events (games) in a time window."""
    url = f"{BASE}/sports/{sport}/events"
    params = {
        "apiKey": api_key,
        "regions": "us",
        "daysFrom": days_from,
        "dateFormat": "iso",  # tidy timestamps
    }
    # The API doesn’t have a direct daysBack param; we just pull forward window.
    # (If you truly need backfill, you can switch to 'historical' endpoints or adjust locally.)
    events, headers = http_get(url, params)
    # Optionally filter out already-complete games using commence_time vs now.
    if days_back > 0:
        # If you want to include past X days, you can skip filtering here.
        pass
    # Print request quota info if present
    rem = headers.get("x-requests-remaining")
    used = headers.get("x-requests-used")
    if rem or used:
        print(f"[Quota] requests used={used} remaining={rem}")
    return events


def fetch_event_markets(api_key: str, sport: str, event_id: str, bookmaker: str, markets: List[str]) -> Dict[str, Any]:
    """Get odds/props for one event, filtered to a bookmaker and markets."""
    url = f"{BASE}/sports/{sport}/events/{event_id}/odds"
    params = {
        "apiKey": api_key,
        "regions": "us",
        "bookmakers": bookmaker,
        "markets": ",".join(markets),
        "oddsFormat": "american",
        "dateFormat": "iso",
    }
    data, headers = http_get(url, params)
    # Some events may return empty if the book hasn't posted props yet
    return {"data": data, "headers": headers}


def flatten_props(event: Dict[str, Any], payload: Dict[str, Any], bookmaker_key: str) -> List[Dict[str, Any]]:
    """Normalize the event + markets JSON into tidy rows."""
    rows: List[Dict[str, Any]] = []

    # The event wrapper returned by /odds has this structure:
    # {
    #   "id": "...",
    #   "sport_key": "americanfootball_nfl",
    #   "commence_time": "...",
    #   "home_team": "...",
    #   "away_team": "...",
    #   "bookmakers": [
    #       {
    #         "key": "fanduel",
    #         "title": "FanDuel",
    #         "last_update": "...",
    #         "markets": [
    #             {"key": "player_rushing_yards", "outcomes": [...]} , ...
    #         ]
    #       }
    #   ]
    # }
    if not payload or not isinstance(payload, list):
        return rows

    for ev in payload:
        eid = ev.get("id")
        if not eid:
            continue
        home = ev.get("home_team", "")
        away = ev.get("away_team", "")
        commence = ev.get("commence_time", "")

        for book in ev.get("bookmakers", []):
            if book.get("key") != bookmaker_key:
                continue
            last_update = book.get("last_update", "")
            for m in book.get("markets", []):
                market_key = m.get("key")
                # Each outcome is typically a player/side with price/point
                for outcome in m.get("outcomes", []):
                    # Many player markets label OVER / UNDER as separate outcomes
                    name = outcome.get("name")            # player or “Over” etc.
                    price = outcome.get("price")          # American odds
                    point = outcome.get("point")          # line (may be None)
                    description = outcome.get("description")  # often holds "Over" / "Under" for some books
                    # Infer side for common player O/U markets
                    side = None
                    if description in ("Over", "Under"):
                        side = description
                    elif name in ("Over", "Under"):
                        side = name
                        name = outcome.get("description") or ""  # if so, move player to 'name'

                    rows.append({
                        "event_id": eid,
                        "commence_time": iso_to_local(commence),
                        "home_team": home,
                        "away_team": away,
                        "book": book.get("title", bookmaker_key),
                        "market": market_key,
                        "player": name,
                        "side": side,
                        "line": point,
                        "american_odds": price,
                        "implied_prob": american_to_prob(price),
                        "last_update": last_update,
                    })
    return rows


def write_csv(path: str, rows: List[Dict[str, Any]]):
    if not rows:
        print("No rows to write.")
        return
    fields = [
        "event_id","commence_time","home_team","away_team",
        "book","market","player","side","line","american_odds","implied_prob","last_update"
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print(f"Wrote {len(rows)} rows → {path}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-key", required=True, help="The Odds API key")
    ap.add_argument("--sport", default="americanfootball_nfl")
    ap.add_argument("--book", default="fanduel")
    ap.add_argument("--days-from", type=int, default=8, help="Lookahead window (days)")
    ap.add_argument("--days-back", type=int, default=0, help="Backfill days (not used by this endpoint)")
    ap.add_argument("--markets", default=",".join(DEFAULT_MARKETS),
                    help="Comma-separated market keys (see DEFAULT_MARKETS)")
    ap.add_argument("--outfile", default=f"nfl_props_{dt.date.today().isoformat()}.csv")
    ap.add_argument("--sleep", type=float, default=0.4, help="Seconds to sleep between event requests")
    args = ap.parse_args()

    markets = [m.strip() for m in args.markets.split(",") if m.strip()]
    print(f"Markets: {markets}")

    # 1) Get games
    events = fetch_events(args.api_key, args.sport, args.days_from, args.days_back)
    if not events:
        print("No events returned.")
        sys.exit(0)

    # 2) For each event, pull FanDuel props
    all_rows: List[Dict[str, Any]] = []
    for ev in events:
        eid = ev.get("id")
        if not eid:
            continue
        matchup = f"{ev.get('away_team','?')} @ {ev.get('home_team','?')}"
        when = ev.get("commence_time","")
        print(f"[{when}] {matchup}  →  {eid}")

        payload = fetch_event_markets(args.api_key, args.sport, eid, args.book, markets)
        data = payload.get("data")
        if not data:
            print("  (no markets yet)")
        else:
            rows = flatten_props(ev, data if isinstance(data, list) else [data], args.book)
            print(f"  +{len(rows)} prop rows")
            all_rows.extend(rows)

        # be gentle with rate limits
        time.sleep(args.sleep)

    # 3) Save CSV
    write_csv(args.outfile, all_rows)

    # 4) (Optional) show quota from last call
    headers = payload.get("headers", {}) if 'payload' in locals() else {}
    rem = headers.get("x-requests-remaining")
    used = headers.get("x-requests-used")
    if rem or used:
        print(f"[Quota] requests used={used} remaining={rem}")

    # 5) (Hook) Here’s where you’d compute EV with your own probability model.
    #    For each row, compare implied_prob vs. your model p_hit to get edge:
    #    edge = p_hit - implied_prob
    #    positive edge => +EV


if __name__ == "__main__":
    main()
