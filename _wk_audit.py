import json
from collections import defaultdict
from datetime import datetime

h = json.load(open("prediction_history.json", encoding="utf-8"))

def week_bounds():
    return [
        ("prior 12/01-07", "2026-12-01", "2026-12-07"),
        ("last  12/08-14", "2026-12-08", "2026-12-14"),
        ("this  12/15-19", "2026-12-15", "2026-12-19"),
    ]

def settle_stats(picks):
    w = l = p = pend = 0
    for x in picks:
        r = x.get("result")
        if r == "win": w += 1
        elif r == "loss": l += 1
        elif r == "push": p += 1
        else: pend += 1
    denom = w + l + p
    rate = (w / denom * 100) if denom else 0.0
    return w, l, p, pend, rate

sections = ["oo05", "btts", "home_win", "over_under"]
for sec in sections:
    picks = h.get(sec, [])
    print(f"\n=== {sec} (total {len(picks)}) ===")
    for label, lo, hi in week_bounds():
        sel = [x for x in picks if lo <= str(x.get("date", ""))[:10] <= hi]
        w, l, p, pend, rate = settle_stats(sel)
        print(f"  {label}: n_settled={w+l+p:3d}  W{w} L{l} P{p} pend{pend}  rate={rate:5.1f}%")

# oo05 side breakdown (home_team_goals vs away_team_goals)
print("\n\n######## oo05 by side ########")
for label, lo, hi in week_bounds():
    sel = [x for x in h.get("oo05", []) if lo <= str(x.get("date",""))[:10] <= hi]
    bys = defaultdict(lambda: [0,0,0])
    for x in sel:
        pred = x.get("prediction","?")
        r = x.get("result")
        if r in ("win","loss","push"):
            bys[pred][0 if r=="win" else (1 if r=="loss" else 2)] += 1
    print(f"  {label}:")
    for k,(w,l,p) in sorted(bys.items()):
        d=w+l+p
        print(f"      {k:20s} n={d:3d} W{w} L{l} P{p} rate={(w/d*100 if d else 0):5.1f}%")

# btts yes/no breakdown
print("\n######## btts by side ########")
for label, lo, hi in week_bounds():
    sel = [x for x in h.get("btts", []) if lo <= str(x.get("date",""))[:10] <= hi]
    bys = defaultdict(lambda: [0,0,0])
    for x in sel:
        pred = str(x.get("prediction","?")).lower()
        r = x.get("result")
        if r in ("win","loss","push"):
            bys[pred][0 if r=="win" else (1 if r=="loss" else 2)] += 1
    print(f"  {label}:")
    for k,(w,l,p) in sorted(bys.items()):
        d=w+l+p
        print(f"      {k:20s} n={d:3d} W{w} L{l} P{p} rate={(w/d*100 if d else 0):5.1f}%")

# home_win: split by whether league looks like a cup/european tie
print("\n######## home_win by league keyword ########")
kw = ("cup","copa","coupe","trophy","europa","champions","conference","uefa","libertadores","sudamericana")
for label, lo, hi in week_bounds():
    sel = [x for x in h.get("home_win", []) if lo <= str(x.get("date",""))[:10] <= hi]
    cup = [x for x in sel if any(k in str(x.get("league","")).lower() for k in kw)]
    dom = [x for x in sel if x not in cup]
    cw,cl,cp,_,cr = settle_stats(cup)
    dw,dl,dp,_,dr = settle_stats(dom)
    print(f"  {label}: cup n={cw+cl+cp:2d} rate={cr:5.1f}% | domestic n={dw+dl+dp:2d} rate={dr:5.1f}%")

# top losing leagues this week for each market
print("\n######## this-week losing leagues ########")
for sec in sections:
    sel = [x for x in h.get(sec, []) if "2026-12-15" <= str(x.get("date",""))[:10] <= "2026-12-19"]
    agg = defaultdict(lambda: [0,0])
    for x in sel:
        r = x.get("result")
        if r == "win": agg[x.get("league","?")][0]+=1
        elif r == "loss": agg[x.get("league","?")][1]+=1
    losers = sorted(agg.items(), key=lambda kv: (kv[1][1]-kv[1][0]), reverse=True)[:6]
    print(f"  {sec}: " + "; ".join(f"{k}(W{v[0]}L{v[1]})" for k,v in losers))
