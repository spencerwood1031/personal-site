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


def gameweek(gw, players, teams):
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
            "name": pl["web_name"], "id": el, "code": pl["code"], "team": teams.get(pl["team"]), "pos": POS[pl["element_type"]], "mult": m,
            "min": s["minutes"], "xg": round(float(s["expected_goals"]), 2),
            "xa": round(float(s["expected_assists"]), 2),
            "xgc": round(float(s["expected_goals_conceded"]), 2), **parts(s, pl["element_type"]), "xpts": round(x, 1), "pts": a,
        })
    eh = picks["entry_history"]
    return {"gw": gw, "chip": picks.get("active_chip"), "players": rows,
            "xpts": round(tx, 1), "pts": ta, "hits": eh["event_transfers_cost"],
            "overall_rank": eh.get("overall_rank"), "total": eh.get("total_points")}


def rank_for_total(target, total_players):
    """Estimated overall rank for a season total: where that many real points sits in the
    Overall league (314) standings right now. Binary search over its 50-per-page standings."""
    cache = {}

    def page(n):
        if n not in cache:
            cache[n] = get(f"leagues-classic/314/standings/?page_standings={n}")["standings"]["results"]
        return cache[n]

    lo, hi = 1, max(1, math.ceil(total_players / 50))
    while lo < hi:  # first page whose last entry is at or below the target
        mid = (lo + hi) // 2
        res = page(mid)
        if res and res[-1]["total"] > target:
            lo = mid + 1
        else:
            hi = mid
    for e in page(lo):
        if e["total"] <= target:
            return e["rank"]
    return total_players


def add_usa_rank(gws):
    """USA (country league) rank at the time of each gameweek. The API only gives the current
    and previous gameweek's rank, so older values are carried over from the last fpl.json."""
    try:
        prev = {g["gw"]: g.get("usa_rank") for g in json.loads(OUT.read_text())["gameweeks"]}
    except Exception:
        prev = {}
    for g in gws:
        g["usa_rank"] = prev.get(g["gw"])
    try:
        entry = get(f"entry/{TEAM_ID}/")
        names = {entry.get("player_region_name"), "USA"}
        lg = next((l for l in entry["leagues"]["classic"] if l["name"] in names), None)
    except Exception as e:
        print("USA rank skipped:", e)
        return
    if not lg or not gws:
        return
    if lg.get("entry_rank"):
        gws[-1]["usa_rank"] = lg["entry_rank"]
    if len(gws) > 1 and lg.get("entry_last_rank"):
        gws[-2]["usa_rank"] = lg["entry_last_rank"]


def main():
    boot = get("bootstrap-static/")
    players = {p["id"]: p for p in boot["elements"]}
    teams = {t["id"]: t["name"] for t in boot["teams"]}
    started = [e["id"] for e in boot["events"] if e["finished"] or e["is_current"]]
    gws = []
    for gw in started:
        try:
            gws.append(gameweek(gw, players, teams))
        except urllib.error.HTTPError as e:
            if e.code != 404:  # 404 = team didn't exist yet that gameweek
                raise
    add_usa_rank(gws)
    expected = None
    if gws:
        xtotal = sum(g["xpts"] - g["hits"] for g in gws)
        try:
            expected = {"gw": gws[-1]["gw"], "xtotal": round(xtotal, 1),
                        "rank": rank_for_total(xtotal, boot["total_players"])}
        except Exception as e:  # never let the estimate break the page data
            print("Expected rank skipped:", e)
    OUT.write_text(json.dumps({
        "team_id": TEAM_ID,
        "expected_rank": expected,
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "gameweeks": gws,
    }, indent=1) + "\n")
    print(f"Wrote {len(gws)} gameweeks to {OUT}")


if __name__ == "__main__":
    main()
