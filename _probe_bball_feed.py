#!/usr/bin/env python3
"""Probe Flashscore basketball team results feed."""
import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.flashscore.com/",
    "Origin": "https://www.flashscore.com",
    "x-fsign": "SW9D1eZo",
}

TEAM_ID = "6LA8RaW1"  # Atenas (from the day feed)

patterns = [
    f"df_team_1_{TEAM_ID}",
    f"df_te_1_{TEAM_ID}",
    f"df_te_3_{TEAM_ID}",
    f"df_team_{TEAM_ID}",
    f"f_team_{TEAM_ID}",
    f"df_1_{TEAM_ID}",
    f"df_3_{TEAM_ID}",
    f"df_team_results_{TEAM_ID}",
    f"team_{TEAM_ID}",
    f"df_tm_3_{TEAM_ID}",
    f"df_tm_1_{TEAM_ID}",
    f"df_su_team_{TEAM_ID}",
]

for p in patterns:
    url = f"https://global.flashscore.ninja/2/x/feed/{p}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        text = r.text
        blocks = [b for b in text.split("~") if b.strip()]
        print(f"  {p}: status={r.status_code} len={len(text)} blocks={len(blocks)}")
        if len(text) > 50 and r.status_code == 200:
            print(f"      SAMPLE: {text[:400]}")
    except Exception as e:
        print(f"  {p}: ERROR {e}")

# Also try fetching the team HTML page and look for feed URLs embedded.
print("\n--- TEAM HTML PAGE ---")
team_url = f"https://www.flashscore.com/basketball/team/{TEAM_ID}/"
try:
    r = requests.get(team_url, headers=HEADERS, timeout=15)
    print(f"  HTML status={r.status_code} len={len(r.text)}")
    import re
    feeds = sorted(set(re.findall(r"feed/[^\"' <>]+", r.text)))
    print(f"  feed URLs found: {feeds[:30]}")
    # Also look for any API/feed patterns
    api = sorted(set(re.findall(r"(?:api|feed)/[^\"' <>\"]{5,80}", r.text)))
    for a in api[:30]:
        print(f"    api: {a}")
except Exception as e:
    print(f"  ERROR: {e}")
