import basketball_data as bd

# Test major league filtering on today's card
cards = bd.fetch_day_cards(0)
major = bd.filter_major_leagues(cards)
print(f"Today's card: {len(cards)} total, {len(major)} major leagues")
leagues = sorted(set(c.get("league", "") for c in major))
print("Major leagues today:")
for l in leagues:
    print(f"  {l}")

# Test team form
conn = bd.open_results_db()
import sqlite3
# Get a team from an NBA game
nba = [c for c in cards if "NBA" in (c.get("league") or "").upper()]
if nba:
    c = nba[0]
    print(f"\nSample NBA game: {c['home_team']} vs {c['away_team']}")
    for label, tid in [(c["home_team"], c["home_team_id"]), (c["away_team"], c["away_team_id"])]:
        form = bd.team_form(conn, tid, games=10)
        print(f"\n{label} (id={tid}):")
        print(f"  n={form['n']} W={form['wins']} L={form['losses']} win%={form['win_pct']}")
        print(f"  avg_pts_for={form['avg_pts_for']} avg_pts_against={form['avg_pts_against']}")
        print(f"  avg_point_diff={form['avg_point_diff']}")
        print(f"  avg_q4_for={form['avg_q4_for']} avg_q4_against={form['avg_q4_against']} avg_q4_total={form['avg_q4_total']}")
    lform = bd.league_ave(conn, c["league"])
    print(f"\nLeague ({c['league']}) avg: total={lform['avg_total']} q4={lform['avg_q4_total']} (n={lform['n']})")
conn.close()
