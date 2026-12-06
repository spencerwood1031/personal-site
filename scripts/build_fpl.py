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


# ---- xDEFCON: expected defensive-contribution points ----
# Settings chosen by a backtest (forecast each 2025/26 and 2026/27 game from earlier games only,
# scored with a Brier score; see the "Polish FPL xPTS tab design" thread, Dec 2026).
DC_THRESHOLD = {2: 10, 3: 12, 4: 12}          # actions needed for the 2 points (GK can't earn them)
DC_POS_MEAN = {2: 7.69, 3: 8.58, 4: 4.80}      # average actions per 90 by position (2025/26)
DC_LEVEL_VAR = {2: (3.3, 2.8), 3: (4.65, 3.95), 4: (1.73, 1.47)}  # (floor, extra while data is thin)
DC_PRIOR_GAMES = 2      # the position average counts as this many games of evidence
DC_LAST_WEIGHT = 0.25   # last season's games count a quarter as much as this season's
DC_VAR_SCALE = 0.5      # best-calibrated in the backtest
LAST_SEASON = pathlib.Path(__file__).resolve().parent.parent / "data" / "fpl-dc-last.json"


def dc_prob(k, t, a, b, need):
    """Chance a replay of the match reaches `need` actions, after seeing k actions in t (x 90 min).
    His level per 90 ~ Gamma(a, b) before the match; after it, Gamma(a + k, b + t).
    A replay's count is then negative binomial."""
    A, B = a + k, b + t
    q = B / (B + t)
    below = sum(math.exp(math.lgamma(x + A) - math.lgamma(A) - math.lgamma(x + 1) + A * math.log(q) + x * math.log(1 - q))
                for x in range(need))
    return max(0.0, 1.0 - below)


def xdefcon_table(players, live):
    """{(gw, element): (expected DEFCON points, expected defensive actions)}. Each game is graded against the player's level from
    all his OTHER games this season (plus a quarter-weight of last season), pulled toward his
    position average, so the game being graded never vouches for itself."""
    try:
        last = json.loads(LAST_SEASON.read_text())["p"]
    except (OSError, ValueError, KeyError):
        last = {}
    games = {}
    for gw, elements in live.items():
        for e in elements:
            s, pl = e["stats"], players.get(e["id"])
            if pl and pl["element_type"] in DC_THRESHOLD and s["minutes"] > 0 and "defensive_contribution" in s:
                games.setdefault(e["id"], []).append((gw, s["minutes"], s["defensive_contribution"]))
    out = {}
    for el, gl in games.items():
        pos = players[el]["element_type"]
        tot_k, tot_t = sum(g[2] for g in gl), sum(g[1] for g in gl) / 90
        lk, lm, lpos = last.get(str(players[el]["code"]), [0, 0, None])
        if lpos != POS[pos]:
            lk, lm = 0, 0  # counted differently in another position (CBIT vs CBIRT)
        for gw, mins, k in gl:
            t = mins / 90
            n = (tot_t - t) + DC_LAST_WEIGHT * lm / 90
            mean = ((tot_k - k) + DC_LAST_WEIGHT * lk + DC_PRIOR_GAMES * DC_POS_MEAN[pos]) / (n + DC_PRIOR_GAMES)
            f, g = DC_LEVEL_VAR[pos]
            var = DC_VAR_SCALE * (f + g * DC_PRIOR_GAMES / (n + DC_PRIOR_GAMES))
            mean = max(mean, 0.2)
            a, b = mean * mean / var, mean / var
            # (expected points, expected actions in a replay of this match: his updated level x minutes)
            out[(gw, el)] = (round(2 * dc_prob(k, t, a, b, DC_THRESHOLD[pos]), 2), round((a + k) / (b + t) * t, 1))
    return out


XDC = {}


def actual_points(explain):
    """Actual points by category, straight from FPL's own breakdown (summed over fixtures)."""
    act = dict.fromkeys(CATS, 0)
    for fx in explain:
        for st in fx["stats"]:
            cat = IDENT.get(st["identifier"], "oth")
            act[cat] = act.get(cat, 0) + st["points"]
    return act


def expected_points(s, pos, act, xdc=None):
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
    if xdc is not None:
        exp["dc"] = xdc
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
        exp = expected_points(s, pl["element_type"], act, XDC.get((gw, el), (None,))[0])
        x = sum(exp.values())
        if m:
            tx += x * m
            ta += a * m
        rows.append({
            "name": pl["web_name"], "full": f'{pl["first_name"]} {pl["second_name"]}', "id": el, "code": pl["code"], "team": teams.get(pl["team"]), "pos": POS[pl["element_type"]], "mult": m,
            "min": s["minutes"], "xg": round(float(s["expected_goals"]), 2),
            "xa": round(float(s["expected_assists"]), 2),
            "xgc": round(float(s["expected_goals_conceded"]), 2), "gcn": s["goals_conceded"], "csn": s["clean_sheets"], "dcn": s.get("defensive_contribution", 0), "xdcn": XDC.get((gw, el), (0, 0))[1],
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
            exp = expected_points(s, players[el]["element_type"], act, XDC.get((gw, el), (None,))[0])
            out[el] = {"min": s["minutes"], "xg": round(float(s["expected_goals"]), 2),
                       "xa": round(float(s["expected_assists"]), 2),
                       "xgc": round(float(s["expected_goals_conceded"]), 2), "pts": s["total_points"],
                       "gcn": s["goals_conceded"], "csn": s["clean_sheets"], "dcn": s.get("defensive_contribution", 0), "xdcn": XDC.get((gw, el), (0, 0))[1],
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
    XDC.update(xdefcon_table(players, live))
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
    entry = get(f"entry/{TEAM_ID}/")
    # The gameweek picks data only gets its overall rank when FPL finishes a ranking pass; the team
    # summary (what the FPL app's league list shows) is updated sooner, so use it for the latest gameweek
    if gws and entry.get("summary_overall_rank") and gws[-1]["gw"] == entry.get("current_event"):
        gws[-1]["overall_rank"] = entry["summary_overall_rank"]
        gws[-1]["total"] = entry.get("summary_overall_points", gws[-1].get("total"))
    OUT.write_text(json.dumps({
        "team_id": TEAM_ID,
        "team_name": entry.get("name", ""),
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "gameweeks": gws,
    }, indent=1) + "\n")
    print(f"Wrote {len(gws)} gameweeks to {OUT}")


if __name__ == "__main__":
    main()
