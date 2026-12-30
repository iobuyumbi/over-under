"""Loss-pattern analysis of the REAL settled picks for Over/Under + BTTS."""
import json
from collections import defaultdict

CUP_KEYWORDS = (
    "cup", "copa", "coupe", "trophy", "pokal",
    "europa", "conference league", "champions league",
    "beker", "kupa", "puchar", "taça", "taca",
)


def is_cup(league):
    low = (league or "").lower()
    return any(k in low for k in CUP_KEYWORDS)


def settled(p):
    return str(p.get("result", "")).lower() in ("win", "loss", "push")


def load():
    with open("prediction_history.json", encoding="utf-8") as f:
        return json.load(f)


def bucket(picks):
    """win/loss/push counters."""
    c = {"win": 0, "loss": 0, "push": 0}
    for p in picks:
        r = str(p.get("result", "")).lower()
        if r in c:
            c[r] += 1
    c["n"] = c["win"] + c["loss"]
    c["pct"] = (c["win"] / c["n"] * 100) if c["n"] else 0.0
    return c


def show(label, picks):
    c = bucket(picks)
    if c["n"] < 1:
        return
    print(f"  {label:<34} n={c['n']:>5}  {c['win']}W-{c['loss']}L  {c['pct']:>5.1f}%")


def section(history, key, label):
    picks = [p for p in history.get(key, []) if settled(p) and p.get("published", True)]
    print("\n" + "=" * 78)
    print(f"{label}  settled(published)={len(picks)}")
    print("=" * 78)
    if not picks:
        return

    sides = defaultdict(list)
    for p in picks:
        sides[str(p.get("prediction"))].append(p)
    print("BY SIDE")
    for s, ps in sorted(sides.items(), key=lambda kv: -len(kv[1])):
        show(s, ps)

    for s, ps in sorted(sides.items(), key=lambda kv: -len(kv[1])):
        if len(ps) < 20:
            continue
        print(f"\n--- side '{s}' drill-down (n={len(ps)}) ---")
        tiers = defaultdict(list)
        cups = defaultdict(list)
        leagues = defaultdict(list)
        scores = defaultdict(list)
        for p in ps:
            tiers[str(p.get("confidence"))].append(p)
            cups["cup" if is_cup(p.get("league")) else "league"].append(p)
            leagues[str(p.get("league"))].append(p)
            scores[str(p.get("final_score"))].append(p)
        print("  BY TIER")
        for t, tp in sorted(tiers.items(), key=lambda kv: -len(kv[1])):
            show(t, tp)
        print("  BY CUP/LEAGUE")
        for t, tp in cups.items():
            show(t, tp)
        print("  WORST LEAGUES (>=4 settled)")
        rows = [(l, bucket(lp)) for l, lp in leagues.items() if bucket(lp)["n"] >= 4]
        rows.sort(key=lambda kv: kv[1]["pct"])
        for l, c in rows[:8]:
            show(l, leagues[l])
        if s in ("under", "no"):
            print("  FINAL SCORES on this side (top):")
            for sc, sp in sorted(scores.items(), key=lambda kv: -len(kv[1]))[:8]:
                show(sc, sp)


def main():
    h = load()
    section(h, "over_under", "OVER / UNDER 2.5")
    section(h, "btts", "BTTS")


if __name__ == "__main__":
    main()
