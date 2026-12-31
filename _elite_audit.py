#!/usr/bin/env python3
"""Elite-lane floor audit.

Answers "do the Elite lanes really hold 90%+ once the ELITE_MIN_PROB floor is
switched on?" by replaying the RECORDED Elite cohort in caution_history.json.

Scope / honesty note
--------------------
This is a measurement of the lanes on the picks they actually published, not a
lookahead-free fixture replay.  The football engines scrape live form, so there
is no offline fixture store to replay from; the recorded cohort is the only
real-world sample available.  ``prob`` is the model probability the engine wrote
at publish time, so the floor can be applied to it exactly as the live gate
does.  Lanes that only started recording ``prob`` on 2026-12-31 (under_elite /
over_elite) report "prob not recorded" for their older rows.

Usage:  python _elite_audit.py
"""

import json

from config import ELITE_MIN_PROB

# kind -> human label, in the order they are printed.
LANES = [
    ("elite", "Home Win Elite"),
    ("oo05_elite", "Team Score Elite"),
    ("under_elite", "Under 2.5 Elite"),
    ("over_elite", "Over 2.5 Elite"),
    ("btts_yes_elite", "BTTS Yes Elite"),
    ("btts_no_elite", "BTTS No Elite"),
]

FLOOR_PCT = ELITE_MIN_PROB * 100


def load_history(path="caution_history.json"):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _tally(rows):
    win = sum(1 for r in rows if r.get("result") == "win")
    loss = sum(1 for r in rows if r.get("result") == "loss")
    push = sum(1 for r in rows if r.get("result") == "push")
    pend = sum(1 for r in rows if r.get("result") == "pending")
    decided = win + loss + push
    rate = (win / decided * 100) if decided else 0.0
    return win, loss, push, pend, rate


def _line(label, rows):
    win, loss, push, pend, rate = _tally(rows)
    decided = win + loss + push
    return (f"  {label:<22} n={len(rows):<4} decided={decided:<4} "
            f"W{win:<3} L{loss:<3} P{push:<3} pend{pend:<4} win {rate:5.1f}%")


def main():
    history = load_history()
    print("=" * 78)
    print("ELITE-LANE FLOOR AUDIT (recorded cohort)")
    print(f"ELITE_MIN_PROB = {ELITE_MIN_PROB}  (floor {FLOOR_PCT:.0f}%)")
    print("=" * 78)

    summary = []
    for kind, label in LANES:
        rows = history.get(kind, [])
        if not rows:
            print(f"\n{label} ({kind}): no recorded picks")
            continue

        have_prob = [r for r in rows if isinstance(r.get("prob"), (int, float))]
        missing = len(rows) - len(have_prob)
        kept = [r for r in have_prob if r["prob"] >= FLOOR_PCT]
        cut = [r for r in have_prob if r["prob"] < FLOOR_PCT]

        print(f"\n{label} ({kind})")
        print(_line("ALL recorded (floor OFF)", rows))
        if have_prob:
            probs = [r["prob"] for r in have_prob]
            print(f"  prob range: {min(probs):.1f}% .. {max(probs):.1f}%")
            print(_line(f"prob >= {FLOOR_PCT:.0f}% (floor ON)", kept))
            print(_line(f"prob <  {FLOOR_PCT:.0f}% (floor drops)", cut))
        if missing:
            print(f"  {'prob not recorded':<22} n={missing}  "
                  "(lane did not record prob before 2026-12-31)")

        # Rank the decided losses by prob so a sub-floor leak is obvious.
        decided_cut = [r for r in cut if r.get("result") in ("win", "loss", "push")]
        if decided_cut:
            worst = sorted(decided_cut, key=lambda r: r["prob"])[:5]
            print("  lowest-prob picks the floor would now block:")
            for r in worst:
                print(f"    {r['prob']:5.1f}%  {r.get('home_team')} vs "
                      f"{r.get('away_team')}  -> {r.get('result')}")

        summary.append((label, len(rows), have_prob, kept, cut, missing))

    print("\n" + "=" * 78)
    print("SUMMARY")
    print("=" * 78)
    print(f"{'lane':<22}{'recorded':>9}{'withProb':>9}{'keep':>6}"
          f"{'cut':>5}{'noProb':>7}")
    for label, n, have, kept, cut, missing in summary:
        print(f"{label:<22}{n:>9}{len(have):>9}{len(kept):>6}"
              f"{len(cut):>5}{missing:>7}")


if __name__ == "__main__":
    main()
