#!/usr/bin/env python3
"""Prediction-history backtest + descriptive analysis.

Borrowed from overunder-v2's `stats`/`backtest` reporting: per-market
Premium-vs-Solid tier split, a monotonicity verdict (if higher tiers are not
clearly better, raising the bar buys nothing), flat-stake ROI in units, a
"drop the worst lane" simulation, and a probability-threshold sweep.

Default mode replays every settled pick in prediction_history.json through
those views. Pass --detail for the older per-league breakdown.
"""
import argparse
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta


SETTLED_RESULTS = frozenset({"win", "loss", "push"})

# Strongest -> weakest. Only used to order the tier listing / monotonicity check.
TIER_ORDER = {
    "perfect": 3, "premium": 3,
    "qualified": 2, "solid": 2,
    "close": 1, "watchlist": 0,
}

# markets in prediction_history.json -> (label, side-key for a split, shown?)
MARKETS = (
    ("home_win", "Home Win", None),
    ("over_under", "Over/Under 2.5", "prediction"),
    ("btts", "BTTS", "prediction"),
    ("oo05", "Over 0.5 Team Goal", "prediction"),
    ("bb_home_win", "BB Home Win", None),
    ("bb_q4_under", "BB Q4 Under", None),
)


def _normalize_result(value):
    value = str(value or "").strip().lower()
    return value if value in SETTLED_RESULTS else "pending"


def _new_counter():
    return {"win": 0, "loss": 0, "push": 0, "pending": 0, "total": 0}


def _add(counter, result):
    bucket = _normalize_result(result)
    counter[bucket] += 1
    counter["total"] += 1


def _summarize(entries, key_fn):
    stats = defaultdict(_new_counter)
    for pick in entries:
        _add(stats[key_fn(pick)], pick.get("result"))
    return stats


def _settled(counter):
    return counter["win"] + counter["loss"] + counter["push"]


def _win_rate(counter):
    settled = _settled(counter)
    if not settled:
        return 0.0
    return counter["win"] / settled * 100.0


def _roi_units(counter, odds):
    """Flat 1-unit stake per decided pick at decimal `odds` (pushes voided)."""
    return counter["win"] * (odds - 1.0) - counter["loss"]


def _roi_pct(counter, odds):
    decided = counter["win"] + counter["loss"]
    if not decided:
        return 0.0
    return _roi_units(counter, odds) / decided * 100.0


def _format_row(label, counter):
    settled = _settled(counter)
    return (
        f"{label}: total={counter['total']} settled={settled} "
        f"win={counter['win']} loss={counter['loss']} push={counter['push']} "
        f"pending={counter['pending']} win_rate={_win_rate(counter):.1f}%"
    )


def _print_section(title):
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def _counter_of(picks):
    counter = _new_counter()
    for pick in picks:
        _add(counter, pick.get("result"))
    return counter


def _line(label, counter, odds, width=14):
    if not _settled(counter):
        print(f"  {label:<{width}} (no settled picks)")
        return
    print(
        f"  {label:<{width}} n={_settled(counter):>5}  "
        f"{counter['win']}W-{counter['loss']}L-{counter['push']}P  "
        f"win={_win_rate(counter):>5.1f}%  "
        f"roi={_roi_units(counter, odds):>+7.1f}u ({_roi_pct(counter, odds):>+5.1f}%)"
    )


def _filter_recent(picks, days):
    if not days:
        return picks
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()[:10]
    return [p for p in picks if str(p.get("date", ""))[:10] >= cutoff]


def _tier_rows(picks, odds):
    """[(tier, counter)] ordered strongest -> weakest."""
    stats = _summarize(picks, key_fn=lambda p: str(p.get("confidence", "N/A")))
    rows = [(name, counter) for name, counter in stats.items()]
    rows.sort(key=lambda item: (TIER_ORDER.get(item[0], -1), _settled(item[1])),
              reverse=True)
    return rows


def _monotonic(rows):
    """True when win% does not degrade as the tier gets weaker."""
    seen = [(name, _win_rate(counter)) for name, counter in rows
            if _settled(counter) and name != "N/A"]
    for (_, weak_pct), (_, strong_pct) in zip(seen[1:], seen[:-1]):
        if weak_pct > strong_pct + 2.0:   # 2pp tolerance for noise
            return False
    return len(seen) >= 2


