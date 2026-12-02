#!/usr/bin/env python3
"""Builds data/fpl.json for the FPL xPts tab.

For every gameweek so far it fetches the team's picks and each player's match stats
from the FPL API, then works out expected points (xPts) from xG and xA.
Run by .github/workflows/fpl.yml; also works by hand:  python3 scripts/build_fpl.py
"""
import json, math, pathlib, urllib.request
from datetime import datetime, timezone

TEAM_ID = 7357037
API = "https://fantasy.premierleague.com/api"
OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "fpl.json"

# Scoring by position: 1=GK 2=DEF 3=MID 4=FWD  (edit if the rules change)
GOAL = {1: 10, 2: 6, 3: 5, 4: 4}
CLEAN_SHEET = {1: 4, 2: 4, 3: 1, 4: 0}
ASSIST = 3
DEFCON_THRESHOLD = {1: None, 2: 10, 3: 12, 4: 12}  # 2 pts when reached
POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}


def get(path):
    req = urllib.request.Request(f"{API}/{path}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def xpts(s, pos):
    """Expected parts: goals (xG), assists (xA), clean sheet (e^-xGC), goals conceded (xGC).
    Actual parts: minutes, saves, defensive contributions, bonus, cards, pens, own goals."""
    mins = s["minutes"]
    if mins == 0:
        return 0.0
    xg, xa, xgc = (float(s[k]) for k in ("expected_goals", "expected_assists", "expected_goals_conceded"))
    p = 1 + (1 if mins >= 60 else 0)
    p += xg * GOAL[pos] + xa * ASSIST
    if mins >= 60:
        p += math.exp(-xgc) * CLEAN_SHEET[pos]
    if pos in (1, 2):
        p -= 0.5 * xgc
    if pos == 1:
        p += s["saves"] // 3 + 5 * s["penalties_saved"]
    t = DEFCON_THRESHOLD[pos]
    if t and s.get("defensive_contribution", 0) >= t:
        p += 2
    p += s["bonus"] - s["yellow_cards"] - 3 * s["red_cards"] - 2 * s["own_goals"] - 2 * s["penalties_missed"]
    return p


def parts(s, pos):
    """Points from each expected piece: xG x goal pts, xA x assist pts, chance of a clean sheet x CS pts."""
    mins = s["minutes"]
    xg, xa, xgc = (float(s[k]) for k in ("expected_goals", "expected_assists", "expected_goals_conceded"))
    return {
        "xg_pts": round(xg * GOAL[pos], 1) if mins else 0.0,
        "xa_pts": round(xa * ASSIST, 1) if mins else 0.0,
        "xcs_pts": round(math.exp(-xgc) * CLEAN_SHEET[pos], 1) if mins >= 60 else 0.0,
    }


def gameweek(gw, players):
    live = {e["id"]: e["stats"] for e in get(f"event/{gw}/live/")["elements"]}
    picks = get(f"entry/{TEAM_ID}/event/{gw}/picks/")
    mult = {p["element"]: p["multiplier"] for p in picks["picks"]}
    for sub in picks.get("automatic_subs", []):
        mult[sub["element_in"]], mult[sub["element_out"]] = 1, 0
    cap = next(p["element"] for p in picks["picks"] if p["is_captain"])
    vice = next(p["element"] for p in picks["picks"] if p["is_vice_captain"])
    if live[cap]["minutes"] == 0 and live[vice]["minutes"] > 0:
        mult[vice], mult[cap] = mult[cap], 0

    rows, tx, ta = [], 0.0, 0
    for p in picks["picks"]:
        el, m = p["element"], mult[p["element"]]
        pl, s = players[el], live[el]
        x, a = xpts(s, pl["element_type"]), s["total_points"]
        if m:
            tx += x * m
            ta += a * m
        rows.append({
            "name": pl["web_name"], "pos": POS[pl["element_type"]], "mult": m,
            "min": s["minutes"], "xg": round(float(s["expected_goals"]), 2),
            "xa": round(float(s["expected_assists"]), 2),
            "xgc": round(float(s["expected_goals_conceded"]), 2), **parts(s, pl["element_type"]), "xpts": round(x, 1), "pts": a,
        })
    return {"gw": gw, "chip": picks.get("active_chip"), "players": rows,
            "xpts": round(tx, 1), "pts": ta, "hits": picks["entry_history"]["event_transfers_cost"]}


def main():
    boot = get("bootstrap-static/")
    players = {p["id"]: p for p in boot["elements"]}
    started = [e["id"] for e in boot["events"] if e["finished"] or e["is_current"]]
    gws = []
    for gw in started:
        try:
            gws.append(gameweek(gw, players))
        except urllib.error.HTTPError as e:
            if e.code != 404:  # 404 = team didn't exist yet that gameweek
                raise
    OUT.write_text(json.dumps({
        "team_id": TEAM_ID,
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "gameweeks": gws,
    }, indent=1) + "\n")
    print(f"Wrote {len(gws)} gameweeks to {OUT}")


if __name__ == "__main__":
    main()
