import basketball_data as bbdata
from basketball_home_win import _team_strength, _home_win_prob, BB_HW_MIN_DATA_GAMES, BB_HW_HOME_WIN_PCT_MIN, BB_HW_AWAY_WIN_PCT_MAX, BB_HW_MIN_MODEL_PROB
from config import BB_HW_MIN_STRENGTH_GAP

cards = bbdata.fetch_day_cards(0)
fixtures = bbdata.filter_major_leagues(cards)
fixtures = [c for c in fixtures if c.get("status") != "3"]
print(f"Today's major-league upcoming fixtures: {len(fixtures)}")

conn = bbdata.open_results_db()
for c in fixtures[:15]:
    home = c["home_team"]
    away = c["away_team"]
    league = c.get("league", "")
    hs, hf = _team_strength(conn, c.get("home_team_id"), league, 10)
    as_, af = _team_strength(conn, c.get("away_team_id"), league, 10)
    h_n = hf["n"]
    a_n = af["n"]
    h_wp = hf["win_pct"]
    a_wp = af["win_pct"]
    prob = _home_win_prob(hs, as_) if hs is not None and as_ is not None else None
    gap = (hs - as_) if (hs is not None and as_ is not None) else None
    thin = h_n < BB_HW_MIN_DATA_GAMES or a_n < BB_HW_MIN_DATA_GAMES
    form_gate = (h_wp or 0) >= BB_HW_HOME_WIN_PCT_MIN and (a_wp or 0) <= BB_HW_AWAY_WIN_PCT_MAX
    str_gate = gap is not None and gap >= BB_HW_MIN_STRENGTH_GAP
    prob_gate = prob is not None and prob >= BB_HW_MIN_MODEL_PROB
    status = "PASS" if (not thin and form_gate and str_gate and prob_gate) else "FAIL"
    print(f"\n{home} vs {away} ({league})")
    print(f"  home: n={h_n} wp={h_wp} str={hs}  |  away: n={a_n} wp={a_wp} str={as_}")
    print(f"  gap={gap} prob={prob}  thin={thin} form_gate={form_gate} str_gate={str_gate} prob_gate={prob_gate} -> {status}")
conn.close()
