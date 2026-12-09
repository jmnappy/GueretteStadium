"""NFL playoff fantasy scoring.

Reads rosters.csv, adjustments.csv and config.json, pulls nflverse data, scores
every playoff round that has been played, and writes a static dashboard to
site/index.html (plus site/data.json and site/scores.csv).

    python score.py                      # season from config.json, live nflverse data
    python score.py --season 2025 --rosters examples/rosters_2025.csv
    python score.py --data-dir ./cache   # use local copies of the nflverse files
"""
import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
BASE = "https://github.com/nflverse/nflverse-data/releases/download"
SOURCES = {
    "player": ("stats_player/stats_player_week_{s}.csv", None),
    "team": ("stats_team/stats_team_week_{s}.csv", None),
    "games": ("schedules/games.csv", None),
    "pbp": ("pbp/play_by_play_{s}.csv.gz",
            ["game_id", "season_type", "week", "posteam", "defteam", "desc",
             "play_type", "td_team", "touchdown"]),
}
ROUNDS = [("WC", "Wild Card"), ("DIV", "Divisional"), ("CON", "Conference"), ("SB", "Super Bowl")]
SLOT_POSITIONS = {"QB": {"QB"}, "RB": {"RB", "FB"}, "WR": {"WR"}, "TE": {"TE"},
                  "FLEX": {"RB", "FB", "WR", "TE"}, "K": {"K"}}
ST_PLAYS = {"kickoff", "punt", "field_goal", "extra_point"}


def load(name, season, data_dir):
    path, cols = SOURCES[name]
    path = path.format(s=season)
    src = str(Path(data_dir) / Path(path).name) if data_dir else f"{BASE}/{path}"
    return pd.read_csv(src, usecols=cols, low_memory=False)


def n(row, col):
    """Numeric value from a stats row, treating missing as 0."""
    v = row.get(col, 0)
    return 0.0 if pd.isna(v) else float(v)


def slot_kind(slot):
    return slot.rstrip("0123456789")


def offense_points(r, s):
    fum = n(r, "sack_fumbles_lost") + n(r, "rushing_fumbles_lost") + n(r, "receiving_fumbles_lost")
    two = n(r, "passing_2pt_conversions") + n(r, "rushing_2pt_conversions") + n(r, "receiving_2pt_conversions")
    pts = (n(r, "passing_yards") * s["pass_yard"] + n(r, "passing_tds") * s["pass_td"]
           + n(r, "passing_interceptions") * s["interception"]
           + n(r, "rushing_yards") * s["rush_yard"] + n(r, "rushing_tds") * s["rush_td"]
           + n(r, "receptions") * s["reception"] + n(r, "receiving_yards") * s["rec_yard"]
           + n(r, "receiving_tds") * s["rec_td"] + fum * s["fumble_lost"]
           + two * s["two_point_conversion"] + n(r, "special_teams_tds") * s["player_return_td"])
    parts = []
    if n(r, "attempts"):
        parts.append(f"{n(r,'passing_yards'):.0f} pass yd, {n(r,'passing_tds'):.0f} TD, {n(r,'passing_interceptions'):.0f} INT")
    if n(r, "carries"):
        parts.append(f"{n(r,'rushing_yards'):.0f} rush yd, {n(r,'rushing_tds'):.0f} TD")
    if n(r, "targets") or n(r, "receptions"):
        parts.append(f"{n(r,'receptions'):.0f} rec, {n(r,'receiving_yards'):.0f} yd, {n(r,'receiving_tds'):.0f} TD")
    if fum:
        parts.append(f"{fum:.0f} fumble lost")
    return pts, "; ".join(parts) or "no stats"


def kicker_points(r, s):
    fg, fga, xp, xpa = n(r, "fg_made"), n(r, "fg_att"), n(r, "pat_made"), n(r, "pat_att")
    pts = fg * s["fg_made"] + (fga - fg) * s["fg_missed"] + xp * s["xp_made"] + (xpa - xp) * s["xp_missed"]
    return pts, f"FG {fg:.0f}/{fga:.0f}, XP {xp:.0f}/{xpa:.0f}"


def allowed_bonus(pa, tiers):
    for ceiling, pts in tiers:
        if pa <= ceiling:
            return pts
    return tiers[-1][1]


