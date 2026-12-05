#!/usr/bin/env python3
"""Builds data/fpl.json for the FPL xPts tab.

For every gameweek so far it fetches the team's picks and each player's match stats
from the FPL API, then works out expected points (xPts) from xG and xA.
Run by .github/workflows/fpl.yml; also works by hand:  python3 scripts/build_fpl.py
"""
import json, math, pathlib, sys, urllib.request
from datetime import datetime, timedelta, timezone

TEAM_ID = 7357037
API = "https://fantasy.premierleague.com/api"
OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "fpl.json"

# Scoring by position: 1=GK 2=DEF 3=MID 4=FWD  (edit if the rules change)
GOAL = {1: 10, 2: 6, 3: 5, 4: 4}
CLEAN_SHEET = {1: 4, 2: 4, 3: 1, 4: 0}
ASSIST = 3
POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}


def get(path):
    req = urllib.request.Request(f"{API}/{path}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


# Scoring categories, in table order. FPL's "explain" identifiers map onto them.
CATS = ["min", "g", "a", "cs", "gc", "sv", "dc", "bon", "yc", "rc", "pen", "og"]
IDENT = {"minutes": "min", "goals_scored": "g", "assists": "a", "clean_sheets": "cs",
         "goals_conceded": "gc", "saves": "sv", "defensive_contribution": "dc", "bonus": "bon",
         "yellow_cards": "yc", "red_cards": "rc", "penalties_saved": "pen",
         "penalties_missed": "pen", "own_goals": "og"}


def actual_points(explain):
    """Actual points by category, straight from FPL's own breakdown (summed over fixtures)."""
    act = dict.fromkeys(CATS, 0)
    for fx in explain:
        for st in fx["stats"]:
            cat = IDENT.get(st["identifier"], "oth")
            act[cat] = act.get(cat, 0) + st["points"]
    return act


def expected_points(s, pos, act):
    """Same categories, with goals, assists, clean sheet and goals conceded swapped for their
    expected versions. Every other category is copied from the actual points."""
    exp = dict(act)
    if s["minutes"] == 0:
        return {k: 0 for k in exp}
    xg, xa, xgc = (float(s[k]) for k in ("expected_goals", "expected_assists", "expected_goals_conceded"))
    exp["g"] = round(xg * GOAL[pos], 2)
    exp["a"] = round(xa * ASSIST, 2)
    exp["cs"] = round(math.exp(-xgc) * CLEAN_SHEET[pos], 2) if s["minutes"] >= 60 else 0
    # -1 per 2 goals conceded, with goals conceded ~ Poisson(xGC) (same model as the clean sheet):
    # E[floor(N/2)] = (xGC - P(N odd)) / 2, and P(N odd) = (1 - e^(-2 xGC)) / 2
    exp["gc"] = round(-(xgc - (1 - math.exp(-2 * xgc)) / 2) / 2, 2) if pos in (1, 2) else 0
    return exp


def gameweek(gw, players, teams, elements):
    live = {e["id"]: e["stats"] for e in elements}
    explain = {e["id"]: e.get("explain", []) for e in elements}
    picks = get(f"entry/{TEAM_ID}/event/{gw}/picks/")
    mult = {p["element"]: p["multiplier"] for p in picks["picks"]}
    for sub in picks.get("automatic_subs", []):
        mult[sub["element_in"]], mult[sub["element_out"]] = 1, 0
    cap = next(p["element"] for p in picks["picks"] if p["is_captain"])
    vice = next(p["element"] for p in picks["picks"] if p["is_vice_captain"])
    # Vice takes the armband only once the captain's matches are all over and he didn't play
    # (before his match he simply has 0 minutes, which isn't the same thing)
    fx = get(f"fixtures/?event={gw}")
    cap_team = players[cap]["team"]
    cap_done = all(f.get("finished") or f.get("finished_provisional") for f in fx if cap_team in (f["team_h"], f["team_a"]))
    if cap_done and live[cap]["minutes"] == 0 and live[vice]["minutes"] > 0:
        mult[vice], mult[cap] = mult[cap], 0

    rows, tx, ta = [], 0.0, 0
    for p in picks["picks"]:
        el, m = p["element"], mult[p["element"]]
        pl, s = players[el], live[el]
        act, a = actual_points(explain[el]), s["total_points"]
        if sum(act.values()) != a:  # FPL added something we don't have a category for
            act["oth"] = act.get("oth", 0) + a - sum(act.values())
            print(f"GW{gw} {pl['web_name']}: points not in explain, shown as Other")
        exp = expected_points(s, pl["element_type"], act)
        x = sum(exp.values())
        if m:
            tx += x * m
            ta += a * m
        rows.append({
            "name": pl["web_name"], "full": f'{pl["first_name"]} {pl["second_name"]}', "id": el, "code": pl["code"], "team": teams.get(pl["team"]), "pos": POS[pl["element_type"]], "mult": m,
            "min": s["minutes"], "xg": round(float(s["expected_goals"]), 2),
            "xa": round(float(s["expected_assists"]), 2),
            "xgc": round(float(s["expected_goals_conceded"]), 2), "gcn": s["goals_conceded"], "csn": s["clean_sheets"],
            "act": act, "exp": exp, "xpts": round(x, 2), "pts": a,
        })
    eh = picks["entry_history"]
    return {"gw": gw, "chip": picks.get("active_chip"), "players": rows,
            "xpts": round(tx, 1), "pts": ta, "hits": eh["event_transfers_cost"],
            "overall_rank": eh.get("overall_rank"), "total": eh.get("total_points")}


def write_shared(boot, players, teams, live):
    """Compact files the page uses to work out any visitor's team in the browser:
    data/fpl-players.json (names, photo codes, clubs, positions) and
    data/fpl-live/<gw>.json (each player's minutes, xG, xA, xGC, and actual and expected
    points by category, for players who played or scored)."""
    (OUT.parent / "fpl-live").mkdir(exist_ok=True)
    (OUT.parent / "fpl-players.json").write_text(json.dumps({
        "gws": sorted(live), "total_players": boot["total_players"],
        "players": {el: [pl["web_name"], pl["code"], teams.get(pl["team"]), POS[pl["element_type"]], f'{pl["first_name"]} {pl["second_name"]}', pl["first_name"], float(pl.get("selected_by_percent") or 0)]
                    for el, pl in players.items()},
    }, separators=(",", ":"), ensure_ascii=False) + "\n")
    for gw, elements in live.items():
        out = {}
        for e in elements:
            el, s = e["id"], e["stats"]
            if el not in players:
                continue
            act = actual_points(e.get("explain", []))
            if s["total_points"] != sum(act.values()):
                act["oth"] = act.get("oth", 0) + s["total_points"] - sum(act.values())
            if not s["minutes"] and not any(act.values()):
                continue
            exp = expected_points(s, players[el]["element_type"], act)
            out[el] = {"min": s["minutes"], "xg": round(float(s["expected_goals"]), 2),
                       "xa": round(float(s["expected_assists"]), 2),
                       "xgc": round(float(s["expected_goals_conceded"]), 2), "pts": s["total_points"],
                       "gcn": s["goals_conceded"], "csn": s["clean_sheets"],
                       "act": {k: v for k, v in act.items() if v}, "exp": {k: v for k, v in exp.items() if v}}
        (OUT.parent / "fpl-live" / f"{gw}.json").write_text(
            json.dumps({"gw": gw, "p": out}, separators=(",", ":")) + "\n")


def write_fixtures(boot, gw):
    """data/fpl-fixtures.json: this gameweek's matches per club, so the page can show
    "yet to play" players with their opponent and kickoff instead of points. Also the next
    gameweek's matches and deadline ("next"), so the page can list it ahead of time."""
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    name = {t["id"]: t["name"] for t in boot["teams"]}

    def clubs_for(event):
        clubs = {}
        for f in get(f"fixtures/?event={event}"):
            for us, them, home in ((f["team_h"], f["team_a"], True), (f["team_a"], f["team_h"], False)):
                clubs.setdefault(name[us], []).append({"opp": short[them], "home": home, "ko": f["kickoff_time"], "started": bool(f["started"]),
                                                 "finished": bool(f.get("finished") or f.get("finished_provisional"))})
        return clubs

    out = {"gw": gw, "clubs": clubs_for(gw)}
    nxt = next((e for e in boot["events"] if e.get("is_next")), None)
    if nxt and nxt["id"] != gw:
        out["next"] = {"gw": nxt["id"], "deadline": nxt["deadline_time"], "clubs": clubs_for(nxt["id"])}
    (OUT.parent / "fpl-fixtures.json").write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False) + "\n")


