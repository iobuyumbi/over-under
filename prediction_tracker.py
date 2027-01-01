#!/usr/bin/env python3 
""" 
PREDICTION TRACKER - PRODUCTION VERSION 
======================================= 
Tracks performance of Over 2.5 and Home Win predictions with auto-updating stats. 
""" 
 
import json
import os
import csv
import logging
import re
import tempfile
from datetime import datetime, timedelta
from collections import defaultdict

from config import BB_Q4_LINES

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO) 
 
HISTORY_FILE = "prediction_history.json" 
CAUTION_HISTORY_FILE = "caution_history.json"
BLACKLIST_FILE = "blacklist.json"
SETTLED_RESULTS = frozenset({"win", "loss", "push"})
MEDIUM = "MEDIUM"

MARKET_HOME_WIN = "home_win"
MARKET_OVER25 = "over25"
MARKET_UNDER25 = "under25"
MARKET_BTTS_YES = "btts_yes"
MARKET_BTTS_NO = "btts_no"
MARKET_OVER05_TG = "over05_tg"
MARKET_BB_HOME_WIN = "bb_home_win"
MARKET_BB_Q4_UNDER = "bb_q4_under"
SUPPORTED_MARKETS = frozenset({
    MARKET_HOME_WIN, MARKET_OVER25, MARKET_UNDER25,
    MARKET_BTTS_YES, MARKET_BTTS_NO,
    MARKET_OVER05_TG,
    MARKET_BB_HOME_WIN, MARKET_BB_Q4_UNDER,
})

# User-facing label helpers
PICK_TIER_PREMIUM = "🔥 Premium picks"
PICK_TIER_STRONG = "✅ Solid picks"
PICK_TIER_VALUE = "👀 Watchlist"

COMPACT_TIER_HEADER_PREMIUM = "🔥 Premium"
COMPACT_TIER_HEADER_STRONG = "✅ Solid"
COMPACT_TIER_HEADER_WATCH = "👀 Watchlist"

TIER_ICON = {
    "perfect": "🔥", "qualified": "✅", "close": "👀",
    "premium": "🔥", "solid": "✅", "watchlist": "👀",
    "Premium": "🔥", "Solid": "✅", "Watchlist": "👀",
    "elite": "🎯",
}
MARKET_SECTION_DIVIDER = "───────────"


def market_short_label(market_label):
    """Short market code for compact Telegram lines (HW, O2.5, BTTS+, etc.)."""
    key = str(market_label or "").strip().lower().replace(" ", "_")
    mapping = {
        "home_win": "HW", "homewin": "HW",
        "over_2.5": "O2.5", "over25": "O2.5", "over": "O2.5",
        "under_2.5": "U2.5", "under25": "U2.5", "under": "U2.5",
        "btts_yes": "BTTS+", "bttsyes": "BTTS+", "yes": "BTTS+",
        "btts_no": "BTTS-", "bttsno": "BTTS-", "no": "BTTS-",
        "over05_tg": "O0.5TG", "over_0.5_team_goal": "O0.5TG",
        "oo05": "O0.5TG", "o0.5tg": "O0.5TG",
        "bb_home_win": "BB-HW", "bb_homewin": "BB-HW",
        "bb_q4_under": "Q4U", "q4_under": "Q4U", "q4under": "Q4U",
    }
    return mapping.get(key, str(market_label or "").strip())


def tier_icon(tier_or_confidence):
    """Single emoji for pick tier."""
    key = str(tier_or_confidence or "").strip()
    return TIER_ICON.get(key, TIER_ICON.get(key.lower(), ""))


def format_confidence_label(confidence):
    """Turn model confidence into readable report text."""
    mapping = {
        "HIGH": "High confidence",
        "MEDIUM": "Medium confidence",
        "LOW": "Low confidence",
        "perfect": "Premium",
        "qualified": "Solid",
        "close": "Watchlist",
        "elite": "Elite (90%+ scenario)",
    }
    text = str(confidence or "N/A")
    return mapping.get(text, mapping.get(text.upper(), text))


def format_result_badge(result):
    """Short result label for settled picks."""
    normalized = str(result or "").lower()
    return {
        "win": "✅ Win",
        "loss": "❌ Loss",
        "push": "➖ Push",
    }.get(normalized, "⏳ Pending")


def format_result_tag(result):
    """Bracket tag for results summaries."""
    normalized = str(result or "").lower()
    return {"win": "✅", "loss": "❌", "push": "➖"}.get(normalized, "⏳")


def pick_item_date(item):
    """Match date (YYYY-MM-DD) from a predictor result item."""
    match = item.get("match") or {}
    return str(match.get("date", ""))[:10]


def filter_pick_items_by_dates(items, dates):
    """Keep only picks whose fixture falls on one of the given dates.

    Used by the engines' publish window: a single published day passes a
    one-element list, while a multi-day board passes every day it advertises
    (see --publish-days).  An empty/None ``dates`` keeps everything.
    """
    if not dates:
        return list(items)
    wanted = {str(d)[:10] for d in dates}
    return [p for p in items if pick_item_date(p) in wanted]


def filter_pick_items_by_date(items, target_date):
    """Keep only picks whose fixture falls on target_date."""
    return filter_pick_items_by_dates(items, [target_date] if target_date else None)


def write_telegram_section(body, path):
    """Persist Telegram section body for build_telegram_daily.py (CI-safe)."""
    text = (body or "").strip() or "— none"
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
        f.write("\n")
    return text


def format_compact_pick_line(home, away, market, tier=None, prob=None, date=None, *, show_tier_icon=False):
    """Single-line pick for Telegram. Per-pick tier icon is disabled by default - keep
    the icon only on the tier group header (🔥 Premium / ✅ Solid / 👀 Watchlist) to
    avoid visual noise on long new-season match lists."""
    short = market_short_label(market)
    label = f"{home} vs {away}"
    if show_tier_icon:
        tier_key = str(tier or "").lower()
        icon = TIER_ICON.get(tier_key, "")
        if icon:
            label = f"{icon} {label}"
    parts = [label, short]
    if prob is not None:
        parts.append(f"{prob}%")
    if date:
        parts.append(str(date))
    return " · ".join(parts)


def format_compact_result_line(pick, market_label):
    """Single-line settled result for Telegram."""
    home = pick.get("home_team", pick.get("home"))
    away = pick.get("away_team", pick.get("away"))
    result = resolve_pick_result(pick)
    score = pick.get("final_score", "")
    tag = format_result_tag(result)
    short = market_short_label(market_label)
    line = f"{tag} {home} vs {away} · {short}"
    if score:
        line += f" {score}"
    return line


def build_telegram_yesterday_block(max_lines=None):
    """One shared yesterday block for all Telegram messages.

    Results must remain complete: Telegram delivery chunks long messages, so
    truncating settled picks here only hides information from subscribers.
    ``max_lines`` is retained as an optional explicit preview limit for callers
    that genuinely need one.
    """
    yesterday, results, summary = get_yesterday_results(
        prediction_type=None, detailed=False, compact=False
    )
    if not results:
        return []

    lines = []
    hdr = format_yesterday_header(summary)
    title = f"Yesterday · {yesterday}"
    if hdr:
        clean = hdr.replace("📊 Record: ", "").replace("⏳ Pending: ", "")
        title = f"{title} · {clean}"
    lines.append(title)
    lines.append("")
    visible_results = results if max_lines is None else results[:max_lines]
    for line in visible_results:
        lines.append(line)
        lines.append("")
    while lines and not lines[-1].strip():
        lines.pop()
    remaining = len(results) - len(visible_results)
    if remaining > 0:
        lines.append(f"+{remaining} more")
    return lines


def _load_blocked_team_list(key, label):
    """Load a normalised club blocklist from blacklist.json under ``key``.

    Each entry is a club name or an object ``{"name": ..., "aliases": [...]}``.
    Shared by the football and basketball home-win blocklists so the two match
    names identically.  ``label`` is only used in log messages.
    """
    blacklist_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), BLACKLIST_FILE)
    if not os.path.exists(blacklist_path):
        return []
    try:
        with open(blacklist_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to parse blacklist.json (%s); %s team blocks disabled", exc, label)
        return []
    entries = data.get(key)
    if not isinstance(entries, list) or not entries:
        return []
    normalized = []
    for entry in entries:
        if isinstance(entry, str):
            name, aliases = entry, []
        elif isinstance(entry, dict):
            name = entry.get("name", "")
            aliases = entry.get("aliases", []) or []
        else:
            continue
        # _normalize_label() is defined further down the module, so the loader
        # (which runs at import time) normalises inline with the same rule.
        name = str(name or "").strip().lower()
        if not name:
            continue
        normalized.append({
            "name": name,
            "aliases": [str(a).strip().lower() for a in aliases if str(a).strip()],
        })
    if normalized:
        logger.info("Loaded %d %s team block(s) from blacklist.json", len(normalized), label)
    return normalized


def _load_blocked_home_win_teams():
    """Clubs excluded from football HOME WIN picks only, from blacklist.json."""
    return _load_blocked_team_list("blocked_home_win_teams", "home-win")


BLOCKED_HOME_WIN_TEAMS = _load_blocked_home_win_teams()


def _load_blocked_basketball_home_win_teams():
    """Clubs excluded from BASKETBALL HOME WIN picks, from blacklist.json.

    Kept separate from the football list because a club name can be shared across
    sports (Real Madrid, Monaco, Maccabi Tel Aviv all play hoops too), and only
    the hoops side should be blocked here.
    """
    return _load_blocked_team_list("blocked_basketball_home_win_teams", "basketball home-win")


BLOCKED_BASKETBALL_HOME_WIN_TEAMS = _load_blocked_basketball_home_win_teams()


# ─── Blocklist editing (auto-block on a failed pick, auto-release on review) ──

def _blacklist_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), BLACKLIST_FILE)


