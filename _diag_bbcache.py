import sqlite3, os, time, datetime, json

print("now:", datetime.datetime.now().isoformat())

# 1) results store: rows per date + collected_at spread
conn = sqlite3.connect("basketball_results.db")
for d, c, mn, mx in conn.execute(
        "SELECT date, COUNT(*), MIN(collected_at), MAX(collected_at) "
        "FROM bball_results GROUP BY date ORDER BY date DESC LIMIT 10"):
    print(f"results {d}: n={c:4d} collected_at {mn} .. {mx}")

print("\n-- 12-30 stored games (first 12) --")
for r in conn.execute("SELECT date, league, home_team, away_team, home_score, away_score, collected_at "
                      "FROM bball_results WHERE date='2026-12-30' LIMIT 12"):
    print("  ", r)
print("12-30 total:", conn.execute("SELECT COUNT(*) FROM bball_results WHERE date='2026-12-30'").fetchone()[0])
conn.close()

# 2) cache db: which offset keys exist, when written, and what date they actually hold
print("\n-- basketball_cache.db keys --")
try:
    cc = sqlite3.connect("basketball_cache.db")
    for k, ts in cc.execute("SELECT key, timestamp FROM cache ORDER BY timestamp DESC LIMIT 20"):
        age_h = (time.time() - ts) / 3600.0
        print(f"  {k:18s} age={age_h:6.2f}h  written={datetime.datetime.fromtimestamp(ts).isoformat()}")
    # peek at what dates the -1 key holds
    row = cc.execute("SELECT data, timestamp FROM cache WHERE key='bball_cards_-1'").fetchone()
    if row:
        cards = json.loads(row[0])
        dates = sorted({c.get("date") for c in cards if c.get("date")})
        print(f"  -> bball_cards_-1 holds dates: {dates[:6]} (n={len(cards)})")
    row0 = cc.execute("SELECT data, timestamp FROM cache WHERE key='bball_cards_0'").fetchone()
    if row0:
        cards = json.loads(row0[0])
        dates = sorted({c.get("date") for c in cards if c.get("date")})
        print(f"  -> bball_cards_0  holds dates: {dates[:6]} (n={len(cards)})")
    cc.close()
except Exception as e:
    print("cache err", e)
