"""Deeper loss-pattern drill: source split, prob sweep (BTTS), month drift."""
import json
import math
from collections import defaultdict

CUP_KEYWORDS = ("cup", "copa", "coupe", "trophy", "pokal", "europa",
                "conference league", "champions league", "beker", "kupa",
                "puchar", "taça", "taca")


def is_cup(l):
    low = (l or "").lower()
    return any(k in low for k in CUP_KEYWORDS)


def cp_low(w, n, z=1.96):
    if n == 0:
        return 0.0
    p = w / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h) * 100


def stats(picks):
    w = sum(1 for p in picks if p.get("result") == "win")
    l = sum(1 for p in picks if p.get("result") == "loss")
    n = w + l
    return w, l, n, (w / n * 100 if n else 0), cp_low(w, n)


def line(label, picks, minn=1):
    w, l, n, pct, low = stats(picks)
    if n < minn:
        return
    print(f"  {label:<40} n={n:>4}  {w:>3}W-{l:>3}L  {pct:>5.1f}%  (CP-low {low:4.1f}%)")


with open("prediction_history.json", encoding="utf-8") as f:
    h = json.load(f)


def sel(key, pred=None):
    out = []
    for p in h.get(key, []):
        if p.get("result") not in ("win", "loss"):
            continue
        if pred and p.get("prediction") != pred:
            continue
        out.append(p)
    return out


print("=" * 78)
print("OVER 2.5  (over side) — segmentation")
print("=" * 78)
ov = sel("over_under", "over")
line("ALL", ov)
line("league (soccerbase-style names)", [p for p in ov if ":" not in p.get("league", "")])
line("world (flashscore 'X: Y' names)", [p for p in ov if ":" in p.get("league", "")])
line("cup", [p for p in ov if is_cup(p["league"])])
line("non-cup", [p for p in ov if not is_cup(p["league"])])
print("  by month")
m = defaultdict(list)
for p in ov:
    m[str(p["date"])[:7]].append(p)
for k in sorted(m):
    line(f"    {k}", m[k])
print("  tier=perfect only")
line("    perfect", [p for p in ov if p["confidence"] == "perfect"])

print("\n" + "=" * 78)
print("BTTS — prob sweep + cup split")
print("=" * 78)
for pred in ("yes", "no"):
    ps = sel("btts", pred)
    print(f"\n--- BTTS {pred.upper()}  (n={len(ps)}) ---")
    line("ALL", ps)
    line("cup", [p for p in ps if is_cup(p["league"])])
    line("non-cup", [p for p in ps if not is_cup(p["league"])])
    numeric = [p for p in ps if isinstance(p.get("prob"), (int, float))]
    print("  prob sweep")
    for cut in (60, 65, 70, 72, 75, 78, 80, 82):
        line(f"    prob >= {cut}", [p for p in numeric if p["prob"] >= cut])
    print("  by tier")
    t = defaultdict(list)
    for p in ps:
        t[p["confidence"]].append(p)
    for k, v in sorted(t.items(), key=lambda kv: -len(kv[1])):
        line(f"    {k}", v)
    print("  non-cup + prob>=72")
    line("    non-cup & prob>=72",
         [p for p in numeric if not is_cup(p["league"]) and p["prob"] >= 72])