def dst_points(r, s, pa, def_tds, ret_tds):
    blocks = n(r, "def_punt_blocks") + n(r, "def_fg_blocks") + n(r, "def_pat_blocks")
    bonus = allowed_bonus(pa, s["dst_points_allowed"])
    pts = (n(r, "def_sacks") * s["dst_sack"] + n(r, "def_interceptions") * s["dst_int"]
           + n(r, "fumble_recovery_opp") * s["dst_fumble_rec"] + n(r, "def_safeties") * s["dst_safety"]
           + def_tds * s["dst_td"] + ret_tds * s["dst_return_td"]
           + blocks * s["dst_blocked_kick"] + bonus)
    parts = [f"{pa:.0f} pts allowed ({bonus:+d})", f"{n(r,'def_sacks'):g} sacks",
             f"{n(r,'def_interceptions'):.0f} INT", f"{n(r,'fumble_recovery_opp'):.0f} FR"]
    if def_tds:
        parts.append(f"{def_tds} def TD")
    if ret_tds:
        parts.append(f"{ret_tds} return TD")
    if blocks:
        parts.append(f"{blocks:.0f} blocked kick")
    if n(r, "def_safeties"):
        parts.append(f"{n(r,'def_safeties'):.0f} safety")
    return pts, "; ".join(parts)


def touchdown_events(pbp, tstats):
    """Defensive and special teams TDs per (week, team), from play-by-play.

    The team stats file's def_tds column leaves out fumble-return TDs, so
    play-by-play is the source of truth. Falls back to the stats file if
    play-by-play is unavailable.
    """
    counts, events = {}, []
    if pbp is None:
        for _, r in tstats.iterrows():
            counts[(int(r.week), r.team)] = (int(n(r, "def_tds")), int(n(r, "special_teams_tds")))
        return counts, events
    td = pbp[(pbp.season_type == "POST") & (pbp.touchdown == 1) & pbp.td_team.notna()]
    for _, p in td.iterrows():
        special = p.play_type in ST_PLAYS
        if not special and p.td_team == p.posteam:
            continue  # ordinary offensive TD
        key = (int(p.week), p.td_team)
        d, r = counts.get(key, (0, 0))
        counts[key] = (d, r + 1) if special else (d + 1, r)
        events.append({"week": int(p.week), "team": p.td_team,
                       "type": "Return TD" if special else "Defensive TD",
                       "desc": str(p.desc)[:220]})
    return counts, events


def validate_rosters(ros, cfg, players, playoff_teams):
    warn = []
    teams, slots = cfg["fantasy_teams"], cfg["slots"]
    if ros.empty:
        return ["rosters.csv has no picks yet"]
    for t in sorted(set(ros.fantasy_team) - set(teams)):
        warn.append(f"rosters.csv: fantasy team '{t}' is not in config.json")
    for t in teams:
        got = list(ros[ros.fantasy_team == t].slot)
        if sorted(got) != sorted(slots):
            missing = sorted(set(slots) - set(got))
            extra = sorted(set(got) - set(slots))
            dupes = sorted({x for x in got if got.count(x) > 1})
            warn.append(f"rosters.csv: {t} has {len(got)} picks, expected {len(slots)}"
                        + (f"; missing {missing}" if missing else "")
                        + (f"; unknown {extra}" if extra else "")
                        + (f"; repeated {dupes}" if dupes else ""))
    for pid, grp in ros.groupby("player_id"):
        if len(grp) > 1:
            warn.append(f"rosters.csv: {grp.player_name.iloc[0]} ({pid}) drafted by "
                        + " and ".join(grp.fantasy_team))
    known = players.drop_duplicates("player_id", keep="last").set_index("player_id")
    for _, r in ros.iterrows():
        kind = slot_kind(r.slot)
        if kind == "DST":
            if r.player_id != f"DST_{r.nfl_team}":
                warn.append(f"rosters.csv: {r.fantasy_team} {r.slot} should be DST_{r.nfl_team}, found {r.player_id}")
        elif r.player_id not in known.index:
            warn.append(f"rosters.csv: {r.player_name} ({r.player_id}) not found in {cfg['season']} nflverse stats")
        else:
            k = known.loc[r.player_id]
            if k.position not in SLOT_POSITIONS.get(kind, set()):
                warn.append(f"rosters.csv: {r.player_name} is a {k.position} in the {r.slot} slot")
            if k.team != r.nfl_team:
                warn.append(f"rosters.csv: {r.player_name} listed with {r.nfl_team}, nflverse has {k.team}")
        if playoff_teams and r.nfl_team not in playoff_teams:
            warn.append(f"rosters.csv: {r.player_name} ({r.nfl_team}) is not on a team with a playoff game scheduled yet")
    return warn