def _best_drop(picks, odds):
    """Simulate dropping each tier once; return (tier, counter-after-drop) for
    the tier whose removal leaves the best win% (min volume guard)."""
    rows = _tier_rows(picks, odds)
    names = [name for name, counter in rows if _settled(counter)]
    best = None
    for name in names:
        kept = [p for p in picks if str(p.get("confidence", "N/A")) != name]
        counter = _counter_of(kept)
        if _settled(counter) < 10:
            continue
        if best is None or _win_rate(counter) > _win_rate(best[1]):
            best = (name, counter)
    return best


def _sweep_prob(picks, odds, cuts):
    """Win% / ROI as the numeric `prob` floor rises (only picks with prob)."""
    numeric = [p for p in picks if isinstance(p.get("prob"), (int, float))]
    if not numeric:
        return None
    rows = []
    for cut in cuts:
        sel = [p for p in numeric if p["prob"] >= cut]
        rows.append((cut, _counter_of(sel)))
    return rows


def _backtest_market(section, label, split_key, picks, odds):
    picks = [p for p in picks if _normalize_result(p.get("result")) != "pending"]
    if not picks:
        return
    _print_section(f"{label}  [{section}]  settled={len(picks)}  odds={odds}")

    _line("ALL", _counter_of(picks), odds)

    if split_key:
        sides = _summarize(picks, key_fn=lambda p: str(p.get(split_key, "N/A")))
        for side, counter in sorted(sides.items(),
                                    key=lambda kv: _settled(kv[1]), reverse=True):
            _line(f"  {side}", counter, odds)

    rows = _tier_rows(picks, odds)
    if len([r for r in rows if _settled(r[1])]) >= 2:
        print("  BY TIER (Premium -> Solid -> Watchlist):")
        for name, counter in rows:
            _line(f"    {name}", counter, odds)
        print("    -> monotonic (higher tier wins more): "
              + ("YES" if _monotonic(rows) else "NO -- raising the bar buys little"))

    drop = _best_drop(picks, odds)
    if drop:
        tier, counter = drop
        print(f"  DROP-LANE SIM: removing '{tier}' leaves "
              f"n={_settled(counter)} win={_win_rate(counter):.1f}% "
              f"roi={_roi_units(counter, odds):+.1f}u")

    sweep = _sweep_prob(picks, odds, (50, 55, 60, 65, 70, 75, 80))
    if sweep:
        print("  PROB SWEEP (keep only prob >= cut):")
        for cut, counter in sweep:
            _line(f"    >= {cut}", counter, odds)


def _detail_section(section, picks, args):
    _print_section(f"{section} entries: {len(picks)}")
    overall = _summarize(picks, key_fn=lambda p: "ALL")
    print("\nOverall")
    for _, counter in overall.items():
        print("  " + _format_row("ALL", counter))

    for title, key_fn in (
        ("By confidence", lambda p: p.get("confidence", "N/A")),
        ("By league", lambda p: p.get("league", "N/A")),
    ):
        stats = _summarize(picks, key_fn=key_fn)
        rows = sorted(stats.items(),
                      key=lambda kv: (_settled(kv[1]), _win_rate(kv[1])),
                      reverse=True)
        print(f"\n{title} (sorted by volume)")
        for label, counter in rows[:args.top]:
            if _settled(counter) >= args.min_settled:
                print("  " + _format_row(label, counter))

    if section == "over_under":
        stats = _summarize(picks, key_fn=lambda p: p.get("prediction", "N/A"))
        print("\nBy market (over vs under)")
        for label, counter in sorted(stats.items(),
                                     key=lambda kv: _settled(kv[1]), reverse=True):
            if _settled(counter) >= args.min_settled:
                print("  " + _format_row(label, counter))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", default="prediction_history.json")
    parser.add_argument("--min-settled", type=int, default=5)
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--odds", type=float, default=1.90,
                        help="decimal odds for the flat-stake ROI backtest (default 1.90)")
    parser.add_argument("--days", type=int, default=0,
                        help="only picks from the last N days (0 = all-time)")
    parser.add_argument("--detail", action="store_true",
                        help="also print the older per-league breakdown")
    args = parser.parse_args()

    with open(args.history, "r", encoding="utf-8") as f:
        history = json.load(f)

    window = f"last {args.days}d" if args.days else "all-time"
    _print_section(f"BACKTEST SUMMARY  (flat 1u @ odds {args.odds}, {window})")
    for section, label, split_key in MARKETS:
        picks = _filter_recent(list(history.get(section, []) or []), args.days)
        _backtest_market(section, label, split_key, picks, args.odds)

    if args.detail:
        for section, _, _ in MARKETS:
            picks = _filter_recent(list(history.get(section, []) or []), args.days)
            if picks:
                _detail_section(section, picks, args)


if __name__ == "__main__":
    main()
