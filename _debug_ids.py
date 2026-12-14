import basketball_data as bbdata

cards = bbdata.fetch_day_cards(0)
fixtures = [c for c in bbdata.filter_major_leagues(cards) if c.get("status") != "3"]
conn = bbdata.open_results_db()

# Check if today's team IDs exist in the DB
for c in fixtures[:5]:
    hid = c.get("home_team_id")
    aid = c.get("away_team_id")
    h_count = conn.execute("SELECT COUNT(*) FROM bball_results WHERE home_team_id=? OR away_team_id=?", (hid, hid)).fetchone()[0]
    a_count = conn.execute("SELECT COUNT(*) FROM bball_results WHERE home_team_id=? OR away_team_id=?", (aid, aid)).fetchone()[0]
    print(f"{c['home_team']} (id={hid}) -> {h_count} stored games")
    print(f"{c['away_team']} (id={aid}) -> {a_count} stored games")

# Show some CBA stored games and their team IDs
print("\n--- Sample stored CBA games ---")
rows = conn.execute("SELECT date, home_team, away_team, home_team_id, away_team_id FROM bball_results WHERE league LIKE '%CBA%' LIMIT 5").fetchall()
for r in rows:
    print(r)

conn.close()
