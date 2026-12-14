import requests

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"),
    "Referer": "https://www.flashscore.com/",
    "Origin": "https://www.flashscore.com",
    "x-fsign": "SW9D1eZo",
}

r = requests.get("https://global.flashscore.ninja/2/x/feed/f_1_-1_3_en_1", headers=HEADERS, timeout=20)
shown = 0
for block in r.text.split("~"):
    fields = {}
    for pair in block.split("\u00ac"):
        if "\u00f7" in pair:
            k, _, v = pair.partition("\u00f7")
            fields[k] = v
    if fields.get("AE") and fields.get("AB") == "3":
        print(fields)
        shown += 1
        if shown >= 2:
            break