def build(cfg, ros, adj, data_dir, use_pbp=True):
    season, s = cfg["season"], cfg["scoring"]
    warnings = []
    players = load("player", season, data_dir)
    tstats = load("team", season, data_dir)
    games = load("games", season, data_dir)
    try:
        pbp = load("pbp", season, data_dir) if use_pbp else None
    except Exception as e:  # play-by-play is posted separately and can lag
        pbp = None
        warnings.append(f"Play-by-play unavailable ({type(e).__name__}); defensive fumble-return TDs may be missing until it posts")

    games = games[(games.season == season) & games.game_type.isin([c for c, _ in ROUNDS])]
    post_p = players[players.season_type == "POST"]
    post_t = tstats[tstats.season_type == "POST"]
    td_counts, td_events = touchdown_events(pbp, post_t)
    playoff_teams = set(games.home_team) | set(games.away_team)
    warnings += validate_rosters(ros, cfg, players, playoff_teams)

    rounds, week_round, eliminated, allowed, played = [], {}, {}, {}, set()
    for code, label in ROUNDS:
        g = games[games.game_type == code]
        done = g[g.home_score.notna() & g.away_score.notna()]
        status = "upcoming" if done.empty else ("final" if len(done) == len(g) else "in progress")
        week = int(g.week.iloc[0]) if len(g) else None
        if week:
            week_round[week] = code
        glist = []
        for _, x in g.iterrows():
            fin = pd.notna(x.home_score) and pd.notna(x.away_score)
            glist.append({"away": x.away_team, "home": x.home_team, "date": x.gameday,
                          "away_score": int(x.away_score) if fin else None,
                          "home_score": int(x.home_score) if fin else None})
            if fin:
                allowed[(code, x.home_team)] = int(x.away_score)
                allowed[(code, x.away_team)] = int(x.home_score)
                played |= {(code, x.home_team), (code, x.away_team)}
                eliminated[x.home_team if x.home_score < x.away_score else x.away_team] = code
        rounds.append({"code": code, "label": label, "week": week, "status": status, "games": glist})

    p_idx = {(week_round.get(int(r.week)), r.player_id): r for _, r in post_p.iterrows()}
    t_idx = {(week_round.get(int(r.week)), r.team): r for _, r in post_t.iterrows()}
    wk_of = {c: w for w, c in week_round.items()}

    rows, pending = [], set()
    for _, r in ros.iterrows():
        kind = slot_kind(r.slot)
        for code, _ in ROUNDS:
            if (code, r.nfl_team) not in played:
                continue
            trow = t_idx.get((code, r.nfl_team))
            if trow is None:
                pending.add(code)
                continue
            if kind == "DST":
                d, rt = td_counts.get((wk_of[code], r.nfl_team), (0, 0))
                pa = allowed[(code, r.nfl_team)]
                opp = t_idx.get((code, trow.opponent_team))
                if cfg.get("dst_points_allowed_basis") == "offense_only" and opp is not None:
                    # Last season's method: only points the opposing offense and kicker scored.
                    pa = ((n(opp, "passing_tds") + n(opp, "rushing_tds")) * 6 + n(opp, "fg_made") * 3 + n(opp, "pat_made")
                          + (n(opp, "passing_2pt_conversions") + n(opp, "rushing_2pt_conversions")) * 2)
                pts, line = dst_points(trow, s, pa, d, rt)
            elif kind == "K":
                pts, line = kicker_points(trow, s)
            else:
                prow = p_idx.get((code, r.player_id))
                pts, line = offense_points(prow, s) if prow is not None else (0.0, "did not play")
            rows.append({"fantasy_team": r.fantasy_team, "slot": r.slot, "player_id": r.player_id,
                         "player_name": r.player_name, "nfl_team": r.nfl_team, "round": code,
                         "points": round(pts, 2), "adjustment": 0.0, "detail": line})
    for code in sorted(pending):
        warnings.append(f"{code}: final scores are in but nflverse stats have not posted yet")

    adj_log = []
    for _, a in adj.iterrows():
        hit = [x for x in rows if x["player_id"] == a.player_id and x["round"] == a["round"]]
        if not hit:
            warnings.append(f"adjustments.csv: no scored row for {a.player_id} in {a['round']}; adjustment not applied")
            continue
        for x in hit:
            x["adjustment"] = round(x["adjustment"] + float(a.points), 2)
            adj_log.append({"round": a["round"], "fantasy_team": x["fantasy_team"],
                            "player_name": x["player_name"], "points": float(a.points), "note": str(a.note)})

    events = []
    rostered_dst = {r.nfl_team: r.fantasy_team for _, r in ros.iterrows() if slot_kind(r.slot) == "DST"}
    for e in td_events:
        events.append({"round": week_round.get(e["week"]), "team": e["team"], "type": e["type"],
                       "points": s["dst_return_td"] if e["type"] == "Return TD" else s["dst_td"],
                       "owner": rostered_dst.get(e["team"]), "desc": e["desc"]})
    for (code, team), r in t_idx.items():
        for col, what in (("def_punt_blocks", "Blocked punt"), ("def_fg_blocks", "Blocked field goal"),
                          ("def_pat_blocks", "Blocked extra point")):
            for _ in range(int(n(r, col))):
                events.append({"round": code, "team": team, "type": what, "points": s["dst_blocked_kick"],
                               "owner": rostered_dst.get(team), "desc": f"{team} vs {r.opponent_team}"})
    order = [c for c, _ in ROUNDS]
    events.sort(key=lambda e: (order.index(e["round"]), e["team"]))

    teams = []
    for t in cfg["fantasy_teams"]:
        plist = []
        for _, r in ros[ros.fantasy_team == t].iterrows():
            mine = {x["round"]: x for x in rows if x["fantasy_team"] == t and x["slot"] == r.slot}
            pts = {c: round(x["points"] + x["adjustment"], 2) for c, x in mine.items()}
            plist.append({"slot": r.slot, "name": r.player_name, "nfl_team": r.nfl_team,
                          "eliminated": eliminated.get(r.nfl_team), "points": pts,
                          "detail": {c: x["detail"] + (f"; manual {x['adjustment']:+g}" if x["adjustment"] else "")
                                     for c, x in mine.items()},
                          "total": round(sum(pts.values()), 2)})
        plist.sort(key=lambda p: cfg["slots"].index(p["slot"]) if p["slot"] in cfg["slots"] else 99)
        by_round = {c: round(sum(p["points"].get(c, 0) for p in plist), 2) for c in order}
        teams.append({"name": t, "by_round": by_round, "total": round(sum(by_round.values()), 2),
                      "alive": sum(1 for p in plist if not p["eliminated"]), "players": plist})
    teams.sort(key=lambda t: -t["total"])

    data = {"league": cfg["league_name"], "season": season,
            "header_image": cfg.get("header_image") or None, "avatars": cfg.get("avatars") or {},
            "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rounds": rounds, "teams": teams, "events": events, "adjustments": adj_log,
            "warnings": warnings, "scoring": s}
    return data, pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--season", type=int)
    ap.add_argument("--rosters", default=str(HERE / "rosters.csv"))
    ap.add_argument("--adjustments", default=str(HERE / "adjustments.csv"))
    ap.add_argument("--data-dir", help="folder holding local copies of the nflverse files")
    ap.add_argument("--out", default=str(HERE / "site"))
    ap.add_argument("--no-pbp", action="store_true", help="skip the play-by-play download")
    a = ap.parse_args()

    cfg = json.loads((HERE / "config.json").read_text())
    if a.season:
        cfg["season"] = a.season
    ros = pd.read_csv(a.rosters, dtype=str).fillna("")
    for c in ros.columns:
        ros[c] = ros[c].str.strip()
    adj = pd.read_csv(a.adjustments, dtype={"round": str, "player_id": str, "note": str}).fillna("")

    data, scores = build(cfg, ros, adj, a.data_dir, use_pbp=not a.no_pbp)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.json").write_text(json.dumps(data, indent=1))
    scores.to_csv(out / "scores.csv", index=False)
    if (HERE / "assets").is_dir():  # header image and avatar photos
        shutil.copytree(HERE / "assets", out / "assets", dirs_exist_ok=True)
    html = (HERE / "template.html").read_text().replace("/*__DATA__*/null", json.dumps(data).replace("</", "<\\/"))
    (out / "index.html").write_text(html)

    print(f"{data['league']} {data['season']}")
    for r in data["rounds"]:
        print(f"  {r['label']:<12} {r['status']}")
    for i, t in enumerate(data["teams"], 1):
        print(f"  {i}. {t['name']:<8} {t['total']:>7.2f}   " + "  ".join(f"{c} {v:.2f}" for c, v in t["by_round"].items()))
    for w in data["warnings"]:
        print("  WARNING:", w)
    print(f"Wrote {out / 'index.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
