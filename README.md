# NFL Playoff Fantasy

Scores a 5-team NFL playoff fantasy league from nflverse data and publishes a dashboard.
One script, no round or week arguments, no spreadsheet.

## Files

| File | What it is | Who edits it |
|---|---|---|
| `rosters.csv` | The draft: one row per pick | You, once, on draft night |
| `adjustments.csv` | Manual point corrections | You, only when needed |
| `config.json` | Season, team names, slots, scoring rules | You, before the season |
| `score.py` | Scores every played round and builds `site/index.html` | Nobody |
| `draft_pool.py` | Lists draftable players with their IDs | Nobody |
| `template.html` | Dashboard layout | Nobody |
| `examples/rosters_2025.csv` | Last season's rosters, for testing | Nobody |

## Each season

1. Set `"season"` in `config.json` (the year the regular season starts).
2. After Week 18, run `python draft_pool.py` to get `draft_pool.csv`.
   Bye teams are not on the playoff schedule until later, so name the field if any are missing:
   `python draft_pool.py --teams BUF KC ...` (nflverse abbreviations, e.g. `LA` for the Rams).
3. Draft. For each pick, copy `player_id`, `player_name` and `nfl_team` from the pool into `rosters.csv`.
   Slots are QB, RB1, RB2, WR1, WR2, WR3, TE, FLEX1, FLEX2, K, DST1, DST2. Defenses use `DST_CHI` style IDs.
4. Commit. The dashboard rebuilds on every push and every hour during January and February.

`score.py` checks the rosters on every run (12 picks per team, no player drafted twice, IDs exist,
position fits the slot) and shows any problem in a "Check these" box at the top of the dashboard.

## League name, header photo and avatars

All three are set in `config.json`. Put image files in `assets/`:

```
"league_name": "Guerette Stadium",
"header_image": "assets/header.jpg",
"avatars": {"Scott": "assets/scott.jpg", "Gary": "", ...}
```

With no header image the banner is the green end zone. Anyone without an avatar photo gets their initials.

## Manual adjustments

Add a row to `adjustments.csv` and commit:

```
round,player_id,points,note
DIV,DST_SEA,2,Stat correction: blocked punt not in feed
WC,00-0034857,-2,Fumble credited to wrong player
```

`round` is `WC`, `DIV`, `CON` or `SB`. Points are added to that player's score for that round and
listed on the dashboard with the note, so the league can see every change.

## How scoring works

- Offense: nflverse player stats. Fumbles lost are sack + rushing + receiving.
- Kickers: scored from the kicker's team kicking stats, so a mid-playoff kicker change still scores.
  A missed kick is any attempt not made, including blocked kicks.
- Defense: sacks, interceptions, fumble recoveries, safeties and blocked kicks from nflverse team stats.
- Defensive and return touchdowns: counted from play-by-play. The team stats `def_tds` column leaves out
  fumble-return touchdowns, so it is not used.
- Points allowed: `"dst_points_allowed_basis"` in `config.json`.
  `"final_score"` uses the opponent's final score. `"offense_only"` reproduces last season's method,
  which ignores points the opponent scored on defense or special teams.
- A player keeps the points from every round they played. Elimination comes from the schedule results.

## Run it locally

```
pip install -r requirements.txt
python score.py
python score.py --season 2025 --rosters examples/rosters_2025.csv   # replay last season
```

Open `site/index.html`. `site/scores.csv` has every player-round score with its stat line.

## Hosting

**GitHub Pages (set up here).** Create a repository, push these files, then in the repository
settings set Pages > Source to "GitHub Actions". `.github/workflows/update.yml` does the rest.
The repository must be public on a free GitHub account, and the page is public either way.

**Render.** Create a Static Site from the repository with build command
`pip install -r requirements.txt && python score.py` and publish directory `site`.
Render rebuilds on each push but not on a timer, so scheduled refreshes need its deploy hook
called from a scheduler (the GitHub workflow can do that with one `curl` step).

nflverse posts stats after games finish, usually overnight, so this is not live in-game scoring.
