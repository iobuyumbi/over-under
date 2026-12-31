import sqlite3, json, collections
import basketball_data as bbdata

conn = bbdata.open_results_db()
print("-- rows per date (top 12) --")
for d, c in conn.execute("SELECT date, COUNT(*) FROM bball_results GROUP BY date ORDER BY date DESC LIMIT 12"):
    print(f"  {d}: {c}")

ph = json.load(open("prediction_history.json", encoding="utf-8"))
picks = [p for p in ph.get("bb_home_win", []) if p.get("date") == "2026-12-30"]
q4 = [p for p in ph.get("bb_q4_under", []) if p.get("date") == "2026-12-30"]
print(f"\n-- 12-30 picks: bb_home_win={len(picks)} bb_q4_under={len(q4)} --")
print("sample HW pick:", json.dumps(picks[0], ensure_ascii=False) if picks else None)

print("\n-- matching attempts --")
for p in picks[:20]:
    ht, at = p["home_team"], p["away_team"]
    n = bbdata._normalize_name(ht)
    hit_name = list(conn.execute(
        "SELECT date, league, home_team, away_team FROM bball_results WHERE home_team LIKE ? OR away_team LIKE ? LIMIT 3",
        (f"%{ht.split()[-1]}%", f"%{ht.split()[-1]}%")))
    found = bbdata.find_result(conn, p["date"], ht, at, window=3)
    print(f"  {ht:32s} vs {at:26s} find_result={'OK' if found else 'MISS'} | namehits={hit_name[:1]}")
conn.close()
