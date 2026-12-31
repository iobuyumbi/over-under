import json, collections

D = "2026-12-30"
ph = json.load(open("prediction_history.json", encoding="utf-8"))
ch = json.load(open("caution_history.json", encoding="utf-8"))

for src, d in (("prediction_history", ph), ("caution_history", ch)):
    for market, rows in d.items():
        if not isinstance(rows, list):
            continue
        if "bb" not in market:
            continue
        c = collections.Counter(r.get("result") for r in rows)
        day = [r for r in rows if r.get("date") == D]
        cday = collections.Counter(r.get("result") for r in day)
        print(f"{src}/{market:18s} all: n={len(rows):4d} {dict(c)}")
        print(f"{'':33s} 12-30: n={len(day):3d} {dict(cday)}")

print("\n--- 12-30 bb_q4_under results ---")
for r in ph.get("bb_q4_under", []):
    if r.get("date") == D:
        print(f"  {r.get('home_team'):26s} v {r.get('away_team'):24s} line={r.get('line')} "
              f"prob={r.get('prob')} res={r.get('result')} q4={r.get('q4_total')} score={r.get('final_score')}")
