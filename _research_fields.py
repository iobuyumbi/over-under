import json
from collections import Counter

with open("prediction_history.json", encoding="utf-8") as f:
    h = json.load(f)

for key in ("over_under", "btts"):
    picks = h.get(key, [])
    print("=" * 70)
    print(key, "total", len(picks))
    print("keys seen:", Counter(k for p in picks for k in p).most_common())
    withprob = [p for p in picks if isinstance(p.get("prob"), (int, float))]
    print("picks with numeric prob:", len(withprob), "of", len(picks))
    settled = [p for p in picks if str(p.get("result")) in ("win", "loss") and isinstance(p.get("prob"), (int, float))]
    print("settled with prob:", len(settled))
    print("--- newest 2 ---")
    for p in picks[-2:]:
        print(json.dumps(p, ensure_ascii=False))