def _load_raw_blacklist():
    """Raw blacklist.json dict (NOT normalised) — for read-modify-write edits."""
    if not os.path.exists(_blacklist_path()):
        return {}
    try:
        with open(_blacklist_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to parse blacklist.json (%s); edit skipped", exc)
        return {}
    return data if isinstance(data, dict) else {}


def _save_raw_blacklist(data):
    """Atomically rewrite blacklist.json, keeping it hand-editable (UTF-8,
    no \\u escapes). A crash cannot leave a truncated, unparseable file."""
    path = _blacklist_path()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _block_entry_keys(entry):
    """Lowercased name+alias set for one blocklist entry (str or dict)."""
    if isinstance(entry, str):
        names = [entry]
    elif isinstance(entry, dict):
        names = [entry.get("name", "")] + list(entry.get("aliases") or [])
    else:
        names = []
    return {str(n).strip().lower() for n in names if str(n).strip()}


def _block_team_in(list_key, club, reason=None, blocked_on=None, dry_run=False):
    """Auto-block a club from one market's home-win list. Idempotent.

    Auto-blocks carry ``"auto": true`` plus the block date and reason so the
    review can tell them apart from hand-curated blocks. Returns True only when
    a NEW block was written (a club already listed by name or alias is left
    untouched).
    """
    club = (club or "").strip()
    if not club:
        return False
    data = _load_raw_blacklist()
    entries = data.setdefault(list_key, [])
    if not isinstance(entries, list):
        return False
    key = club.lower()
    if any(key in _block_entry_keys(e) for e in entries):
        return False
    entries.append({
        "name": club,
        "auto": True,
        "blocked_on": blocked_on or datetime.now().strftime("%Y-%m-%d"),
        "reason": reason or "lost as a published home-win pick",
    })
    if not dry_run:
        _save_raw_blacklist(data)
    return True


def _unblock_team_in(list_key, club, dry_run=False):
    """Remove a club (matched by name or alias) from one market's home-win list."""
    club = (club or "").strip()
    if not club:
        return False
    data = _load_raw_blacklist()
    entries = data.get(list_key)
    if not isinstance(entries, list):
        return False
    key = club.lower()
    kept = [e for e in entries if key not in _block_entry_keys(e)]
    if len(kept) == len(entries):
        return False
    data[list_key] = kept
    if not dry_run:
        _save_raw_blacklist(data)
    return True


def _block_dates_in(list_key):
    """Map each blocked club name/alias (lowercased) to its block date.

    Value is ``"YYYY-MM-DD"`` for auto-blocks or None for hand-curated entries
    (which carry no date, so their whole history counts). A dated club only
    counts fixtures from its block date onward — a re-blocked club must prove
    itself again rather than riding old wins.
    """
    data = _load_raw_blacklist()
    entries = data.get(list_key)
    if not isinstance(entries, list):
        return {}
    out = {}
    for entry in entries:
        blocked_on = entry.get("blocked_on") if isinstance(entry, dict) else None
        for key in _block_entry_keys(entry):
            out[key] = blocked_on
    return out


def block_home_win_team(club, reason=None, blocked_on=None, dry_run=False):
    """Auto-block a football club from HOME WIN picks. See ``_block_team_in``."""
    return _block_team_in("blocked_home_win_teams", club, reason, blocked_on, dry_run)


def unblock_home_win_team(club, dry_run=False):
    """Remove a football club (name or alias) from the HOME WIN blocklist."""
    return _unblock_team_in("blocked_home_win_teams", club, dry_run)


def home_win_block_dates():
    """Block-date map for the football HOME WIN blocklist."""
    return _block_dates_in("blocked_home_win_teams")


def block_basketball_home_win_team(club, reason=None, blocked_on=None, dry_run=False):
    """Auto-block a basketball club from HOME WIN picks. See ``_block_team_in``."""
    return _block_team_in("blocked_basketball_home_win_teams", club, reason, blocked_on, dry_run)


def unblock_basketball_home_win_team(club, dry_run=False):
    """Remove a basketball club (name or alias) from the HOME WIN blocklist."""
    return _unblock_team_in("blocked_basketball_home_win_teams", club, dry_run)


def basketball_home_win_block_dates():
    """Block-date map for the basketball HOME WIN blocklist."""
    return _block_dates_in("blocked_basketball_home_win_teams")


def _team_name_matches(normalized, candidate):
    """Exact club-name match, plus a whole-word form for multi-word entries.

    Exact matching is what keeps a short, ambiguous name like ``inter`` from
    catching ``inter miami cf``, and it is why entries carry aliases for clubs
    the engine stores under a shortened name.  Only a multi-word entry may also
    match a LONGER stored name (``real madrid`` catches ``real madrid castilla``);
    a shorter name never matches a longer entry, so ``independiente`` does not
    catch ``independiente del valle``.
    """
    if not normalized or not candidate:
        return False
    if normalized == candidate:
        return True
    if " " in candidate and re.search(rf"(^|\s){re.escape(candidate)}(\s|$)", normalized):
        return True
    return False


def _matches_block_list(team_name, entries):
    """True when a club name matches any entry (name or alias) in ``entries``."""
    normalized = _normalize_label(team_name)
    if not normalized:
        return False
    for entry in entries:
        for candidate in [entry["name"], *entry["aliases"]]:
            if _team_name_matches(normalized, candidate):
                return True
    return False


def is_blocked_home_win_team(team_name):
    """True when a club is on the football home-win team blocklist."""
    return _matches_block_list(team_name, BLOCKED_HOME_WIN_TEAMS)


def is_blocked_basketball_home_win_team(team_name):
    """True when a club is on the basketball home-win team blocklist."""
    return _matches_block_list(team_name, BLOCKED_BASKETBALL_HOME_WIN_TEAMS)


_AUTO_BLOCK_POOR_LEAGUES = str(os.getenv("AUTO_BLOCK_POOR_LEAGUES", "1")).strip().lower() not in {"0", "false", "no"}
_AUTO_BLOCK_LEAGUE_WINDOW_DAYS = int(os.getenv("AUTO_BLOCK_LEAGUE_WINDOW_DAYS", "120"))
_AUTO_BLOCK_LEAGUE_MIN_DECIDED = int(os.getenv("AUTO_BLOCK_LEAGUE_MIN_DECIDED", "10"))
_AUTO_BLOCK_LEAGUE_MAX_WIN_RATE = float(os.getenv("AUTO_BLOCK_LEAGUE_MAX_WIN_RATE", "0.50"))
_AUTO_BLOCK_LEAGUE_MIN_DECIDED_LOW_SAMPLE = int(os.getenv("AUTO_BLOCK_LEAGUE_MIN_DECIDED_LOW_SAMPLE", "3"))
_AUTO_BLOCK_LEAGUE_MAX_WIN_RATE_LOW_SAMPLE = float(os.getenv("AUTO_BLOCK_LEAGUE_MAX_WIN_RATE_LOW_SAMPLE", "0.35"))
# Known weak-ROI regions: bucket variants (e.g. "League of Ireland" + "Div 1") for auto-block stats.
_WEAK_ROI_LEAGUE_KEYWORDS = (
    "ireland",
    "irish",
    "fai cup",
    "allsvenskan",
    "superettan",
    "belarus",
    "k-league",
    "k league",
    "mexican primera",
    "brazilian serie a",
    "mls",
    "ecuador",
    "argentina",
    "chile",
)
_AUTO_BLOCK_WEAK_ROI_REGIONS = str(os.getenv("AUTO_BLOCK_WEAK_ROI_REGIONS", "1")).strip().lower() not in {"0", "false", "no"}
_WEAK_ROI_MIN_DECIDED_TO_ALLOW = int(os.getenv("WEAK_ROI_MIN_DECIDED_TO_ALLOW", "2"))
_WEAK_ROI_MIN_WIN_RATE_TO_ALLOW = float(os.getenv("WEAK_ROI_MIN_WIN_RATE_TO_ALLOW", "0.60"))
_AUTO_BLOCK_WEAK_ROI_MIN_DECIDED = int(os.getenv("AUTO_BLOCK_WEAK_ROI_MIN_DECIDED", "3"))
_AUTO_BLOCK_WEAK_ROI_MAX_WIN_RATE = float(os.getenv("AUTO_BLOCK_WEAK_ROI_MAX_WIN_RATE", "0.50"))
_POOR_LEAGUE_KEYWORDS_CACHE = None
_POOR_LEAGUE_KEYWORDS_BY_MARKET_CACHE = None
_BUCKET_STATS_BY_MARKET_CACHE = None


def _market_for_over_under_pick(pick):
    """Derive a fine-grained market bucket from an over_under history pick."""
    prediction = str(pick.get("prediction", "")).strip().lower()
    if prediction == "over":
        return MARKET_OVER25
    if prediction == "under":
        return MARKET_UNDER25
    return None


def _market_for_btts_pick(pick):
    """Derive a fine-grained market bucket from a btts history pick."""
    prediction = str(pick.get("prediction", "")).strip().lower()
    if prediction in ("yes", "btts_yes", "btts yes"):
        return MARKET_BTTS_YES
    if prediction in ("no", "btts_no", "btts no"):
        return MARKET_BTTS_NO
    return None


def _market_for_oo05_pick(pick):
    """Derive the market bucket from an oo05 history pick (always over05_tg)."""
    return MARKET_OVER05_TG


def _league_bucket_key(league):
    """Collapse weak-ROI league name variants into one bucket keyword."""
    normalized = _normalize_label(league)
    if not normalized:
        return ""
    for kw in _WEAK_ROI_LEAGUE_KEYWORDS:
        if kw in normalized:
            return kw
    return normalized


def _is_weak_roi_bucket_key(key):
    return key in _WEAK_ROI_LEAGUE_KEYWORDS


def _auto_block_threshold_hit(decided, win_rate, is_weak_roi_bucket=False):
    if is_weak_roi_bucket and decided >= _AUTO_BLOCK_WEAK_ROI_MIN_DECIDED:
        if win_rate < _AUTO_BLOCK_WEAK_ROI_MAX_WIN_RATE:
            return True
    return (
        (decided >= _AUTO_BLOCK_LEAGUE_MIN_DECIDED and win_rate < _AUTO_BLOCK_LEAGUE_MAX_WIN_RATE)
        or (
            decided >= _AUTO_BLOCK_LEAGUE_MIN_DECIDED_LOW_SAMPLE
            and win_rate < _AUTO_BLOCK_LEAGUE_MAX_WIN_RATE_LOW_SAMPLE
        )
    )


def _weak_roi_blocks_market(league, market):
    """Block weak-ROI leagues until they prove profitable on this market.

    Season-start safety: with less than the minimum decided evidence we
    CANNOT block — doing so creates a self-fulfilling invisibility loop
    where every match for Allsvenskan, MLS, Mexico, Argentina, etc. is
    hidden from the start and history never accumulates. Return False
    (allow) until settled data exists.
    """
    if not _AUTO_BLOCK_WEAK_ROI_REGIONS or market not in SUPPORTED_MARKETS:
        return False
    normalized = _normalize_label(league)
    if not normalized:
        return False
    bucket = None
    for kw in _WEAK_ROI_LEAGUE_KEYWORDS:
        if kw in normalized:
            bucket = kw
            break
    if not bucket:
        return False
    bucket_stats = _ensure_bucket_stats().get(market, {}).get(bucket, {})
    decided = bucket_stats.get("win", 0) + bucket_stats.get("loss", 0)
    if decided < _WEAK_ROI_MIN_DECIDED_TO_ALLOW:
        return False
    win_rate = bucket_stats.get("win", 0) / decided
    return win_rate < _WEAK_ROI_MIN_WIN_RATE_TO_ALLOW


def _compute_poor_league_tables():
    """Compute (global_frozenset, {market: frozenset}, bucket_stats_by_market)."""
    history = load_history()
    cutoff = datetime.now().date() - timedelta(days=max(0, _AUTO_BLOCK_LEAGUE_WINDOW_DAYS))

    combined_stats = defaultdict(lambda: {"win": 0, "loss": 0, "push": 0})
    per_market_stats = {
        m: defaultdict(lambda: {"win": 0, "loss": 0, "push": 0}) for m in SUPPORTED_MARKETS
    }

    for pick in history.get("home_win", []) or []:
        league = pick.get("league")
        if not league:
            continue
        pick_date = _parse_pick_date(pick.get("date"))
        if pick_date and pick_date < cutoff:
            continue
        result = resolve_pick_result(pick)
        normalized_result = str(result or "").strip().lower()
        if normalized_result not in SETTLED_RESULTS:
            continue
        bucket = _league_bucket_key(league)
        if not bucket:
            continue
        combined_stats[bucket][normalized_result] += 1
        per_market_stats[MARKET_HOME_WIN][bucket][normalized_result] += 1

    for pick in history.get("over_under", []) or []:
        league = pick.get("league")
        if not league:
            continue
        pick_date = _parse_pick_date(pick.get("date"))
        if pick_date and pick_date < cutoff:
            continue
        result = resolve_pick_result(pick)
        normalized_result = str(result or "").strip().lower()
        if normalized_result not in SETTLED_RESULTS:
            continue
        bucket = _league_bucket_key(league)
        if not bucket:
            continue
        combined_stats[bucket][normalized_result] += 1
        fine = _market_for_over_under_pick(pick)
        if fine in per_market_stats:
            per_market_stats[fine][bucket][normalized_result] += 1

    for pick in history.get("btts", []) or []:
        league = pick.get("league")
        if not league:
            continue
        pick_date = _parse_pick_date(pick.get("date"))
        if pick_date and pick_date < cutoff:
            continue
        result = resolve_pick_result(pick)
        normalized_result = str(result or "").strip().lower()
        if normalized_result not in SETTLED_RESULTS:
            continue
        bucket = _league_bucket_key(league)
        if not bucket:
            continue
        combined_stats[bucket][normalized_result] += 1
        fine = _market_for_btts_pick(pick)
        if fine in per_market_stats:
            per_market_stats[fine][bucket][normalized_result] += 1

    for pick in history.get("oo05", []) or []:
        league = pick.get("league")
        if not league:
            continue
        pick_date = _parse_pick_date(pick.get("date"))
        if pick_date and pick_date < cutoff:
            continue
        result = resolve_pick_result(pick)
        normalized_result = str(result or "").strip().lower()
        if normalized_result not in SETTLED_RESULTS:
            continue
        bucket = _league_bucket_key(league)
        if not bucket:
            continue
        combined_stats[bucket][normalized_result] += 1
        fine = _market_for_oo05_pick(pick)
        if fine in per_market_stats:
            per_market_stats[fine][bucket][normalized_result] += 1

    def _reduce(stats_map):
        poor = set()
        details = []
        for bucket, counter in stats_map.items():
            decided = counter["win"] + counter["loss"]
            win_rate = counter["win"] / decided if decided else 0.0
            if _auto_block_threshold_hit(decided, win_rate, is_weak_roi_bucket=_is_weak_roi_bucket_key(bucket)):
                keyword = _normalize_label(bucket)
                if keyword:
                    poor.add(keyword)
                    details.append((win_rate, decided, bucket))
        return poor, details

    bucket_stats_by_market = {
        market: {bucket: dict(counter) for bucket, counter in stats_map.items()}
        for market, stats_map in per_market_stats.items()
    }

    if not _AUTO_BLOCK_POOR_LEAGUES:
        empty = frozenset()
        return empty, {m: empty for m in SUPPORTED_MARKETS}, bucket_stats_by_market

    combined_poor, combined_details = _reduce(combined_stats)
    combined_frozen = frozenset(combined_poor)
    by_market_frozen = {}
    for market in SUPPORTED_MARKETS:
        poor_set, market_details = _reduce(per_market_stats[market])
        by_market_frozen[market] = frozenset(poor_set)
        if market_details:
            market_details.sort(key=lambda item: (item[0], -item[1], str(item[2])))
            preview = ", ".join(str(name) for _, __, name in market_details[:5])
            logger.info(
                "Auto-blocking %d poor-performing league(s) for market=%s based on last %d days (min=%d@%.0f%%, low_sample=%d@%.0f%%). Example: %s",
                len(poor_set),
                market,
                _AUTO_BLOCK_LEAGUE_WINDOW_DAYS,
                _AUTO_BLOCK_LEAGUE_MIN_DECIDED,
                _AUTO_BLOCK_LEAGUE_MAX_WIN_RATE * 100.0,
                _AUTO_BLOCK_LEAGUE_MIN_DECIDED_LOW_SAMPLE,
                _AUTO_BLOCK_LEAGUE_MAX_WIN_RATE_LOW_SAMPLE * 100.0,
                preview,
            )

    if combined_details:
        combined_details.sort(key=lambda item: (item[0], -item[1], str(item[2])))
        preview = ", ".join(str(name) for _, __, name in combined_details[:5])
        logger.info(
            "Auto-blocking %d poor-performing league(s) combined across markets based on last %d days (min=%d@%.0f%%, low_sample=%d@%.0f%%). Example: %s",
            len(combined_frozen),
            _AUTO_BLOCK_LEAGUE_WINDOW_DAYS,
            _AUTO_BLOCK_LEAGUE_MIN_DECIDED,
            _AUTO_BLOCK_LEAGUE_MAX_WIN_RATE * 100.0,
            _AUTO_BLOCK_LEAGUE_MIN_DECIDED_LOW_SAMPLE,
            _AUTO_BLOCK_LEAGUE_MAX_WIN_RATE_LOW_SAMPLE * 100.0,
            preview,
        )
    return combined_frozen, by_market_frozen, bucket_stats_by_market


def _ensure_poor_cache():
    global _POOR_LEAGUE_KEYWORDS_CACHE, _POOR_LEAGUE_KEYWORDS_BY_MARKET_CACHE, _BUCKET_STATS_BY_MARKET_CACHE
    if (
        _POOR_LEAGUE_KEYWORDS_CACHE is None
        or _POOR_LEAGUE_KEYWORDS_BY_MARKET_CACHE is None
        or _BUCKET_STATS_BY_MARKET_CACHE is None
    ):
        combined, by_market, bucket_stats = _compute_poor_league_tables()
        _POOR_LEAGUE_KEYWORDS_CACHE = combined
        _POOR_LEAGUE_KEYWORDS_BY_MARKET_CACHE = by_market
        _BUCKET_STATS_BY_MARKET_CACHE = bucket_stats
    return _POOR_LEAGUE_KEYWORDS_CACHE, _POOR_LEAGUE_KEYWORDS_BY_MARKET_CACHE


def _ensure_bucket_stats():
    _ensure_poor_cache()
    return _BUCKET_STATS_BY_MARKET_CACHE or {}


def _parse_pick_date(value):
    if not value:
        return None
    text = str(value).strip()
    if len(text) >= 10:
        text = text[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _get_poor_league_keywords():
    """Legacy combined (all-markets-mixed) poor-league keywords.

    Prefer _get_poor_league_keywords_for_market() when the caller knows the market.
    """
    combined, _ = _ensure_poor_cache()
    return combined


def _get_poor_league_keywords_for_market(market):
    """Return the per-market poor-league keyword set for the given market.

    - market in SUPPORTED_MARKETS → that market's own auto-block set
    - market is None (or unknown) → empty set (static blocklist still applies)
    """
    _, by_market = _ensure_poor_cache()
    if market in by_market:
        return by_market[market]
    return frozenset()


def _normalize_label(value):
    return str(value or "").strip().lower()


def _market_keyword_match(normalized_league, keywords):
    if not normalized_league or not keywords:
        return False
    for kw in keywords:
        if kw and kw in normalized_league:
            return True
    return False


def is_blocked_league(league, market=None):
    """True when a league is statistically auto-blocked for `market`.

    Region/integrity league blocking has been retired; only the statistical
    auto-block (weak ROI / poor win rate) remains. When `market` is provided the
    per-market auto-block set is consulted; otherwise the legacy combined
    auto-block set is used for backward compatibility.
    """
    normalized = _normalize_label(league)
    if not normalized:
        return False
    if market in SUPPORTED_MARKETS and _weak_roi_blocks_market(league, market):
        return True
    if market in SUPPORTED_MARKETS:
        keywords = _get_poor_league_keywords_for_market(market)
    else:
        keywords = _get_poor_league_keywords()
    return _market_keyword_match(normalized, keywords)


def is_blocked_match(home, away, league="", market=None):
    """True when a fixture should be excluded from new predictions for `market`.

    Region/integrity blocking has been retired, so only the statistical
    per-market auto-block applies (consulted when `market` is provided).
    """
    return is_blocked_league(league, market=market)


def is_blocked_pick(pick, market=None):
    """True for existing history picks that should be ignored for the given market.

    If `market` is omitted, we infer it from the pick itself: home_win section picks
    are MARKET_HOME_WIN; over_under picks use prediction='over'/'under' to map to
    MARKET_OVER25 / MARKET_UNDER25.
    """
    inferred = market
    if inferred is None:
        section = str(pick.get("type") or pick.get("section") or "").strip().lower()
        if section == "home_win":
            inferred = MARKET_HOME_WIN
        elif section == "over_under":
            inferred = _market_for_over_under_pick(pick)
        elif section == "btts":
            inferred = _market_for_btts_pick(pick)
        elif section == "oo05":
            inferred = _market_for_oo05_pick(pick)
        else:
            prediction = str(pick.get("prediction", "")).strip().lower()
            if prediction == "over":
                inferred = MARKET_OVER25
            elif prediction == "under":
                inferred = MARKET_UNDER25
            elif prediction in ("yes", "btts_yes"):
                inferred = MARKET_BTTS_YES
            elif prediction in ("no", "btts_no"):
                inferred = MARKET_BTTS_NO
            elif prediction in ("over05_tg",):
                inferred = MARKET_OVER05_TG
    return is_blocked_match(
        pick.get("home_team", pick.get("home", "")),
        pick.get("away_team", pick.get("away", "")),
        pick.get("league", ""),
        market=inferred,
    )


def is_blocked_fixture(fixture, market=None):
    """True when a fixture should be excluded for the given market.

    Typical market values: MARKET_HOME_WIN, MARKET_OVER25, MARKET_UNDER25,
    MARKET_BTTS_YES, MARKET_BTTS_NO, or None (legacy combined auto-block).
    """
    return is_blocked_match(
        fixture.get("home", fixture.get("home_team", "")),
        fixture.get("away", fixture.get("away_team", "")),
        fixture.get("league", ""),
        market=market,
    )


def is_static_blocked_match(home, away, league="", market=None):
    """Static blocking for ``market`` — the home-win club blocklist only.

    Region/integrity blocking has been retired. Statistical auto-blocks (weak
    ROI, poor-league win rates) are deliberately NOT checked here, so predictors
    still compute picks for statistically-blocked leagues and the history stats
    can be built. ``market=MARKET_HOME_WIN`` consults the home-win team
    blocklist, which names clubs excluded from Home Win picks alone.
    """
    if market == MARKET_HOME_WIN:
        return is_blocked_home_win_team(home) or is_blocked_home_win_team(away)
    return False


def is_static_blocked_fixture(fixture, market=None):
    """Static-block (club list) equivalent of is_blocked_fixture()."""
    return is_static_blocked_match(
        fixture.get("home", fixture.get("home_team", "")),
        fixture.get("away", fixture.get("away_team", "")),
        fixture.get("league", ""),
        market=market,
    )


def is_home_win_team_blocked_fixture(fixture):
    """True when a fixture is excluded from Home Win picks by the club list.

    These are the clubs that keep drawing as favourites. They are still
    analysed and shown, but parked in a separate caution block instead of the
    picks.
    """
    home = fixture.get("home", fixture.get("home_team", ""))
    away = fixture.get("away", fixture.get("away_team", ""))
    return is_blocked_home_win_team(home) or is_blocked_home_win_team(away)


def is_statistical_block_only(home, away, league, market):
    """True when the fixture is blocked ONLY by statistical auto-blocks.

    - Returns False if it is NOT blocked at all.
    - Returns True only for a statistical per-market auto-block, which is
      exactly the "track but don't publish" case.
    """
    return bool(market in SUPPORTED_MARKETS and is_blocked_league(league, market=market))


def describe_pick_categories(home, away, league, market=None, tier=None, weak_roi_league=False):
    """Human-readable category notes for a tip (shown instead of hiding picks)."""
    categories = []

    tier_text = format_confidence_label(tier)
    if tier_text and str(tier or "").strip():
        icon = tier_icon(tier)
        label = f"{icon} {tier_text}".strip() if icon else tier_text
        categories.append(f"Tier: {label}")

    if weak_roi_league:
        categories.append("League type: weak-ROI region (extra model caution)")

    if market in SUPPORTED_MARKETS and is_statistical_block_only(home, away, league, market):
        name = (league or "").strip() or "this league"
        if _weak_roi_blocks_market(league, market):
            categories.append(f"Auto-flag: {name} — weak ROI history on this market")
        else:
            categories.append(f"Auto-flag: {name} — poor league win rate on this market")

    if not categories:
        categories.append("Standard pick — no extra flags")

    return categories
 
 
def home_win_key(pick):
    return (pick["date"], pick.get("home_team", pick.get("home")),
            pick.get("away_team", pick.get("away")))


def over_under_key(pick):
    return (
        pick["date"],
        pick.get("home_team", pick.get("home")),
        pick.get("away_team", pick.get("away")),
        pick["prediction"],
    )


def btts_key(pick):
    return (
        pick["date"],
        pick.get("home_team", pick.get("home")),
        pick.get("away_team", pick.get("away")),
        pick["prediction"],
    )


def oo05_key(pick):
    return (
        pick["date"],
        pick.get("home_team", pick.get("home")),
        pick.get("away_team", pick.get("away")),
        pick["prediction"],
    )


def bb_home_win_key(pick):
    """Basketball home-win dedup key: date + teams (no draws in hoops)."""
    return (pick["date"], pick.get("home_team", pick.get("home")),
            pick.get("away_team", pick.get("away")))


def bb_q4_under_key(pick):
    """Basketball Q4-under dedup key: date + teams + line."""
    return (
        pick["date"],
        pick.get("home_team", pick.get("home")),
        pick.get("away_team", pick.get("away")),
        str(pick.get("line", "")),
    )


# Sources can date a late kickoff under the day the fixture was scraped rather
# than the day it is played, so the same bet was published on consecutive days
# (and sometimes under two spellings of the same club) — one loss shown twice.
# Two picks are the same fixture when the clubs and side match and their dates
# are within this many days; a club never faces the same opponent twice inside
# the window, so genuine rematches weeks apart are left untouched.
FIXTURE_DEDUP_WINDOW_DAYS = 2


def _canonical_team(value):
    """Club identity for duplicate detection; shares the settlement normalizer."""
    from fetch_results import normalize_team_name
    return normalize_team_name(value)


def _pick_day(pick):
    return str(pick.get("date", ""))[:10]


def _day_gap(day_a, day_b):
    """Absolute day difference, or None when either date is unusable."""
    try:
        first = datetime.strptime(str(day_a)[:10], "%Y-%m-%d")
        second = datetime.strptime(str(day_b)[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        return None
    return abs((first - second).days)


def fixture_identity(pick, section):
    """Identify a bet as (home, away, side[, line]) — clubs normalised, no date."""
    home = _canonical_team(pick.get("home_team", pick.get("home")))
    away = _canonical_team(pick.get("away_team", pick.get("away")))
    if section in ("home_win", "bb_home_win"):
        return (home, away, section)
    if section == "bb_q4_under":
        return (home, away, "under", str(pick.get("line", "")))
    return (home, away, str(pick.get("prediction", "")).strip().lower())


def build_fixture_index(picks, section):
    """Map fixture identity -> the dates already recorded for it."""
    index = {}
    for pick in picks:
        index.setdefault(fixture_identity(pick, section), []).append(_pick_day(pick))
    return index


def index_has_near_duplicate(index, entry, section, window_days=FIXTURE_DEDUP_WINDOW_DAYS):
    """True when ``entry`` repeats a recorded fixture within the dedup window."""
    identity = fixture_identity(entry, section)
    for day in index.get(identity, ()):
        gap = _day_gap(_pick_day(entry), day)
        if gap is not None and gap <= window_days:
            return True
    return False


def index_add(index, entry, section):
    index.setdefault(fixture_identity(entry, section), []).append(_pick_day(entry))


def _pick_better(existing, new):
    """Prefer settled results; otherwise keep the most recent entry."""
    existing_settled = existing.get("result") in SETTLED_RESULTS
    new_settled = new.get("result") in SETTLED_RESULTS
    if existing_settled and not new_settled:
        return existing
    if new_settled and not existing_settled:
        return new
    if existing.get("recorded_at", "") >= new.get("recorded_at", ""):
        return existing
    return new


def dedupe_predictions(picks, key_fn):
    best = {}
    for pick in picks:
        key = key_fn(pick)
        best[key] = _pick_better(best[key], pick) if key in best else pick
    return list(best.values())


def dedupe_predictions_by_fixture(picks, section, window_days=FIXTURE_DEDUP_WINDOW_DAYS):
    """Collapse the same fixture+side recorded on nearby dates into one row.

    Clubs are compared with the settlement normalizer and dates may differ by up
    to ``window_days``, so a bet published under two calendar days (or two
    spellings of a club) survives once.  ``_pick_better`` decides the survivor —
    a settled result is never dropped for a lingering pending duplicate — and
    rematches outside the window are preserved.
    """
    kept = []
    positions = {}
    for pick in picks:
        identity = fixture_identity(pick, section)
        place = None
        for pos in positions.get(identity, ()):
            gap = _day_gap(_pick_day(pick), _pick_day(kept[pos]))
            if gap is not None and gap <= window_days:
                place = pos
                break
        if place is None:
            positions.setdefault(identity, []).append(len(kept))
            kept.append(pick)
        else:
            kept[place] = _pick_better(kept[place], pick)
    return kept


def dedupe_history(history=None, save=True):
    """Remove duplicate prediction rows from history."""
    history = history or load_history()
    before_hw = len(history["home_win"])
    before_ou = len(history["over_under"])
    before_btts = len(history.get("btts", []))
    before_oo05 = len(history.get("oo05", []))

    history["home_win"] = dedupe_predictions_by_fixture(history["home_win"], "home_win")
    history["over_under"] = dedupe_predictions_by_fixture(history["over_under"], "over_under")
    history["btts"] = dedupe_predictions_by_fixture(history.get("btts", []), "btts")
    history["oo05"] = dedupe_predictions_by_fixture(history.get("oo05", []), "oo05")

    stats = {
        "home_win_removed": before_hw - len(history["home_win"]),
        "over_under_removed": before_ou - len(history["over_under"]),
        "btts_removed": before_btts - len(history["btts"]),
        "oo05_removed": before_oo05 - len(history["oo05"]),
        "home_win_remaining": len(history["home_win"]),
        "over_under_remaining": len(history["over_under"]),
        "btts_remaining": len(history["btts"]),
        "oo05_remaining": len(history["oo05"]),
    }

    if save:
        save_history(history)
    return history, stats

 
def add_to_manual_results_csv(date_str, home_team, away_team):
    """Add a match to manual_results.csv if it doesn't already exist."""
    csv_path = "manual_results.csv"
    existing_rows = []
    
    # Read existing CSV
    if os.path.exists(csv_path):
        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                existing_rows = list(reader)
        except Exception as e:
            logger.warning(f"Could not read existing manual_results.csv: {e}")
    
    # Check if match already exists
    match_exists = False
    for row in existing_rows:
        if (row.get("date") == date_str and
            row.get("home_team") == home_team and
            row.get("away_team") == away_team):
            match_exists = True
            break
    
    # Add if not exists
    if not match_exists:
        new_row = {
            "date": date_str,
            "home_team": home_team,
            "away_team": away_team,
            "score": ""
        }
        existing_rows.append(new_row)
        
        # Write back to CSV
        try:
            with open(csv_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=["date", "home_team", "away_team", "score"])
                writer.writeheader()
                for row in existing_rows:
                    # Ensure all fields exist
                    for field in ["date", "home_team", "away_team", "score"]:
                        if field not in row:
                            row[field] = ""
                    writer.writerow(row)
            logger.info(f"Added to manual_results.csv: {date_str} - {home_team} vs {away_team}")
        except Exception as e:
            logger.error(f"Could not write to manual_results.csv: {e}")


def load_history():
    default = {"home_win": [], "over_under": [], "btts": [], "oo05": [],
               "bb_home_win": [], "bb_q4_under": [], "stats": {}}
    if not os.path.exists(HISTORY_FILE):
        return default
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        # Never fall back to an empty history: a corrupt file (e.g. leftover
        # git conflict markers) must fail loudly, otherwise the next
        # save_history() would overwrite every settled result with nothing.
        raise RuntimeError(
            f"{HISTORY_FILE} is not valid JSON ({exc}); refusing to load so the "
            "corrupt file cannot be silently overwritten. Repair it before re-running."
        ) from exc
    for key, val in default.items():
        if key not in data:
            data[key] = val if key != "stats" else {}
    return data
 
 
def _atomic_write_json(path, data):
    # Atomic write: a crash or concurrent writer can otherwise leave a
    # truncated file, which the matching loader would then reject as corrupt.
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_history(history):
    _atomic_write_json(HISTORY_FILE, history)


def load_caution_history():
    """Separate store for the side lanes (caution + banker + elite + oo05_elite
    + under_elite).

    Kept entirely apart from prediction_history.json so these never appear in
    the picks, the win/loss stats, or the results reports. Six lists:
      - "caution"     : football blocked clubs (blacklist) — logged to review the block.
      - "banker"      : football high-probability home favourites the value rules
                        didn't qualify — logged so the banker lane can be measured alone.
      - "elite"       : football strict >=90% "Home Elite" scenario picks (home
                        dominance vs a side that loses away), measured alone.
      - "oo05_elite"  : football strict 100% "Team Score Elite" picks (home side
                        scored every recent match vs a visitor conceding away).
      - "under_elite" : football strict >=90% "Under Elite" picks (a quiet host
                        vs a solid two-way visitor), measured alone.
      - "over_elite"  : football strict >=90% "Over Elite" picks (both sides
                        high-scoring; host reverts after a blank), measured alone.
      - "btts_yes_elite" : football strict >=90% "BTTS Yes Elite" picks (both
                        sides live in both-teams-scored games), measured alone.
      - "btts_no_elite"  : football strict >=90% "BTTS No Elite" picks (a strong
                        visitor vs a quiet, low-event host), measured alone.
      - "bb_caution"  : basketball blocked clubs — logged so the basketball block
                        can be reviewed and auto-released the same way.
    """
    default = {"caution": [], "banker": [], "elite": [], "oo05_elite": [],
               "under_elite": [], "over_elite": [], "btts_yes_elite": [],
               "btts_no_elite": [], "bb_caution": []}
    if not os.path.exists(CAUTION_HISTORY_FILE):
        return default
    try:
        with open(CAUTION_HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{CAUTION_HISTORY_FILE} is not valid JSON ({exc}); refusing to load "
            "so the corrupt file cannot be silently overwritten."
        ) from exc
    for key in default:
        if not isinstance(data.get(key), list):
            data[key] = []
    return data


def save_caution_history(history):
    _atomic_write_json(CAUTION_HISTORY_FILE, history)
 
 
def record_predictions(date_str, home_win_picks=None, over_under_picks=None, btts_picks=None, oo05_picks=None):
    """Record new predictions (called after running predictors).

    - Static/integrity blocked picks are fully skipped (not tracked).
    - Statistical-only blocks (weak ROI / poor win-rate) are recorded with
      published=False so they accumulate history data for auto-unblock.
    - Everything else is recorded with published=True (visible reports).
    """
    history = load_history()
    index_hw = build_fixture_index(history["home_win"], "home_win")
    index_ou = build_fixture_index(history["over_under"], "over_under")
    index_btts = build_fixture_index(history.get("btts", []), "btts")
    index_oo05 = build_fixture_index(history.get("oo05", []), "oo05")
    added = 0
    skipped = 0

    if home_win_picks:
        for pick in home_win_picks:
            home = pick.get("home", pick.get("home_team", ""))
            away = pick.get("away", pick.get("away_team", ""))
            league = pick.get("league", "")
            if is_static_blocked_match(home, away, league, market=MARKET_HOME_WIN):
                skipped += 1
                continue
            published = not is_statistical_block_only(home, away, league, MARKET_HOME_WIN)
            entry = {
                "date": pick.get("date", date_str),
                "type": "home_win",
                "league": pick.get("league"),
                "home_team": home,
                "away_team": away,
                "confidence": pick.get("confidence", MEDIUM),
                "prob": pick.get("prob", pick.get("home_win_prob")),
                "result": "pending",
                "recorded_at": datetime.now().isoformat(),
                "published": published,
            }
            if index_has_near_duplicate(index_hw, entry, "home_win"):
                skipped += 1
                continue
            history["home_win"].append(entry)
            index_add(index_hw, entry, "home_win")
            added += 1
            add_to_manual_results_csv(entry["date"], entry["home_team"], entry["away_team"])

    if over_under_picks:
        for pick in over_under_picks:
            home = pick.get("home", pick.get("home_team", ""))
            away = pick.get("away", pick.get("away_team", ""))
            league = pick.get("league", "")
            prediction = str(pick.get("prediction", "over")).strip().lower()
            market = MARKET_OVER25 if prediction == "over" else MARKET_UNDER25
            published = not is_statistical_block_only(home, away, league, market)
            entry = {
                "date": pick.get("date", date_str),
                "type": "over_under",
                "league": pick.get("league"),
                "home_team": home,
                "away_team": away,
                "prediction": prediction,
                "prob": pick.get("prob", pick.get("over25_prob")),
                "confidence": pick.get("confidence", MEDIUM),
                "result": "pending",
                "recorded_at": datetime.now().isoformat(),
                "published": published,
            }
            if index_has_near_duplicate(index_ou, entry, "over_under"):
                skipped += 1
                continue
            history["over_under"].append(entry)
            index_add(index_ou, entry, "over_under")
            added += 1
            add_to_manual_results_csv(entry["date"], entry["home_team"], entry["away_team"])

    if btts_picks:
        for pick in btts_picks:
            home = pick.get("home", pick.get("home_team", ""))
            away = pick.get("away", pick.get("away_team", ""))
            league = pick.get("league", "")
            prediction = str(pick.get("prediction", "yes")).strip().lower()
            market = MARKET_BTTS_YES if prediction == "yes" else MARKET_BTTS_NO
            published = not is_statistical_block_only(home, away, league, market)
            entry = {
                "date": pick.get("date", date_str),
                "type": "btts",
                "league": pick.get("league"),
                "home_team": home,
                "away_team": away,
                "prediction": prediction,
                "prob": pick.get("prob"),
                "confidence": pick.get("confidence", MEDIUM),
                "result": "pending",
                "recorded_at": datetime.now().isoformat(),
                "published": published,
            }
            if index_has_near_duplicate(index_btts, entry, "btts"):
                skipped += 1
                continue
            history["btts"].append(entry)
            index_add(index_btts, entry, "btts")
            added += 1
            add_to_manual_results_csv(entry["date"], entry["home_team"], entry["away_team"])

    if oo05_picks:
        for pick in oo05_picks:
            home = pick.get("home", pick.get("home_team", ""))
            away = pick.get("away", pick.get("away_team", ""))
            league = pick.get("league", "")
            prediction = str(pick.get("prediction", MARKET_OVER05_TG)).strip().lower()
            market = _market_for_oo05_pick(pick)
            published = not is_statistical_block_only(home, away, league, market)
            entry = {
                "date": pick.get("date", date_str),
                "type": "oo05",
                "league": pick.get("league"),
                "home_team": home,
                "away_team": away,
                "prediction": prediction,
                "prob": pick.get("prob"),
                "confidence": pick.get("confidence", MEDIUM),
                "result": "pending",
                "recorded_at": datetime.now().isoformat(),
                "published": published,
            }
            if index_has_near_duplicate(index_oo05, entry, "oo05"):
                skipped += 1
                continue
            history.setdefault("oo05", []).append(entry)
            index_add(index_oo05, entry, "oo05")
            added += 1
            add_to_manual_results_csv(entry["date"], entry["home_team"], entry["away_team"])

    if added > 0:
        save_history(history)
        print(f"[OK] Recorded {added} new predictions for {date_str}")

    return {"added": added, "skipped": skipped}


def record_basketball_predictions(date_str, bb_home_win_picks=None, bb_q4_under_picks=None):
    """Record basketball predictions (Home Win and/or 4th Quarter Under).

    Mirrors record_predictions() but for the two basketball markets.  Picks
    are stored under the "bb_home_win" and "bb_q4_under" history keys.  The
    static/statistical block logic is skipped for basketball (the football
    blocklists are sport-specific); basketball picks are always published.
    """
    history = load_history()
    index_bb_hw = build_fixture_index(history.get("bb_home_win", []), "bb_home_win")
    index_bb_q4 = build_fixture_index(history.get("bb_q4_under", []), "bb_q4_under")
    added = 0
    skipped = 0

    if bb_home_win_picks:
        for pick in bb_home_win_picks:
            home = pick.get("home", pick.get("home_team", ""))
            away = pick.get("away", pick.get("away_team", ""))
            entry = {
                "date": pick.get("date", date_str),
                "type": "bb_home_win",
                "sport": "basketball",
                "league": pick.get("league"),
                "home_team": home,
                "away_team": away,
                "confidence": pick.get("confidence", MEDIUM),
                "prob": pick.get("prob"),
                "result": "pending",
                "recorded_at": datetime.now().isoformat(),
                "published": True,
            }
            if index_has_near_duplicate(index_bb_hw, entry, "bb_home_win"):
                skipped += 1
                continue
            history.setdefault("bb_home_win", []).append(entry)
            index_add(index_bb_hw, entry, "bb_home_win")
            added += 1

    if bb_q4_under_picks:
        for pick in bb_q4_under_picks:
            home = pick.get("home", pick.get("home_team", ""))
            away = pick.get("away", pick.get("away_team", ""))
            line = pick.get("line")
            entry = {
                "date": pick.get("date", date_str),
                "type": "bb_q4_under",
                "sport": "basketball",
                "league": pick.get("league"),
                "home_team": home,
                "away_team": away,
                "prediction": "under",
                "line": line,
                "confidence": pick.get("confidence", MEDIUM),
                "prob": pick.get("prob"),
                "result": "pending",
                "recorded_at": datetime.now().isoformat(),
                "published": True,
            }
            if index_has_near_duplicate(index_bb_q4, entry, "bb_q4_under"):
                skipped += 1
                continue
            history.setdefault("bb_q4_under", []).append(entry)
            index_add(index_bb_q4, entry, "bb_q4_under")
            added += 1

    if added > 0:
        save_history(history)
        print(f"[OK] Recorded {added} new basketball predictions for {date_str}")

    return {"added": added, "skipped": skipped}


def settle_basketball_predictions(dry_run=False):
    """Settle pending basketball picks from the local results store.

    No football results source covers hoops, but the final scores (and quarter
    splits) already sit in basketball_results.db, accumulated daily by the
    basketball engines, so settlement is fully offline.  Home Win is decided by
    the final score; Q4 Under by the combined 4th-quarter total -- and a
    fixture whose stored quarters are really two halves is left pending rather
    than settled from a bogus Q4 number (see basketball_data.q4_total_if_valid).

    Returns {"settled", "pending", "skipped_q4"}.
    """
    history = load_history()
    pending_hw = [p for p in history.get("bb_home_win", [])
                  if p.get("result") == "pending"]
    pending_q4 = [p for p in history.get("bb_q4_under", [])
                  if p.get("result") == "pending"]
    if not pending_hw and not pending_q4:
        return {"settled": 0, "pending": 0, "skipped_q4": 0}

    import basketball_data as bbdata

    today = datetime.now().strftime("%Y-%m-%d")
    # A 1-day window left late-tip-off and postponed fixtures pending forever;
    # widen it to match the football settlement window (config).
    try:
        from config import BB_SETTLEMENT_MATCH_WINDOW_DAYS as _bb_window
    except Exception:
        _bb_window = 3
    settled = 0
    skipped_q4 = 0
    conn = bbdata.open_results_db()
    try:
        for pick in pending_hw:
            date_str = str(pick.get("date", ""))[:10]
            if not date_str or date_str > today:
                continue
            game = bbdata.find_result(conn, date_str, pick.get("home_team"),
                                      pick.get("away_team"), window=_bb_window)
            if not game or game["home_score"] is None or game["away_score"] is None:
                continue
            hs, as_ = game["home_score"], game["away_score"]
            result = "win" if hs > as_ else ("loss" if hs < as_ else "push")
            if not dry_run:
                pick["result"] = result
                pick["final_score"] = f"{hs}-{as_}"
                pick["result_source"] = "basketball_results.db"
                pick["updated_at"] = datetime.now().isoformat()
            # A published basketball home-win pick that fails means a club we
            # judged should win at home did not: block it, and let the review
            # release it again once it re-proves itself (>=55% over >=3 settled).
            if (result == "loss" and not dry_run and pick.get("published")
                    and str(pick.get("confidence", "")).lower() in ("perfect", "qualified")):
                if block_basketball_home_win_team(
                        pick.get("home_team"),
                        reason=f"lost {hs}-{as_} vs {pick.get('away_team')}",
                        blocked_on=date_str):
                    print(f"[BLOCK] bb home-win loss -> auto-blocked {pick.get('home_team')}")
            settled += 1

        for pick in pending_q4:
            date_str = str(pick.get("date", ""))[:10]
            if not date_str or date_str > today:
                continue
            game = bbdata.find_result(conn, date_str, pick.get("home_team"),
                                      pick.get("away_team"), window=_bb_window)
            if not game:
                continue
            q4_total = bbdata.q4_total_if_valid(game)
            if q4_total is None:
                skipped_q4 += 1
                continue
            try:
                line = float(pick.get("line"))
            except (TypeError, ValueError):
                continue
            if q4_total < line:
                result = "win"
            elif q4_total > line:
                result = "loss"
            else:
                result = "push"
            if not dry_run:
                pick["result"] = result
                pick["q4_total"] = q4_total
                pick["final_score"] = f"{game['home_score']}-{game['away_score']}"
                pick["result_source"] = "basketball_results.db"
                pick["updated_at"] = datetime.now().isoformat()
            settled += 1
    finally:
        conn.close()

    if settled and not dry_run:
        save_history(history)
    print(f"[OK] Basketball picks settled: {settled} "
          f"(pending checked: {len(pending_hw) + len(pending_q4)})")
    return {"settled": settled, "pending": len(pending_hw) + len(pending_q4),
            "skipped_q4": skipped_q4}


def settle_basketball_caution_predictions(dry_run=False):
    """Settle pending basketball blocked-club picks (bb_caution) from the local store.

    Mirrors settle_basketball_predictions but for the blocked-club lane so the
    basketball block can be reviewed like the football one. Results land only in
    caution_history.json (never in prediction_history.json).
    """
    history = load_caution_history()
    pending = [p for p in history.get("bb_caution", [])
               if p.get("result") == "pending"]
    if not pending:
        return {"settled": 0, "pending": 0}

    import basketball_data as bbdata

    today = datetime.now().strftime("%Y-%m-%d")
    settled = 0
    conn = bbdata.open_results_db()
    try:
        for pick in pending:
            date_str = str(pick.get("date", ""))[:10]
            if not date_str or date_str > today:
                continue
            game = bbdata.find_result(conn, date_str, pick.get("home_team"),
                                      pick.get("away_team"))
            if not game or game["home_score"] is None or game["away_score"] is None:
                continue
            hs, as_ = game["home_score"], game["away_score"]
            result = "win" if hs > as_ else ("loss" if hs < as_ else "push")
            if not dry_run:
                pick["result"] = result
                pick["final_score"] = f"{hs}-{as_}"
                pick["result_source"] = "basketball_results.db"
                pick["updated_at"] = datetime.now().isoformat()
            settled += 1
    finally:
        conn.close()

    if settled and not dry_run:
        save_caution_history(history)
    print(f"[OK] BB caution picks settled: {settled} (pending checked: {len(pending)})")
    return {"settled": settled, "pending": len(pending)}


def record_caution_predictions(date_str, picks, kind="caution"):
    """Record a side lane (caution/banker/elite/oo05_elite/under_elite/over_elite/
    btts_yes_elite/btts_no_elite) in a SEPARATE file.

    These fixtures are never published as normal value picks, so they must not
    touch prediction_history.json or the stats. ``kind`` selects the list:
    "caution" (football blocked clubs), "banker" (football high-probability
    home favourites the rules didn't qualify), "elite" (football strict >=90%
    home-dominance scenario), "oo05_elite" (football strict 100% team-to-score
    scenario), "under_elite" (football strict >=90% Under-2.5 scenario),
    "over_elite" (football strict >=90% Over-2.5 scenario), "btts_yes_elite"
    (football strict >=90% BTTS-Yes scenario), "btts_no_elite" (football strict
    >=90% BTTS-No scenario), or "bb_caution" (basketball blocked clubs).
    Deduped on (date, home, away, prediction) — the prediction is part of the
    key so a fixture that qualifies on BOTH sides of the team-to-score lane
    (home and away) keeps two distinct entries.
    """
    picks = list(picks or [])
    if not picks:
        return {"added": 0, "skipped": 0}

    history = load_caution_history()
    bucket = history.setdefault(kind, [])
    type_label = {
        "caution": "home_win_caution",
        "banker": "home_win_banker",
        "elite": "home_win_elite",
        "oo05_elite": "oo05_elite",
        "under_elite": "under_elite",
        "over_elite": "over_elite",
        "btts_yes_elite": "btts_yes_elite",
        "btts_no_elite": "btts_no_elite",
        "bb_caution": "basketball_home_win_caution",
    }.get(kind, kind)
    existing = {
        (p.get("date"), p.get("home_team"), p.get("away_team"), p.get("prediction"))
        for p in bucket
    }
    added = skipped = 0
    for pick in picks:
        home = pick.get("home", pick.get("home_team", ""))
        away = pick.get("away", pick.get("away_team", ""))
        entry = {
            "date": pick.get("date", date_str),
            "type": type_label,
            "league": pick.get("league"),
            "home_team": home,
            "away_team": away,
            "confidence": pick.get("confidence", MEDIUM),
            "prob": pick.get("prob"),
            "prediction": pick.get("prediction"),
            "result": "pending",
            "recorded_at": datetime.now().isoformat(),
        }
        key = (entry["date"], home, away, entry.get("prediction"))
        if not (home and away) or key in existing:
            skipped += 1
            continue
        bucket.append(entry)
        existing.add(key)
        added += 1

    if added:
        save_caution_history(history)
        print(f"[OK] Recorded {added} {kind} pick(s) for {date_str}")
    return {"added": added, "skipped": skipped}


def settle_caution_predictions(dry_run=False, kind=None):
    """Settle pending side-lane picks (caution/banker/elite/oo05_elite/under_elite/
    over_elite/btts_yes_elite/btts_no_elite) against real results.

    Reuses the tracker's own score sources (lazy import keeps this out of the
    fetch_results <-> prediction_tracker import cycle). Most lanes settle on the
    Home Win rule; the "oo05_elite" lane settles on the team-to-score rule
    (did the backed home side score?), "under_elite"/"over_elite" on the
    Over/Under rule (did the match stay under/over 2.5?), and the BTTS elite
    lanes on the BTTS rule. ``kind`` limits to one list; the default settles
    them all. Results land only in caution_history.json.
    """
    history = load_caution_history()
    kinds = [kind] if kind else [
        "caution", "banker", "elite", "oo05_elite", "under_elite",
        "over_elite", "btts_yes_elite", "btts_no_elite",
    ]
    pending = [
        (k, p) for k in kinds for p in history.get(k, [])
        if p.get("result") == "pending"
    ]
    if not pending:
        return {"settled": 0, "pending": 0}

    from fetch_results import (
        fetch_match_results, find_matching_result,
        determine_home_win_result, determine_oo05_result,
        determine_over_under_result, determine_btts_result,
    )

    today = datetime.now().strftime("%Y-%m-%d")
    dates = sorted({
        str(p.get("date", ""))[:10] for _, p in pending
        if str(p.get("date", ""))[:10] and str(p.get("date", ""))[:10] <= today
    })

    settled = 0
    for date_str in dates:
        results = fetch_match_results(date_str)
        if not results:
            continue
        for lane, pick in pending:
            if pick.get("result") != "pending" or str(pick.get("date", ""))[:10] != date_str:
                continue
            match = find_matching_result(pick, results)
            if not match:
                continue
            if lane == "oo05_elite":
                result = determine_oo05_result(pick, [match])
            elif lane in ("under_elite", "over_elite"):
                result = determine_over_under_result(pick, [match])
            elif lane in ("btts_yes_elite", "btts_no_elite"):
                result = determine_btts_result(pick, [match])
            else:
                result = determine_home_win_result(pick, [match])
            if not result:
                continue
            if not dry_run:
                pick["result"] = result
                pick["final_score"] = match.get("score")
                pick["result_source"] = match.get("source")
                pick["updated_at"] = datetime.now().isoformat()
            settled += 1

    if settled and not dry_run:
        save_caution_history(history)
    print(f"[OK] Side-lane picks settled: {settled} (pending checked: {len(pending)})")
    return {"settled": settled, "pending": len(pending)}
 
 
def update_result(date_str, home_team, away_team, result, prediction_type="over_under"): 
    """Manually update result after match ends: 'win', 'loss', 'push'""" 
    history = load_history() 
    updated = 0 
 
    if prediction_type == "over_under":
        picks = history["over_under"]
    elif prediction_type == "btts":
        picks = history.get("btts", [])
    elif prediction_type == "oo05" or prediction_type == "over05_tg":
        picks = history.get("oo05", [])
    else:
        picks = history["home_win"] 
 
    for pick in picks: 
        pick_home = pick.get("home_team", pick.get("home"))
        pick_away = pick.get("away_team", pick.get("away"))
        if (pick.get("date") == date_str and 
            pick_home == home_team and 
            pick_away == away_team): 
            pick["result"] = result 
            pick["updated_at"] = datetime.now().isoformat() 
            updated += 1 
 
    if updated > 0: 
        save_history(history) 
        print(f"[OK] Updated {updated} match result(s) to '{result}'") 
    else: 
        print("[WARN] No matching prediction found to update.") 
 
    return updated 
 
 
def get_performance_summary(days=30): 
    """Return performance stats""" 
    history = load_history() 
    cutoff = datetime.now() - timedelta(days=days) 
    
    stats = {"home_win": {}, "over_under": {}, "btts": {}, "oo05": {}}

    for ptype in ["home_win", "over_under", "btts", "oo05"]:
        picks = history.get(ptype, [])
        wins = losses = pushes = pending = 0 
        recent = [p for p in picks if datetime.fromisoformat(p["date"]) >= cutoff] 
 
        for p in recent: 
            res = resolve_pick_result(p)
            if res == "win": 
                wins += 1 
            elif res == "loss": 
                losses += 1 
            elif res == "push": 
                pushes += 1 
            elif count_report_pending(p):
                pending += 1 
 
        total_decided = wins + losses + pushes 
        win_rate = (wins / total_decided * 100) if total_decided > 0 else 0 
 
        stats[ptype] = { 
            "total": len(recent), 
            "wins": wins, 
            "losses": losses, 
            "pushes": pushes, 
            "pending": pending, 
            "win_rate": round(win_rate, 1), 
            "roi_estimate": round((wins * 0.9 - losses) / max(1, (wins+losses)), 2) 
        } 
 
    return stats 
 
 
def print_summary(): 
    stats = get_performance_summary(days=30) 
    print("\n📊 PERFORMANCE SUMMARY (Last 30 Days)") 
    print("=" * 50) 
    for ptype, s in stats.items(): 
        print(f"\n{ptype.upper().replace('_', ' ')}:") 
        print(f"  Total: {s['total']} | Win Rate: {s['win_rate']}%") 
        print(f"  Wins: {s['wins']} | Losses: {s['losses']} | Pending: {s['pending']}") 
 
 
CALIBRATION_TIER_ORDER = ("perfect", "qualified", "close", "unknown")
CALIBRATION_MIN_SAMPLE = 30

# Drift guardrail: a label whose recent hit rate has slumped this far below its
# long-run rate is flagged so label inflation is caught without a manual recheck.
CALIBRATION_DRIFT_WINDOW_DAYS = 30
CALIBRATION_DRIFT_MIN_RECENT = 20
CALIBRATION_DRIFT_TOLERANCE_PP = 8.0


def get_tier_calibration(since=None):
    """Empirical hit rate for every (market, confidence-tier).

    The board labels picks Premium / Solid / Watchlist; this measures how those
    labels have actually performed, so an inflated label can be spotted instead
    of trusted.  ``since`` (a date) restricts to fixtures on/after that day;
    None means all history.  Returns ``{market: {tier: {"win","loss","push"}}}``.
    """
    history = load_history()
    calib = {}
    for market in ("home_win", "over_under", "btts", "oo05"):
        per_tier = {}
        for pick in history.get(market, []):
            result = resolve_pick_result(pick)
            if result not in SETTLED_RESULTS:
                continue
            if since is not None:
                pick_date = _pick_date_obj(pick)
                if pick_date is None or pick_date < since:
                    continue
            tier = str(pick.get("confidence") or "unknown").strip().lower()
            bucket = per_tier.setdefault(tier, {"win": 0, "loss": 0, "push": 0})
            bucket[result] += 1
        calib[market] = per_tier
    return calib


def _calib_hit_rate(bucket):
    """(hit%, decided_count) for one calibration bucket, or (None, 0)."""
    if not bucket:
        return None, 0
    decided = bucket["win"] + bucket["loss"]
    if not decided:
        return None, 0
    return 100.0 * bucket["win"] / decided, decided


def detect_calibration_drift():
    """Flag (market, tier) labels whose recent hit rate fell below their long-run rate.

    Compares the last CALIBRATION_DRIFT_WINDOW_DAYS against all-time for each
    confidence label.  A drop of at least CALIBRATION_DRIFT_TOLERANCE_PP points
    with enough recent settles is reported so a degrading label surfaces itself
    instead of needing a manual calibration pass.
    """
    all_time = get_tier_calibration()
    since = datetime.now().date() - timedelta(days=CALIBRATION_DRIFT_WINDOW_DAYS)
    recent = get_tier_calibration(since=since)
    warnings = []
    for market in ("home_win", "over_under", "btts", "oo05"):
        for tier in ("perfect", "qualified", "close"):
            all_hit, all_n = _calib_hit_rate(all_time.get(market, {}).get(tier))
            rec_hit, rec_n = _calib_hit_rate(recent.get(market, {}).get(tier))
            if all_hit is None or rec_hit is None:
                continue
            if all_n < CALIBRATION_MIN_SAMPLE or rec_n < CALIBRATION_DRIFT_MIN_RECENT:
                continue
            drop = all_hit - rec_hit
            if drop >= CALIBRATION_DRIFT_TOLERANCE_PP:
                warnings.append(
                    f"{market} {tier}: last {CALIBRATION_DRIFT_WINDOW_DAYS}d "
                    f"{rec_hit:.1f}% (n={rec_n}) vs all-time {all_hit:.1f}% "
                    f"(n={all_n}) -> {drop:.1f}pp below, review the label"
                )
    return warnings


def print_calibration():
    """Print the honest, all-time hit rate behind each market/confidence label."""
    calib = get_tier_calibration()
    print("\n\U0001F3AF CONFIDENCE CALIBRATION (all time, settled picks)")
    print("=" * 54)
    print(f"{'market':12s} {'tier':10s} {'decided':>8s} {'win%':>7s}")

    totals = {tier: {"win": 0, "loss": 0} for tier in CALIBRATION_TIER_ORDER}
    for market in ("home_win", "over_under", "btts", "oo05"):
        for tier in CALIBRATION_TIER_ORDER:
            bucket = calib.get(market, {}).get(tier)
            if not bucket:
                continue
            decided = bucket["win"] + bucket["loss"]
            hit = (100.0 * bucket["win"] / decided) if decided else 0.0
            flag = "" if decided >= CALIBRATION_MIN_SAMPLE else "  (low sample)"
            print(f"{market:12s} {tier:10s} {decided:8d} {hit:6.1f}%{flag}")
            totals[tier]["win"] += bucket["win"]
            totals[tier]["loss"] += bucket["loss"]

    print("-" * 54)
    for tier in CALIBRATION_TIER_ORDER:
        decided = totals[tier]["win"] + totals[tier]["loss"]
        if not decided:
            continue
        hit = 100.0 * totals[tier]["win"] / decided
        print(f"{'ALL':12s} {tier:10s} {decided:8d} {hit:6.1f}%")

    drift = detect_calibration_drift()
    if drift:
        print("\n\U000026A0\U0000FE0F LABEL DRIFT (\u2265"
              f"{CALIBRATION_DRIFT_TOLERANCE_PP:.0f}pp drop, last "
              f"{CALIBRATION_DRIFT_WINDOW_DAYS}d vs all-time)")
        for line in drift:
            print(f"  - {line}")
    else:
        print(f"\n\u2705 No label drift (\u2264{CALIBRATION_DRIFT_TOLERANCE_PP:.0f}pp) "
              f"in the last {CALIBRATION_DRIFT_WINDOW_DAYS} days.")


def get_pending_predictions(days_old=None, due_only=True):
    """Get pending predictions (no result recorded yet).

    due_only: when True, skip today and future fixtures (only overdue past dates).
    """
    history = load_history()
    pending = []
    today = datetime.now().date()

    for p_type in ["home_win", "over_under", "btts", "oo05",
                   "bb_home_win", "bb_q4_under"]:
        section = history.get(p_type, [])
        for idx, pick in enumerate(section):
            if pick["result"] != "pending":
                continue
            date_str = pick["date"][:10]
            try:
                pick_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            except ValueError:
                continue
            if due_only and pick_date >= today:
                continue
            pick = dict(pick)
            pick["type"] = p_type
            pick["index"] = idx
            if days_old:
                if (datetime.now() - datetime.combine(pick_date, datetime.min.time())).days <= days_old:
                    pending.append(pick)
            else:
                pending.append(pick)

    return pending


def pick_is_due(pick):
    """True when the fixture date is today or earlier (eligible for settlement)."""
    try:
        pick_date = datetime.strptime(pick["date"][:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    return pick_date <= datetime.now().date()


PENDING_HIDE_AFTER_DAYS = 3


def _pick_date_obj(pick):
    try:
        return datetime.strptime(pick.get("date", "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def pick_is_overdue(pick):
    """True when the fixture date is before today (should have a final score)."""
    pick_date = _pick_date_obj(pick)
    if pick_date is None:
        return False
    return pick_date < datetime.now().date()


def _pick_days_old(pick):
    pick_date = _pick_date_obj(pick)
    if pick_date is None:
        return None
    return (datetime.now().date() - pick_date).days


def pick_is_stale_pending(pick, days=PENDING_HIDE_AFTER_DAYS):
    """True when a pending pick is older than N days (hide from reports)."""
    if pick.get("result") != "pending":
        return False
    age = _pick_days_old(pick)
    if age is None:
        return False
    return age > days


def count_report_pending(pick):
    """Pending for performance reports: unsettled past fixtures, excluding stale ones."""
    if pick.get("result") != "pending":
        return False
    if not pick_is_overdue(pick):
        return False
    return not pick_is_stale_pending(pick)


def format_yesterday_line(pick, market_label, compact=False):
    """Summary line for daily prediction reports."""
    if compact:
        result = resolve_pick_result(pick)
        if result in SETTLED_RESULTS:
            return format_compact_result_line(pick, market_label)
        if pick.get("result") == "pending" and pick_is_overdue(pick) and not pick_is_stale_pending(pick):
            home = pick.get("home_team", pick.get("home"))
            away = pick.get("away_team", pick.get("away"))
            short = market_short_label(market_label)
            return f"⏳ {home} vs {away} · {short}"
        return None

    home = pick.get("home_team", pick.get("home"))
    away = pick.get("away_team", pick.get("away"))
    pick_date = str(pick.get("date", ""))[:10]
    result = resolve_pick_result(pick)
    score = pick.get("final_score", "")

    if result in SETTLED_RESULTS:
        line = f"{home} vs {away}"
        if pick_date:
            line += f" · {pick_date}"
        line += f" · {market_label} · {format_result_badge(result)}"
        if score:
            line += f" ({score})"
        return line
    if pick.get("result") == "pending" and pick_is_overdue(pick) and not pick_is_stale_pending(pick):
        line = f"{home} vs {away}"
        if pick_date:
            line += f" · {pick_date}"
        line += f" · {market_label} · Pending"
        return line
    return None


def format_pick_result_lines(pick, market_label, compact=False):
    """Detailed result lines for one pick (matches selected-results style)."""
    if compact:
        result = resolve_pick_result(pick)
        if result in SETTLED_RESULTS and pick.get("final_score"):
            return [format_compact_result_line(pick, market_label)]
        if pick.get("result") == "pending" and pick_is_overdue(pick) and not pick_is_stale_pending(pick):
            home = pick.get("home_team", pick.get("home"))
            away = pick.get("away_team", pick.get("away"))
            short = market_short_label(market_label)
            return [f"⏳ {home} vs {away} · {short}"]
        return []

    home = pick.get("home_team", pick.get("home"))
    away = pick.get("away_team", pick.get("away"))
    result = resolve_pick_result(pick)
    score = pick.get("final_score", "")

    if result in SETTLED_RESULTS and score:
        tag = format_result_tag(result)
        lines = [
            f"[{tag}] {home} vs {away}",
            f"   {market_label} — {format_result_badge(result)} ({score})",
        ]
        safer = format_safer_result_line(market_label, score, pick)
        if safer:
            lines.append(safer)
        lines.append("")
        return lines

    if pick.get("result") == "pending" and pick_is_overdue(pick) and not pick_is_stale_pending(pick):
        return [f"[PENDING] {home} vs {away} · {market_label}", ""]

    return []


def get_yesterday_results(prediction_type=None, detailed=False, compact=False):
    """Get yesterday's results for daily reports.

    Statistically blocked fixtures are still included here so past results stay visible.
    """
    history = load_history()
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    results = []
    summary = {"wins": 0, "losses": 0, "pushes": 0, "pending": 0}

    def report_hw_key(pick):
        return (
            pick.get("date", "")[:10],
            pick.get("home_team", pick.get("home")),
            pick.get("away_team", pick.get("away")),
            "home_win",
        )

    def report_ou_key(pick):
        return (
            pick.get("date", "")[:10],
            pick.get("home_team", pick.get("home")),
            pick.get("away_team", pick.get("away")),
            str(pick.get("prediction", "over")).lower(),
        )

    def tally(result):
        if result == "win":
            summary["wins"] += 1
        elif result == "loss":
            summary["losses"] += 1
        elif result == "push":
            summary["pushes"] += 1

    def append_pick(pick, market_label):
        result = resolve_pick_result(pick)
        if result in SETTLED_RESULTS:
            tally(result)
        elif pick.get("result") == "pending" and pick_is_overdue(pick) and not pick_is_stale_pending(pick):
            summary["pending"] += 1
        else:
            return

        if detailed and not compact:
            results.extend(format_pick_result_lines(pick, market_label))
        else:
            line = format_yesterday_line(pick, market_label, compact=compact)
            if line:
                results.append(line)

    if prediction_type in (None, "home_win"):
        yesterday_hw = [
            pick for pick in history["home_win"]
            if pick.get("date", "")[:10] == yesterday
        ]
        for pick in dedupe_predictions(yesterday_hw, report_hw_key):
            append_pick(pick, "Home Win" if detailed else "HOME WIN")

    if prediction_type in (None, "over_under"):
        yesterday_ou = [
            pick for pick in history["over_under"]
            if pick.get("date", "")[:10] == yesterday
        ]
        for pick in dedupe_predictions(yesterday_ou, report_ou_key):
            market = ou_side_label(pick)
            if not detailed:
                market = market.upper()
            append_pick(pick, market)

    if prediction_type in (None, "btts"):
        yesterday_btts = [
            pick for pick in history.get("btts", [])
            if pick.get("date", "")[:10] == yesterday
        ]

        def report_btts_key(pick):
            return (
                pick.get("date", "")[:10],
                pick.get("home_team", pick.get("home")),
                pick.get("away_team", pick.get("away")),
                str(pick.get("prediction", "yes")).lower(),
            )

        for pick in dedupe_predictions(yesterday_btts, report_btts_key):
            market = btts_side_label(pick)
            if not detailed:
                market = market.upper()
            append_pick(pick, market)

    if prediction_type in (None, "oo05", "over05_tg"):
        yesterday_oo05 = [
            pick for pick in history.get("oo05", [])
            if pick.get("date", "")[:10] == yesterday
        ]

        def report_oo05_key(pick):
            return (
                pick.get("date", "")[:10],
                pick.get("home_team", pick.get("home")),
                pick.get("away_team", pick.get("away")),
                str(pick.get("prediction", "over05_tg")).lower(),
            )

        for pick in dedupe_predictions(yesterday_oo05, report_oo05_key):
            market = "Over 0.5 Team Goal" if detailed else "OVER 0.5 TEAM GOAL"
            append_pick(pick, market)

    while results and results[-1] == "":
        results.pop()

    return yesterday, results, summary


# --- Per-market-side results for the VIP board ------------------------------
# The VIP board lists picks split by market and then by side (Over vs Under,
# BTTS Yes vs No, home-to-score vs away-to-score), so its results block reports
# the same split: one row per side, never a blended market total.

# Basketball Q4-under picks are published one row per line (config.BB_Q4_LINES)
# and reported the same way, so the labels are derived from that list rather
# than spelled out here -- a line added in config used to crash the results
# block on the next run (e.g. the 51 line, back on 2026-12-31).
BB_Q4_LINE_LABELS = tuple(
    f"BB Q4 Under {int(float(line))}" for line in sorted(BB_Q4_LINES)
)

VIP_RESULT_GROUPS = (
    "Over 2.5",
    "Under 2.5",
    "BTTS Yes",
    "BTTS No",
    "Home Win",
    "Home to Score",
    "Away to Score",
    "BB Home Win",
) + BB_Q4_LINE_LABELS

# Confidence tiers, strongest first, mirroring the VIP board's tip grouping.
VIP_RESULT_TIERS = ("Premium", "Solid", "Watchlist")

# Stored pick confidences are engine-specific (perfect/qualified/close) while
# a few engines write HIGH/MEDIUM/LOW; both collapse onto the three VIP tiers.
_TIER_BY_CONFIDENCE = {
    "perfect": "Premium", "premium": "Premium", "high": "Premium",
    "qualified": "Solid", "solid": "Solid", "medium": "Solid",
    "close": "Watchlist", "watchlist": "Watchlist", "low": "Watchlist",
}


def tier_for_confidence(confidence):
    """Normalise a stored pick confidence to its VIP tier name."""
    return _TIER_BY_CONFIDENCE.get(str(confidence or "").strip().lower(), "Solid")


def ou_side_label(pick):
    """'Over 2.5' or 'Under 2.5' for an over/under pick."""
    value = str(pick.get("prediction", "over")).lower()
    return "Over 2.5" if value in ("over", "over 2.5") else "Under 2.5"


def btts_side_label(pick):
    """'BTTS Yes' or 'BTTS No' for a BTTS pick."""
    value = str(pick.get("prediction", "yes")).lower()
    return "BTTS Yes" if value in ("yes", "btts_yes") else "BTTS No"


def oo05_side_label(pick):
    """'Home to Score' or 'Away to Score' for an over-0.5-team-goal pick."""
    value = str(pick.get("prediction", "")).lower()
    return "Away to Score" if "away" in value else "Home to Score"


def bb_q4_side_label(pick):
    """'BB Q4 Under 40' / 'BB Q4 Under 43' / 'BB Q4 Under 51' for a Q4 pick.

    Each line is tracked (and reported) separately, mirroring how the engine
    publishes one row per line (see config.BB_Q4_LINES).
    """
    try:
        line = int(float(pick.get("line")))
    except (TypeError, ValueError):
        return "BB Q4 Under"
    return f"BB Q4 Under {line}"


def get_yesterday_market_breakdown():
    """Yesterday's record per market side and confidence tier, for the VIP board.

    Uses the same date window, dedupe keys and overdue/stale rules as
    get_yesterday_results() so the free-channel block and the VIP block can
    never disagree.  Returns ``(yesterday_date, rows)``; each row is a dict
    with ``label`` (the market side), ``tier`` (Premium/Solid/Watchlist),
    ``wins``/``losses``/``pushes``/``pending`` and ``win_rate``.  Rows are
    ordered by side, then tier (strongest first) so the caller can group them
    by side with a simple scan.  Buckets with no activity are omitted, and
    ``win_rate`` is None (rendered as a dash) when nothing was decided so
    pushes never inflate the percentage.
    """
    history = load_history()
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    buckets = {}

    def tally(pick, label):
        key = (label, tier_for_confidence(pick.get("confidence")))
        bucket = buckets.setdefault(key, {
            "label": label, "tier": key[1],
            "wins": 0, "losses": 0, "pushes": 0, "pending": 0,
        })
        result = resolve_pick_result(pick)
        if result in SETTLED_RESULTS:
            if result == "win":
                bucket["wins"] += 1
            elif result == "loss":
                bucket["losses"] += 1
            else:
                bucket["pushes"] += 1
        elif (pick.get("result") == "pending" and pick_is_overdue(pick)
              and not pick_is_stale_pending(pick)):
            bucket["pending"] += 1

    def tally_section(section, key_fn, label_fn):
        picks = [
            pick for pick in history.get(section, [])
            if str(pick.get("date", ""))[:10] == yesterday
        ]
        for pick in dedupe_predictions(picks, key_fn):
            tally(pick, label_fn(pick))

    tally_section("over_under", over_under_key, ou_side_label)
    tally_section("btts", btts_key, btts_side_label)
    tally_section("home_win", home_win_key, lambda pick: "Home Win")
    tally_section("oo05", oo05_key, oo05_side_label)
    tally_section("bb_home_win", bb_home_win_key, lambda pick: "BB Home Win")
    tally_section("bb_q4_under", bb_q4_under_key, bb_q4_side_label)

    rows = []
    for label in VIP_RESULT_GROUPS:
        for tier in VIP_RESULT_TIERS:
            bucket = buckets.get((label, tier))
            if not bucket:
                continue
            if not any(bucket[k] for k in ("wins", "losses", "pushes", "pending")):
                continue
            decided = bucket["wins"] + bucket["losses"]
            row = dict(bucket)
            row["win_rate"] = (100.0 * bucket["wins"] / decided) if decided else None
            rows.append(row)
    return yesterday, rows


# Market side (VIP_RESULT_GROUPS label) -> market key, so a results row can ask
# whether its league is auto-blocked on the market that produced the pick.
_LABEL_TO_MARKET = {
    "Over 2.5": MARKET_OVER25,
    "Under 2.5": MARKET_UNDER25,
    "BTTS Yes": MARKET_BTTS_YES,
    "BTTS No": MARKET_BTTS_NO,
    "Home Win": MARKET_HOME_WIN,
    "Home to Score": MARKET_OVER05_TG,
    "Away to Score": MARKET_OVER05_TG,
    "BB Home Win": MARKET_BB_HOME_WIN,
    **{label: MARKET_BB_Q4_UNDER for label in BB_Q4_LINE_LABELS},
}


def get_yesterday_pick_results():
    """Yesterday's individual picks with their final score, for the VIP board.

    Companion to get_yesterday_market_breakdown(): the same date window,
    dedupe keys and overdue/stale rules, but one row per pick instead of one
    row per market side, so the VIP board can show the actual results under
    its summary table.  Rows are grouped by VIP_RESULT_GROUPS so the detail
    lines up with the summary above it.  Each row is a dict with ``label``
    (the market side), ``match``, ``league``, ``flag`` (True when the league
    keeps failing and is auto-blocked on that market), ``result`` and
    ``score``.
    """
    history = load_history()
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    by_label = {label: [] for label in VIP_RESULT_GROUPS}

    def add(pick, label):
        if label not in by_label:
            # A side the board does not report (e.g. a Q4 pick stored without a
            # line): drop the row instead of failing the whole results block.
            logger.warning("Skipping unreported result label: %s", label)
            return
        result = resolve_pick_result(pick)
        home = pick.get("home_team", pick.get("home"))
        away = pick.get("away_team", pick.get("away"))
        league = pick.get("league", "") or ""
        # Flag leagues that keep failing on this market (auto-blocked), so the
        # results table can point at the leagues that keep costing us.
        market = _LABEL_TO_MARKET.get(label)
        flag = bool(market and is_statistical_block_only(home, away, league, market))
        base = {
            "label": label,
            "match": f"{home} vs {away}",
            "league": league,
            "flag": flag,
        }
        if result in SETTLED_RESULTS:
            by_label[label].append({
                **base,
                "result": result,
                "score": str(pick.get("final_score") or "-"),
            })
        elif (pick.get("result") == "pending" and pick_is_overdue(pick)
              and not pick_is_stale_pending(pick)):
            by_label[label].append({
                **base,
                "result": "pending",
                "score": "-",
            })

    def collect(section, key_fn, label_fn):
        picks = [
            pick for pick in history.get(section, [])
            if str(pick.get("date", ""))[:10] == yesterday
        ]
        for pick in dedupe_predictions(picks, key_fn):
            add(pick, label_fn(pick))

    collect("over_under", over_under_key, ou_side_label)
    collect("btts", btts_key, btts_side_label)
    collect("home_win", home_win_key, lambda pick: "Home Win")
    collect("oo05", oo05_key, oo05_side_label)
    collect("bb_home_win", bb_home_win_key, lambda pick: "BB Home Win")
    collect("bb_q4_under", bb_q4_under_key, bb_q4_side_label)

    rows = []
    for label in VIP_RESULT_GROUPS:
        rows.extend(by_label[label])
    return yesterday, rows


def append_yesterday_section(lines, prediction_type, detailed=False):
    """Add a spaced yesterday block before today's picks."""
    yesterday_date, yesterday_results, yesterday_summary = get_yesterday_results(
        prediction_type, detailed=detailed
    )
    if not yesterday_results:
        return

    lines.append("📌 YESTERDAY")
    lines.append(f"Date: {yesterday_date}")
    lines.append("")
    header = format_yesterday_header(yesterday_summary)
    if header:
        lines.append(f"  {header}")
        lines.append("")

    if detailed:
        for line in yesterday_results:
            lines.append(line)
    else:
        max_lines = 8
        for line in yesterday_results[:max_lines]:
            lines.append(f"  {line}")
        remaining = len(yesterday_results) - max_lines
        if remaining > 0:
            lines.append(f"  ...and {remaining} more")

    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("📅 TODAY")
    lines.append("")


def format_yesterday_header(summary): 
    """Build a one-line record summary for daily reports.""" 
    settled = summary["wins"] + summary["losses"] + summary["pushes"] 
    if settled: 
        line = f"📊 Record: {summary['wins']}W-{summary['losses']}L-{summary['pushes']}P" 
        if summary["pending"]: 
            line += f" ({summary['pending']} pending)" 
        return line 
    if summary["pending"]: 
        return f"⏳ Pending: {summary['pending']}" 
    return None


def parse_final_score(score_str):
    """Parse a score string like '2-1' into (home_goals, away_goals) or None."""
    if not score_str or "-" not in str(score_str):
        return None
    try:
        home, away = map(int, str(score_str).split("-", 1))
        return home, away
    except ValueError:
        return None


def resolve_pick_result(pick):
    """Normalize stored results. Home-win draws are losses, not pushes."""
    result = pick.get("result")
    if result == "push":
        parsed = parse_final_score(pick.get("final_score"))
        if parsed and parsed[0] == parsed[1]:
            return "loss"
    return result


def compute_safer_result(market, score_str):
    """
    Derive safer-market result from a final score.
    market: 'double_chance', 'over_1_5', or 'under_3_5'
    Returns 'win', 'loss', or None if score is unavailable.
    """
    parsed = parse_final_score(score_str)
    if parsed is None:
        return None
    home, away = parsed
    total = home + away
    if market == "double_chance":
        return "win" if home >= away else "loss"
    if market == "over_1_5":
        return "win" if total >= 2 else "loss"
    if market == "under_3_5":
        return "win" if total <= 3 else "loss"
    return None


def safer_market_label(primary_market, pick=None):
    """Map a primary prediction label to its safer companion market.

    For BTTS No, suppresses the default Under 3.5 suggestion when the match
    was a lopsided favourite blowout (high combined lambda but one side
    tiny). In those games BTTS No wins cleanly, but goals still fly in from
    the favourite, so Under 3.5 is not actually safer.
    """
    market = (primary_market or "").lower()
    if market in ("home win", "home_win"):
        return "double_chance", "Double Chance (Home or Draw)"
    if market in ("over", "over 2.5"):
        return "over_1_5", "Over 1.5 Goals"
    if market in ("under", "under 2.5"):
        return "under_3_5", "Under 3.5 Goals"
    if market in ("btts yes", "btts_yes", "yes"):
        return "over_1_5", "Over 1.5 Goals"
    if market in ("btts no", "btts_no", "no"):
        if pick:
            hl = float(pick.get("home_lambda", 0) or 0)
            al = float(pick.get("away_lambda", 0) or 0)
            combined = hl + al
            skew = bool(pick.get("favourite_skew", False))
            if (combined > 2.5 and max(hl, al) > 2.0 and min(hl, al) < 0.8) or skew:
                return None, None
        return "under_3_5", "Under 3.5 Goals"
    return None, None


def format_safer_result_line(primary_market, score_str, pick=None):
    """Format one safer-pick result line for reports."""
    market_key, label = safer_market_label(primary_market, pick)
    if not market_key:
        return None
    result = compute_safer_result(market_key, score_str)
    if result is None:
        return None
    return f"   Safer pick · {label} — {format_result_badge(result)} ({score_str})"


def format_vip_rule_summary(details, score, max_score):
    """Compact human-readable rule summary for VIP pick lines."""
    failed = []
    for name in sorted(details):
        value = str(details[name])
        if value.startswith("FAIL"):
            detail = value[4:].strip(" ()")
            failed.append(f"{name} ({detail})" if detail else name)

    lines = [f"Profile: {score}/{max_score} checks passed"]
    if failed:
        note = failed[0]
        if len(failed) > 1:
            note += f"; {failed[1]}"
        if len(failed) > 2:
            note += f" (+{len(failed) - 2} more)"
        lines.append(f"Missed: {note}")
    return lines


def format_vip_banner(channel_label, base_date, scanned_dates):
    """Distinctive VIP-only header banner placed above the report content."""
    width = 46
    bar = "═" * width
    today_only = len(scanned_dates) == 1
    window_line = (
        f"  Window: {scanned_dates[0]} → {scanned_dates[-1]}  "
        if not today_only else f"  Date:   {base_date}  "
    )
    channel_line = f"  Channel: {channel_label}  "
    tag = "  ♟  VIP · DEEP ANALYSIS REPORT  "
    pad_left = (width - len(tag) - 2) // 2
    pad_right = width - len(tag) - 2 - pad_left
    return [
        "",
        "╔" + bar + "╗",
        "║" + " " * pad_left + tag + " " * pad_right + "║",
        "╠" + bar + "╣",
        "║" + channel_line + " " * max(0, width - len(channel_line)) + "║",
        "║" + window_line + " " * max(0, width - len(window_line)) + "║",
        "╚" + bar + "╝",
        "",
    ]


def format_vip_summary(title, perfect, qualified, close, *, label_premium=None, label_strong=None, label_value=None):
    """End-of-report pick-count summary block shown only in VIP reports."""
    label_premium = label_premium or "Premium (perfect)"
    label_strong = label_strong or "Solid (qualified)"
    label_value = label_value or "Value (close)"
    total = len(perfect) + len(qualified) + len(close)

    def row(label, n, w=24):
        left = f"  {label}"
        right = f"{n}"
        pad = "·" * max(1, w - len(left) - len(right))
        return left + " " + pad + " " + right

    lines = ["", "┌" + ("─" * 38) + "┐", f"│  {title:<36}│"]
    if total == 0:
        lines.append("│  (no qualifying picks today)       │")
    else:
        lines.append(f"│  {row(label_premium, len(perfect))}  │")
        lines.append(f"│  {row(label_strong, len(qualified))}  │")
        lines.append(f"│  {row(label_value, len(close))}  │")
        lines.append("│" + (" " * 4) + ("─" * 30) + (" " * 4) + "│")
        total_line = f"  TOTAL PICKS  ········  {total}"
        lines.append(f"│{total_line:<38}│")
    lines.append("└" + ("─" * 38) + "┘")
    lines.append("")
    return lines


def format_vip_extra_lines(stake_pct, odds, score, max_score, *,
                           home_strength=None, away_strength=None,
                           home_lambda=None, away_lambda=None,
                           model_prob=None, market=None,
                           h2h_note=None, rule_details=None):
    """VIP extras on top of the free-channel pick summary."""
    lines = [f"Suggested stake: {stake_pct:.1f}% @ {odds}"]
    if model_prob and odds and odds > 1.01:
        win_p = float(model_prob) / 100.0 if model_prob > 1.5 else float(model_prob)
        ev = win_p * (float(odds) - 1.0) - (1.0 - win_p)
        ev_label = f"EV: +{ev * 100:.1f}c/$" if ev >= 0 else f"EV: {ev * 100:.1f}c/$"
        edge = win_p * float(odds) - 1.0
        lines.append(f"Value — {ev_label}  ·  Edge {edge * 100:+.1f}%")
    if home_strength is not None and away_strength is not None:
        lines.append(f"Team strength — Home {home_strength} · Away {away_strength}")
    if home_lambda is not None and away_lambda is not None:
        lines.append(f"xG forecast — {home_lambda}–{away_lambda}")
    if h2h_note:
        lines.append(f"H2H note: {h2h_note}")
    if rule_details:
        lines.extend(format_vip_rule_summary(rule_details, score, max_score))
    else:
        lines.append(f"Form checks passed: {score}/{max_score}")
    return lines


def format_pick_block(idx, home, away, date, summary, extra_lines=None, league=None, categories=None):
    """One pick with readable spacing for free, VIP, and Telegram reports."""
    lines = [
        "",
        f"  {idx}. {home} vs {away}",
        f"     Date: {date}",
    ]
    if league:
        lines.append(f"     League: {league}")
    lines.append(f"     Pick: {summary}")
    if categories:
        lines.append("     Category:")
        for note in categories:
            lines.append(f"       • {note}")
    if extra_lines:
        for line in extra_lines:
            lines.append(f"     {line}")
    return lines


def calculate_performance(history_list, days=30): 
    """Calculate performance metrics for last N days.""" 
    cutoff = datetime.now() - timedelta(days=days) 
    stats = { 
        "wins": 0, 
        "losses": 0, 
        "pushes": 0, 
        "pending": 0, 
        "win_rate": 0.0, 
        "total_decisions": 0 
    } 
    
    for pick in history_list: 
        pick_date = datetime.fromisoformat(pick["date"]) 
        if pick_date >= cutoff: 
            if pick["result"] == "win": 
                stats["wins"] += 1 
                stats["total_decisions"] += 1 
            elif pick["result"] == "loss": 
                stats["losses"] += 1 
                stats["total_decisions"] += 1 
            elif pick["result"] == "push": 
                stats["pushes"] += 1 
            else: 
                stats["pending"] += 1 
    
    if stats["total_decisions"] > 0: 
        stats["win_rate"] = (stats["wins"] / stats["total_decisions"]) * 100 
    
    return stats


def calculate_performance_for_month(picks, month_start, month_end): 
    """Calculate performance for a specific month.""" 
    stats = { 
        "total": 0, 
        "wins": 0, 
        "losses": 0, 
        "pushes": 0, 
        "pending": 0, 
        "decisions": 0, 
        "win_rate": 0.0 
    } 
    
    for pick in picks: 
        # Handle both date-only (YYYY-MM-DD) and full ISO strings
        date_str = pick["date"]
        if len(date_str) == 10:
            pick_date = datetime.strptime(date_str, "%Y-%m-%d")
        else:
            pick_date = datetime.fromisoformat(date_str)
        if month_start <= pick_date < month_end: 
            stats["total"] += 1 
            result = resolve_pick_result(pick)
            if result == "win": 
                stats["wins"] += 1 
                stats["decisions"] += 1 
            elif result == "loss": 
                stats["losses"] += 1 
                stats["decisions"] += 1 
            elif result == "push": 
                stats["pushes"] += 1 
            elif count_report_pending(pick):
                stats["pending"] += 1 
    
    if stats["decisions"] > 0: 
        stats["win_rate"] = (stats["wins"] / stats["decisions"]) * 100 
    
    return stats


def calculate_safer_pick_stats(picks, date_filter_fn):
    """Calculate stats for safer picks (Double Chance, Over 1.5, Under 3.5)"""
    stats = {
        "double_chance": {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "pending": 0,
            "decisions": 0,
            "win_rate": 0.0
        },
        "over_1_5": {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "pending": 0,
            "decisions": 0,
            "win_rate": 0.0
        },
        "under_3_5": {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "pending": 0,
            "decisions": 0,
            "win_rate": 0.0
        }
    }
    
    # Process Double Chance (for Home Win picks)
    for pick in picks.get("home_win", []):
        if date_filter_fn(pick):
            stats["double_chance"]["total"] += 1
            if pick["result"] == "pending":
                if not pick_is_overdue(pick):
                    continue
                stats["double_chance"]["pending"] += 1
                continue

            parsed = parse_final_score(pick.get("final_score"))
            if parsed is None:
                if pick_is_overdue(pick):
                    stats["double_chance"]["pending"] += 1
                continue

            home_score, away_score = parsed
            if home_score >= away_score:
                stats["double_chance"]["wins"] += 1
                stats["double_chance"]["decisions"] += 1
            else:
                stats["double_chance"]["losses"] += 1
                stats["double_chance"]["decisions"] += 1
    
    # Process Over 1.5 and Under 3.5 (for Over/Under picks)
    for pick in picks.get("over_under", []):
        if date_filter_fn(pick):
            prediction = pick.get("prediction", "over").lower()
            if prediction == "over":
                stats["over_1_5"]["total"] += 1
            else:
                stats["under_3_5"]["total"] += 1
            
            if pick["result"] == "pending":
                if not pick_is_overdue(pick):
                    continue
                if prediction == "over":
                    stats["over_1_5"]["pending"] += 1
                else:
                    stats["under_3_5"]["pending"] += 1
                continue

            parsed = parse_final_score(pick.get("final_score"))
            if parsed is None:
                if not pick_is_overdue(pick):
                    continue
                if prediction == "over":
                    stats["over_1_5"]["pending"] += 1
                else:
                    stats["under_3_5"]["pending"] += 1
                continue

            home_score, away_score = parsed
            total_goals = home_score + away_score
            
            if prediction == "over":
                if total_goals >= 2:
                    stats["over_1_5"]["wins"] += 1
                    stats["over_1_5"]["decisions"] += 1
                else:
                    stats["over_1_5"]["losses"] += 1
                    stats["over_1_5"]["decisions"] += 1
            else:
                if total_goals <= 3:
                    stats["under_3_5"]["wins"] += 1
                    stats["under_3_5"]["decisions"] += 1
                else:
                    stats["under_3_5"]["losses"] += 1
                    stats["under_3_5"]["decisions"] += 1
    
    # Calculate win rates
    for key in stats:
        if stats[key]["decisions"] > 0:
            stats[key]["win_rate"] = (stats[key]["wins"] / stats[key]["decisions"]) * 100
    
    return stats


def generate_monthly_report(year, month): 
    """Generate detailed monthly performance report with win/loss tracking.""" 
    history = load_history() 
    month_start = datetime(year, month, 1) 
    
    if month == 12: 
        month_end = datetime(year + 1, 1, 1) 
    else: 
        month_end = datetime(year, month + 1, 1) 
    
    # Calculate home win stats 
    hw_stats = calculate_performance_for_month(history["home_win"], month_start, month_end) 
    
    # Separate over and under picks 
    over_picks = [p for p in history["over_under"] if p.get("prediction", "over").lower() == "over"]
    under_picks = [p for p in history["over_under"] if p.get("prediction", "over").lower() == "under"]
    
    # Calculate separate over and under stats
    over_stats = calculate_performance_for_month(over_picks, month_start, month_end) 
    under_stats = calculate_performance_for_month(under_picks, month_start, month_end) 
    
    # Calculate safer pick stats
    def month_filter(pick):
        date_str = pick["date"]
        if len(date_str) == 10:
            pick_date = datetime.strptime(date_str, "%Y-%m-%d")
        else:
            pick_date = datetime.fromisoformat(date_str)
        return month_start <= pick_date < month_end
    
    safer_stats = calculate_safer_pick_stats(history, month_filter)

    btts_picks = history.get("btts", []) or []
    btts_yes_picks = [
        p for p in btts_picks
        if str(p.get("prediction", "yes")).strip().lower() in ("yes", "btts_yes", "btts yes")
    ]
    btts_no_picks = [
        p for p in btts_picks
        if str(p.get("prediction", "no")).strip().lower() in ("no", "btts_no", "btts no")
    ]
    btts_yes_stats = calculate_performance_for_month(btts_yes_picks, month_start, month_end)
    btts_no_stats = calculate_performance_for_month(btts_no_picks, month_start, month_end)
    oo05_stats = calculate_performance_for_month(history.get("oo05", []) or [], month_start, month_end)

    # Generate report text 
    month_name = month_start.strftime("%B %Y") 
    report = [] 
    report.append("MONTHLY PERFORMANCE REPORT") 
    report.append(f"{month_name}") 
    report.append("") 
    report.append("Home win picks") 
    report.append(f"Total picks: {hw_stats['total']}") 
    report.append(f"Wins: {hw_stats['wins']}") 
    report.append(f"Losses: {hw_stats['losses']}") 
    report.append(f"Pushes: {hw_stats['pushes']}") 
    report.append(f"Pending: {hw_stats['pending']}") 
    if hw_stats['decisions'] > 0: 
        report.append(f"Win Rate: {hw_stats['win_rate']:.1f}%") 
    report.append("") 
    report.append("DOUBLE CHANCE (HOME OR DRAW)") 
    report.append(f"Total picks: {safer_stats['double_chance']['total']}") 
    report.append(f"Wins: {safer_stats['double_chance']['wins']}") 
    report.append(f"Losses: {safer_stats['double_chance']['losses']}") 
    report.append(f"Pending: {safer_stats['double_chance']['pending']}") 
    if safer_stats['double_chance']['decisions'] > 0: 
        report.append(f"Win Rate: {safer_stats['double_chance']['win_rate']:.1f}%") 
    report.append("") 
    report.append("OVER 2.5 GOALS") 
    report.append(f"Total picks: {over_stats['total']}") 
    report.append(f"Wins: {over_stats['wins']}") 
    report.append(f"Losses: {over_stats['losses']}") 
    report.append(f"Pushes: {over_stats['pushes']}") 
    report.append(f"Pending: {over_stats['pending']}") 
    if over_stats['decisions'] > 0: 
        report.append(f"Win Rate: {over_stats['win_rate']:.1f}%") 
    report.append("") 
    report.append("OVER 1.5 GOALS") 
    report.append(f"Total picks: {safer_stats['over_1_5']['total']}") 
    report.append(f"Wins: {safer_stats['over_1_5']['wins']}") 
    report.append(f"Losses: {safer_stats['over_1_5']['losses']}") 
    report.append(f"Pending: {safer_stats['over_1_5']['pending']}") 
    if safer_stats['over_1_5']['decisions'] > 0: 
        report.append(f"Win Rate: {safer_stats['over_1_5']['win_rate']:.1f}%") 
    report.append("") 
    report.append("UNDER 2.5 GOALS") 
    report.append(f"Total picks: {under_stats['total']}") 
    report.append(f"Wins: {under_stats['wins']}") 
    report.append(f"Losses: {under_stats['losses']}") 
    report.append(f"Pushes: {under_stats['pushes']}") 
    report.append(f"Pending: {under_stats['pending']}") 
    if under_stats['decisions'] > 0: 
        report.append(f"Win Rate: {under_stats['win_rate']:.1f}%") 
    report.append("") 
    report.append("UNDER 3.5 GOALS") 
    report.append(f"Total picks: {safer_stats['under_3_5']['total']}") 
    report.append(f"Wins: {safer_stats['under_3_5']['wins']}") 
    report.append(f"Losses: {safer_stats['under_3_5']['losses']}") 
    report.append(f"Pending: {safer_stats['under_3_5']['pending']}") 
    if safer_stats['under_3_5']['decisions'] > 0: 
        report.append(f"Win Rate: {safer_stats['under_3_5']['win_rate']:.1f}%") 
    report.append("") 
    report.append("BTTS YES") 
    report.append(f"Total picks: {btts_yes_stats['total']}") 
    report.append(f"Wins: {btts_yes_stats['wins']}") 
    report.append(f"Losses: {btts_yes_stats['losses']}") 
    report.append(f"Pushes: {btts_yes_stats['pushes']}") 
    report.append(f"Pending: {btts_yes_stats['pending']}") 
    if btts_yes_stats['decisions'] > 0: 
        report.append(f"Win Rate: {btts_yes_stats['win_rate']:.1f}%") 
    report.append("") 
    report.append("BTTS NO") 
    report.append(f"Total picks: {btts_no_stats['total']}") 
    report.append(f"Wins: {btts_no_stats['wins']}") 
    report.append(f"Losses: {btts_no_stats['losses']}") 
    report.append(f"Pushes: {btts_no_stats['pushes']}") 
    report.append(f"Pending: {btts_no_stats['pending']}") 
    if btts_no_stats['decisions'] > 0: 
        report.append(f"Win Rate: {btts_no_stats['win_rate']:.1f}%") 
    report.append("") 
    report.append("OVER 0.5 TEAM GOAL") 
    report.append(f"Total picks: {oo05_stats['total']}") 
    report.append(f"Wins: {oo05_stats['wins']}") 
    report.append(f"Losses: {oo05_stats['losses']}") 
    report.append(f"Pushes: {oo05_stats['pushes']}") 
    report.append(f"Pending: {oo05_stats['pending']}") 
    if oo05_stats['decisions'] > 0: 
        report.append(f"Win Rate: {oo05_stats['win_rate']:.1f}%") 
    report.append("") 
    report.append("---") 
    report.append("For informational purposes only") 
    report.append("Gamble responsibly") 
    report.append("") 
    
    return "\n".join(report), { 
        "month": f"{year}-{month:02d}", 
        "home_win": hw_stats, 
        "double_chance": safer_stats["double_chance"],
        "over": over_stats,
        "over_1_5": safer_stats["over_1_5"],
        "under": under_stats,
        "under_3_5": safer_stats["under_3_5"],
        "btts_yes": btts_yes_stats,
        "btts_no": btts_no_stats,
        "oo05": oo05_stats
    }


def generate_weekly_report(): 
    """Generate a weekly performance report for the last 7 days.""" 
    history = load_history() 
    week_ago = datetime.now() - timedelta(days=7) 
    today = datetime.now() 
    
    # Function to calculate stats for a date range 
    def calc_stats(picks): 
        stats = { 
            "total": 0, 
            "wins": 0, 
            "losses": 0, 
            "pushes": 0, 
            "pending": 0, 
            "decisions": 0, 
            "win_rate": 0.0, 
            "by_confidence": {} 
        } 
        
        for pick in picks: 
            # Handle both date-only (YYYY-MM-DD) and full ISO strings
            date_str = pick["date"]
            if len(date_str) == 10:
                pick_date = datetime.strptime(date_str, "%Y-%m-%d")
            else:
                pick_date = datetime.fromisoformat(date_str)
            # Normalize to date-only comparison (ignore time)
            if week_ago.date() <= pick_date.date() <= today.date(): 
                stats["total"] += 1 
                conf = pick.get("confidence", "N/A") 
                if conf not in stats["by_confidence"]: 
                    stats["by_confidence"][conf] = {"wins":0, "losses":0, "pushes":0, "pending":0, "decisions":0} 
                
                result = resolve_pick_result(pick)
                if result == "win": 
                    stats["wins"] += 1 
                    stats["decisions"] += 1 
                    stats["by_confidence"][conf]["wins"] +=1 
                    stats["by_confidence"][conf]["decisions"] +=1 
                elif result == "loss": 
                    stats["losses"] += 1 
                    stats["decisions"] +=1 
                    stats["by_confidence"][conf]["losses"] +=1 
                    stats["by_confidence"][conf]["decisions"] +=1 
                elif result == "push": 
                    stats["pushes"] +=1 
                    stats["by_confidence"][conf]["pushes"] +=1 
                elif count_report_pending(pick): 
                    stats["pending"] +=1 
                    stats["by_confidence"][conf]["pending"] +=1 
        
        if stats["decisions"] >0: 
            stats["win_rate"] = (stats["wins"] / stats["decisions"])*100 
        
        # Calculate win rate by confidence 
        for conf in stats["by_confidence"]: 
            if stats["by_confidence"][conf]["decisions"] >0: 
                stats["by_confidence"][conf]["win_rate"] = (stats["by_confidence"][conf]["wins"] / stats["by_confidence"][conf]["decisions"])*100 
        
        return stats 
    
    hw_stats = calc_stats(history["home_win"]) 
    
    # Separate over and under picks
    over_picks = [p for p in history["over_under"] if p.get("prediction", "over").lower() == "over"]
    under_picks = [p for p in history["over_under"] if p.get("prediction", "over").lower() == "under"]
    
    over_stats = calc_stats(over_picks) 
    under_stats = calc_stats(under_picks) 
    
    # Calculate safer pick stats
    def week_filter(pick):
        date_str = pick["date"]
        if len(date_str) == 10:
            pick_date = datetime.strptime(date_str, "%Y-%m-%d")
        else:
            pick_date = datetime.fromisoformat(date_str)
        return week_ago.date() <= pick_date.date() <= today.date()
    
    safer_stats = calculate_safer_pick_stats(history, week_filter)

    btts_picks = history.get("btts", []) or []
    btts_yes_picks = [
        p for p in btts_picks
        if str(p.get("prediction", "yes")).strip().lower() in ("yes", "btts_yes", "btts yes")
    ]
    btts_no_picks = [
        p for p in btts_picks
        if str(p.get("prediction", "no")).strip().lower() in ("no", "btts_no", "btts no")
    ]
    btts_yes_stats = calc_stats(btts_yes_picks)
    btts_no_stats = calc_stats(btts_no_picks)
    oo05_stats = calc_stats(history.get("oo05", []) or [])

    report = [] 
    report.append("WEEKLY PERFORMANCE REPORT") 
    report.append(f"{week_ago.strftime('%Y-%m-%d')} to {today.strftime('%Y-%m-%d')}") 
    report.append("") 
    report.append("Home win picks") 
    report.append(f"Total picks: {hw_stats['total']}") 
    report.append(f"Wins: {hw_stats['wins']}") 
    report.append(f"Losses: {hw_stats['losses']}") 
    report.append(f"Pushes: {hw_stats['pushes']}") 
    report.append(f"Pending: {hw_stats['pending']}") 
    if hw_stats['decisions']>0: 
        report.append(f"Win rate: {hw_stats['win_rate']:.1f}%") 
    
    settled_hw = [ 
        (conf, cs) for conf, cs in sorted(hw_stats['by_confidence'].items()) 
        if cs['decisions'] > 0 
    ] 
    if settled_hw: 
        report.append("") 
        report.append("Performance by confidence:") 
        for conf, cs in settled_hw: 
            report.append(f"  {conf}: {cs['wins']}/{cs['decisions']} wins ({cs['win_rate']:.1f}%)") 
    
    report.append("") 
    report.append("DOUBLE CHANCE (HOME OR DRAW)") 
    report.append(f"Total picks: {safer_stats['double_chance']['total']}") 
    report.append(f"Wins: {safer_stats['double_chance']['wins']}") 
    report.append(f"Losses: {safer_stats['double_chance']['losses']}") 
    report.append(f"Pending: {safer_stats['double_chance']['pending']}") 
    if safer_stats['double_chance']['decisions']>0: 
        report.append(f"Win rate: {safer_stats['double_chance']['win_rate']:.1f}%") 
    
    report.append("") 
    report.append("OVER 2.5 GOALS") 
    report.append(f"Total picks: {over_stats['total']}") 
    report.append(f"Wins: {over_stats['wins']}") 
    report.append(f"Losses: {over_stats['losses']}") 
    report.append(f"Pushes: {over_stats['pushes']}") 
    report.append(f"Pending: {over_stats['pending']}") 
    if over_stats['decisions']>0: 
        report.append(f"Win rate: {over_stats['win_rate']:.1f}%") 
    
    settled_over = [ 
        (conf, cs) for conf, cs in sorted(over_stats['by_confidence'].items()) 
        if cs['decisions'] > 0 
    ] 
    if settled_over: 
        report.append("") 
        report.append("Performance by confidence:") 
        for conf, cs in settled_over: 
            report.append(f"  {conf}: {cs['wins']}/{cs['decisions']} wins ({cs['win_rate']:.1f}%)") 
    
    report.append("") 
    report.append("OVER 1.5 GOALS") 
    report.append(f"Total picks: {safer_stats['over_1_5']['total']}") 
    report.append(f"Wins: {safer_stats['over_1_5']['wins']}") 
    report.append(f"Losses: {safer_stats['over_1_5']['losses']}") 
    report.append(f"Pending: {safer_stats['over_1_5']['pending']}") 
    if safer_stats['over_1_5']['decisions']>0: 
        report.append(f"Win rate: {safer_stats['over_1_5']['win_rate']:.1f}%") 
    
    report.append("") 
    report.append("UNDER 2.5 GOALS") 
    report.append(f"Total picks: {under_stats['total']}") 
    report.append(f"Wins: {under_stats['wins']}") 
    report.append(f"Losses: {under_stats['losses']}") 
    report.append(f"Pushes: {under_stats['pushes']}") 
    report.append(f"Pending: {under_stats['pending']}") 
    if under_stats['decisions']>0: 
        report.append(f"Win rate: {under_stats['win_rate']:.1f}%") 
    
    settled_under = [ 
        (conf, cs) for conf, cs in sorted(under_stats['by_confidence'].items()) 
        if cs['decisions'] > 0 
    ] 
    if settled_under: 
        report.append("") 
        report.append("Performance by confidence:") 
        for conf, cs in settled_under: 
            report.append(f"  {conf}: {cs['wins']}/{cs['decisions']} wins ({cs['win_rate']:.1f}%)") 
    
    report.append("") 
    report.append("UNDER 3.5 GOALS") 
    report.append(f"Total picks: {safer_stats['under_3_5']['total']}") 
    report.append(f"Wins: {safer_stats['under_3_5']['wins']}") 
    report.append(f"Losses: {safer_stats['under_3_5']['losses']}") 
    report.append(f"Pending: {safer_stats['under_3_5']['pending']}") 
    if safer_stats['under_3_5']['decisions']>0: 
        report.append(f"Win rate: {safer_stats['under_3_5']['win_rate']:.1f}%") 
    
    report.append("") 
    report.append("BTTS YES") 
    report.append(f"Total picks: {btts_yes_stats['total']}") 
    report.append(f"Wins: {btts_yes_stats['wins']}") 
    report.append(f"Losses: {btts_yes_stats['losses']}") 
    report.append(f"Pushes: {btts_yes_stats['pushes']}") 
    report.append(f"Pending: {btts_yes_stats['pending']}") 
    if btts_yes_stats['decisions']>0: 
        report.append(f"Win rate: {btts_yes_stats['win_rate']:.1f}%") 
    
    report.append("") 
    report.append("BTTS NO") 
    report.append(f"Total picks: {btts_no_stats['total']}") 
    report.append(f"Wins: {btts_no_stats['wins']}") 
    report.append(f"Losses: {btts_no_stats['losses']}") 
    report.append(f"Pushes: {btts_no_stats['pushes']}") 
    report.append(f"Pending: {btts_no_stats['pending']}") 
    if btts_no_stats['decisions']>0: 
        report.append(f"Win rate: {btts_no_stats['win_rate']:.1f}%") 
    
    report.append("") 
    report.append("OVER 0.5 TEAM GOAL") 
    report.append(f"Total picks: {oo05_stats['total']}") 
    report.append(f"Wins: {oo05_stats['wins']}") 
    report.append(f"Losses: {oo05_stats['losses']}") 
    report.append(f"Pushes: {oo05_stats['pushes']}") 
    report.append(f"Pending: {oo05_stats['pending']}") 
    if oo05_stats['decisions']>0: 
        report.append(f"Win rate: {oo05_stats['win_rate']:.1f}%") 
    
    report.append("") 
    report.append("---") 
    report.append("For informational purposes only") 
    report.append("Gamble responsibly") 
    
    return "\n".join(report), {
        "home_win": hw_stats, 
        "double_chance": safer_stats["double_chance"],
        "over": over_stats, 
        "over_1_5": safer_stats["over_1_5"],
        "under": under_stats,
        "under_3_5": safer_stats["under_3_5"],
        "btts_yes": btts_yes_stats,
        "btts_no": btts_no_stats,
        "oo05": oo05_stats
    }

 
def main(): 
    print_summary()
    print_calibration()

if __name__ == "__main__": 
    main()