def match_on_now():
    """True while a Premier League match is on or just finished (kickoff - 10 min to kickoff + 2.5 h).
    The 15-minute schedule uses this so it only does the full update on match days."""
    now = datetime.now(timezone.utc)
    for f in get("fixtures/"):
        if f.get("kickoff_time"):
            ko = datetime.fromisoformat(f["kickoff_time"].replace("Z", "+00:00"))
            if ko - timedelta(minutes=10) <= now <= ko + timedelta(hours=2, minutes=30):
                return True
    return False


def main():
    if "--if-match-on" in sys.argv and not match_on_now():
        print("No match on right now, nothing to update")
        return
    boot = get("bootstrap-static/")
    players = {p["id"]: p for p in boot["elements"]}
    teams = {t["id"]: t["name"] for t in boot["teams"]}
    started = [e["id"] for e in boot["events"] if e["finished"] or e["is_current"]]
    live = {gw: get(f"event/{gw}/live/")["elements"] for gw in started}
    write_shared(boot, players, teams, live)
    if started:
        write_fixtures(boot, max(started))
    gws = []
    for gw in started:
        try:
            gws.append(gameweek(gw, players, teams, live[gw]))
        except urllib.error.HTTPError as e:
            if e.code != 404:  # 404 = team didn't exist yet that gameweek
                raise
    OUT.write_text(json.dumps({
        "team_id": TEAM_ID,
        "team_name": get(f"entry/{TEAM_ID}/").get("name", ""),
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "gameweeks": gws,
    }, indent=1) + "\n")
    print(f"Wrote {len(gws)} gameweeks to {OUT}")


if __name__ == "__main__":
    main()
