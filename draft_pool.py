"""Build draft_pool.csv: every draftable player on a playoff team, with the IDs rosters.csv needs.

    python draft_pool.py                          # playoff teams read from the schedule
    python draft_pool.py --teams BUF KC DET ...   # or name them, before the bracket is posted

Copy the player_id, player_name and nfl_team of each pick into rosters.csv.
"""
import argparse
import json
from pathlib import Path

import pandas as pd

from score import HERE, ROUNDS, load, offense_points


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--season", type=int)
    ap.add_argument("--teams", nargs="*", help="playoff team abbreviations (nflverse style, e.g. LA not LAR)")
    ap.add_argument("--data-dir")
    ap.add_argument("--out", default=str(HERE / "draft_pool.csv"))
    a = ap.parse_args()
    cfg = json.loads((HERE / "config.json").read_text())
    season = a.season or cfg["season"]

    teams = set(a.teams or [])
    if not teams:
        g = load("games", season, a.data_dir)
        g = g[(g.season == season) & g.game_type.isin([c for c, _ in ROUNDS])]
        teams = set(g.home_team) | set(g.away_team)
        print(f"{len(teams)} teams have a playoff game on the schedule so far: {' '.join(sorted(teams))}")
        print("Teams on a bye are missing until the Divisional games post; add them with --teams if needed.")
    if not teams:
        raise SystemExit("No playoff games on the schedule yet. Pass --teams.")

    p = load("player", season, a.data_dir)
    p = p[p.season_type == "REG"].copy()
    p["pts"] = [offense_points(r, cfg["scoring"])[0] for _, r in p.iterrows()]
    last = p.sort_values("week").drop_duplicates("player_id", keep="last").set_index("player_id")
    tot = p.groupby("player_id").agg(games=("week", "nunique"), season_points=("pts", "sum"))
    pool = last[["player_name", "player_display_name", "position", "team"]].join(tot)
    pool = pool[pool.team.isin(teams) & pool.position.isin(["QB", "RB", "FB", "WR", "TE", "K"])].reset_index()
    pool = pool.rename(columns={"team": "nfl_team", "player_display_name": "full_name"})
    pool.loc[pool.position == "K", "season_points"] = float("nan")
    dst = pd.DataFrame({"player_id": [f"DST_{t}" for t in sorted(teams)], "player_name": [f"{t} D/ST" for t in sorted(teams)],
                        "full_name": [f"{t} D/ST" for t in sorted(teams)], "position": "DST", "nfl_team": sorted(teams)})
    out = pd.concat([pool, dst], ignore_index=True)
    out["season_points"] = out.season_points.round(1)
    out = out.sort_values(["position", "season_points"], ascending=[True, False])
    out[["position", "player_name", "full_name", "nfl_team", "player_id", "games", "season_points"]].to_csv(a.out, index=False)
    print(f"Wrote {len(out)} players to {a.out}")


if __name__ == "__main__":
    main()
