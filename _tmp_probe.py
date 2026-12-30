import sqlite3

c = sqlite3.connect("soccer_results.db")
res_ids = set(r[0] for r in c.execute("select distinct home_team_id from soccer_results"))
form_ids = set(r[0] for r in c.execute("select distinct team_id from soccer_team_form"))
print("results team_ids:", len(res_ids), "form team_ids:", len(form_ids))
print("overlap:", len(res_ids & form_ids))
print("sample res ids:", list(res_ids)[:8])
print("sample form ids:", list(form_ids)[:8])

# how many fixtures have both ids present in form at all
fx = c.execute("select date,home_team_id,away_team_id from soccer_results").fetchall()
present = sum(1 for d, h, a in fx if h in form_ids and a in form_ids)
print("fixtures with both ids present in form table:", present, "of", len(fx))

# For those, count prior rows
form = {}
for tid, d, is_home, gf, ga in c.execute("select team_id,date,is_home,gf,ga from soccer_team_form"):
    form.setdefault(tid, []).append((d, is_home, gf, ga))
ok = 0
for d, h, a in fx:
    nh = sum(1 for (fd, _i, _g, _a) in form.get(h, []) if fd < d)
    na = sum(1 for (fd, _i, _g, _a) in form.get(a, []) if fd < d)
    if min(nh, na) >= 6:
        ok += 1
print("fixtures with both >=6 prior:", ok)
