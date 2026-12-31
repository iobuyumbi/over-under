"""Turn a model probability into the win rate that band actually delivered.

Why this exists: the engines emit a model probability that is not calibrated
against outcomes, and the gap is different in every lane.  Basketball's Q4
Under claims 96%+ and settles at 100%; the football Home Win banker cohort
claims 90-92% and settles near 61%.  So a raw probability cannot be compared
across lanes and a "90% floor" means something different in each one.

This module fits a monotonically non-decreasing step curve from settled
history (pool-adjacent-violators isotonic regression over fixed probability
bins) and re-maps a raw probability onto the realised rate.  Below ``MIN_ROWS``
settled rows it returns an empty curve and ``calibrate`` is the identity, so
nothing is corrected until a lane has earned it.
"""

BIN_WIDTH = 5.0
MIN_ROWS = 50


def _bucket_key(prob_pct):
    return int(float(prob_pct) // BIN_WIDTH) * BIN_WIDTH


def fit_curve(rows, min_rows=MIN_ROWS):
    """Fit a monotone step curve from settled rows.

    Each row needs a ``prob`` (percentage) and a ``result`` of "win" or
    "loss"; anything else is ignored.  Returns ``[(lo, hi, rate_pct, n), ...]``
    in ascending probability order, or ``[]`` when fewer than ``min_rows``
    settled rows carry a probability.
    """
    buckets = {}
    for row in rows:
        prob = row.get("prob")
        if not isinstance(prob, (int, float)):
            continue
        result = row.get("result")
        if result not in ("win", "loss"):
            continue
        key = _bucket_key(prob)
        wins, losses = buckets.get(key, (0, 0))
        buckets[key] = (wins + (result == "win"), losses + (result == "loss"))

    ordered = [
        {"lo": key, "hi": key + BIN_WIDTH, "w": wins, "l": losses}
        for key, (wins, losses) in sorted(buckets.items())
        if wins + losses
    ]
    if sum(block["w"] + block["l"] for block in ordered) < min_rows:
        return []

    # Pool adjacent violators: merge neighbouring bins whenever the lower
    # probability bin wins less often than the higher one, so the finished
    # curve never decreases as probability rises.
    merged = []
    for block in ordered:
        merged.append(block)
        while len(merged) > 1:
            previous, current = merged[-2], merged[-1]
            prev_rate = previous["w"] / (previous["w"] + previous["l"])
            curr_rate = current["w"] / (current["w"] + current["l"])
            if prev_rate <= curr_rate:
                break
            merged[-2] = {
                "lo": previous["lo"],
                "hi": current["hi"],
                "w": previous["w"] + current["w"],
                "l": previous["l"] + current["l"],
            }
            del merged[-1]

    return [
        (block["lo"], block["hi"], 100.0 * block["w"] / (block["w"] + block["l"]),
         block["w"] + block["l"])
        for block in merged
    ]


def calibrate(prob_pct, curve):
    """Map a raw model probability (percentage) onto the realised rate.

    Falls back to the nearest band outside the fitted range, and to the raw
    probability when no curve was fitted.
    """
    if not curve:
        return prob_pct
    for lo, hi, rate, _n in curve:
        if lo <= prob_pct < hi:
            return rate
    return curve[0][2] if prob_pct < curve[0][0] else curve[-1][2]


def describe(curve):
    """One line per band, for eyeballing a lane's calibration."""
    if not curve:
        return ["  (not enough settled rows with a probability yet)"]
    return [
        "  raw %3d-%3d%%  ->  realised %.1f%%  (n=%d)" % (lo, hi, rate, n)
        for lo, hi, rate, n in curve
    ]


def main():
    import json

    with open("prediction_history.json", encoding="utf-8") as handle:
        history = json.load(handle)
    with open("caution_history.json", encoding="utf-8") as handle:
        caution = json.load(handle)

    lanes = [
        ("btts", history.get("btts", [])),
        ("bb_home_win", history.get("bb_home_win", [])),
        ("bb_q4_under", history.get("bb_q4_under", [])),
        ("home_win", history.get("home_win", [])),
        ("over_under", history.get("over_under", [])),
        ("oo05", history.get("oo05", [])),
        ("home_win_banker", caution.get("banker", [])),
    ]
    for name, rows in lanes:
        curve = fit_curve(rows)
        print("=== %s ===" % name)
        for line in describe(curve):
            print(line)


if __name__ == "__main__":
    main()
