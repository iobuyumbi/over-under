"""Regression coverage for result tracking and source-selection fixes."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import fetch_results
import generate_weekly_report
import home_win_soccerbase
import over25_soccerbase
import prediction_tracker
import resolve_git_conflicts
import scraping
import send_daily_telegram
import send_local_telegram
import build_telegram_daily
import oo05_soccerbase
import btts_soccerbase
import odds


class ResultTrackingTests(unittest.TestCase):
    def test_oo05_settlement_uses_the_selected_team(self):
        results = [{"home_team": "Home", "away_team": "Away", "score": "1-0"}]
        base_pick = {"home_team": "Home", "away_team": "Away"}

        self.assertEqual(
            fetch_results.determine_oo05_result(
                {**base_pick, "prediction": "home_team_goals"}, results
            ),
            "win",
        )
        self.assertEqual(
            fetch_results.determine_oo05_result(
                {**base_pick, "prediction": "away_team_goals"}, results
            ),
            "loss",
        )

    def test_manual_result_overrides_less_authoritative_sources(self):
        manual = [{"home_team": "Home", "away_team": "Away", "score": "2-0", "source": "manual"}]
        scraped = [{"home_team": "Home", "away_team": "Away", "score": "0-0", "source": "soccerbase"}]
        with patch.object(fetch_results, "fetch_manual_override", return_value=manual), \
             patch.object(fetch_results, "fetch_football_data_org", return_value=[]), \
             patch.object(fetch_results, "fetch_api_football", return_value=[]), \
             patch.object(fetch_results, "fetch_soccerbase_results", return_value=scraped):
            self.assertEqual(fetch_results.fetch_match_results("2026-09-11"), manual)

    def test_distinct_clubs_do_not_match_after_normalization(self):
        self.assertNotEqual(
            fetch_results.normalize_team_name("Manchester City"),
            fetch_results.normalize_team_name("Manchester United"),
        )
        self.assertFalse(fetch_results.team_names_match("Manchester City", "Manchester United"))

    def test_oo05_predictions_are_accepted_by_the_tracker(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "HISTORY_FILE", "history.json"), \
                     patch.object(prediction_tracker, "BLOCKED_REGIONS", []), \
                     patch.object(prediction_tracker, "is_statistical_block_only", return_value=False):
                    stats = prediction_tracker.record_predictions(
                        "2026-09-11",
                        oo05_picks=[{
                            "home": "Home", "away": "Away", "league": "Test League",
                            "prediction": "away_team_goals", "confidence": "qualified",
                        }],
                    )
                    history = prediction_tracker.load_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(stats["added"], 1)
        self.assertEqual(history["oo05"][0]["prediction"], "away_team_goals")

    def test_yesterday_telegram_block_includes_every_settled_pick_by_default(self):
        results = ["first", "second", "third"]
        with patch.object(
            prediction_tracker,
            "get_yesterday_results",
            return_value=("2026-09-10", results, {"wins": 3, "losses": 0, "pushes": 0, "pending": 0}),
        ):
            block = prediction_tracker.build_telegram_yesterday_block()
        self.assertEqual([line for line in block if line in results], results)


class H2HDeduplicationTests(unittest.TestCase):
    def test_mirrored_team_pages_produce_one_h2h_meeting(self):
        home_page = [{
            "date_str": "2026-09-01", "gf": 2, "ga": 1, "is_home": True,
            "result": "W", "opponent_team_id": "away",
        }]
        away_page = [{
            "date_str": "2026-09-01", "gf": 1, "ga": 2, "is_home": False,
            "result": "L", "opponent_team_id": "home",
        }]

        def results_fetcher(team_id):
            return home_page if team_id == "home" else away_page

        meetings = scraping.get_h2h_meetings("home", "away", results_fetcher)
        self.assertEqual(len(meetings), 1)
        self.assertEqual((meetings[0]["gf"], meetings[0]["ga"]), (2, 1))


class TelegramTests(unittest.TestCase):
    def test_http_failure_is_reported_to_the_caller(self):
        response = unittest.mock.Mock()
        response.status_code = 500
        response.text = "telegram failure"
        response.raise_for_status.side_effect = RuntimeError("telegram failure")
        with patch.object(send_daily_telegram.requests, "post", return_value=response):
            self.assertFalse(send_daily_telegram._send_chunks("token", "chat", "message"))

    def test_local_sender_includes_the_oo05_section(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with open("oo05_telegram.txt", "w", encoding="utf-8") as file:
                    file.write(
                        "  1. Alpha vs Beta\n"
                        "     League: Test League\n"
                        "     Pick: Home to Score · High confidence (91.0%)\n"
                        "     Category:\n"
                        "       • Tier: ✅ Solid\n"
                    )
                response = unittest.mock.Mock(status_code=200)
                with patch.dict(os.environ, {
                    "TELEGRAM_BOT_TOKEN": "123456789:TESTTOKEN", "TELEGRAM_CHAT_ID": "chat",
                    "TELEGRAM_VIP_CHAT_ID": "", "DATE": "2026-09-11",
                }, clear=False), patch.object(send_local_telegram.requests, "post", return_value=response) as post:
                    self.assertEqual(send_local_telegram.main(), 0)
            finally:
                os.chdir(old_cwd)
        free_texts = [
            call.kwargs["data"]["text"] for call in post.call_args_list
            if call.kwargs["data"]["chat_id"] == "chat"
        ]
        # The free board now renders the same monospace tables as VIP, so the
        # OO05 market and its fixture appear parsed into the board rather than
        # being forwarded verbatim.
        self.assertTrue(any("🎯 OVER 0.5 TEAM GOAL" in text for text in free_texts))
        self.assertTrue(any("Alpha vs Beta" in text for text in free_texts))
        self.assertTrue(any("📅 Daily Soccer Picks · 2026-09-11" in text for text in free_texts))

    def test_vip_board_separates_markets_sides_and_confidence(self):
        ou = (
            "  1. Alpha vs Beta\n"
            "     League: Test League\n"
            "     Pick: Over 2.5 · High confidence (80.0%)\n"
            "     Category:\n"
            "       • Tier: 🔥 Premium\n"
            "  2. Epsilon vs Zeta\n"
            "     League: Test League\n"
            "     Pick: Under 2.5 · High confidence (72.0%)\n"
            "     Category:\n"
            "       • Tier: ✅ Solid\n"
        )
        btts = (
            "  1. Theta vs Iota\n"
            "     League: Test League\n"
            "     Pick: BTTS No · Medium confidence (66.0%)\n"
            "     Category:\n"
            "       • Tier: ✅ Solid\n"
        )
        hw = (
            "  1. Gamma vs Delta\n"
            "     League: Other League\n"
            "     Pick: Home Win · Medium confidence (60.0%)\n"
            "     Category:\n"
            "       • Tier: ✅ Solid\n"
        )
        oo05 = (
            "  1. Kappa vs Lambda\n"
            "     League: Test League\n"
            "     Pick: Away to Score · Low confidence (50.0%)\n"
            "     Category:\n"
            "       • Tier: 👀 Watchlist\n"
        )
        board = build_telegram_daily.build_vip_board("2026-09-11", ou, btts, hw, oo05)
        self.assertIn("HIGH CONFIDENCE", board)
        self.assertIn("MEDIUM CONFIDENCE", board)
        self.assertIn("LOW CONFIDENCE", board)
        self.assertIn("80.0%", board)
        self.assertIn("Total: 5 picks", board)
        # Each market is its own list, and each pick sits in its market's block.
        self.assertIn("⚽️ OVER / UNDER 2.5", board)
        self.assertIn("🏠 HOME WIN", board)
        self.assertIn("🎯 BTTS (YES / NO)", board)
        self.assertLess(board.index("⚽️ OVER / UNDER 2.5"), board.index("🏠 HOME WIN"))
        self.assertLess(board.index("Alpha vs Beta"), board.index("🏠 HOME WIN"))
        self.assertLess(board.index("🏠 HOME WIN"), board.index("Gamma vs Delta"))
        # Sides are separated: Over before Under, No after Yes, Away after Home.
        self.assertIn("⬆️ OVER 2.5", board)
        self.assertIn("⬇️ UNDER 2.5", board)
        self.assertIn("🚫 BTTS NO", board)
        self.assertIn("✈️ AWAY TO SCORE", board)
        self.assertLess(board.index("⬆️ OVER 2.5"), board.index("⬇️ UNDER 2.5"))
        self.assertLess(board.index("Alpha vs Beta"), board.index("⬇️ UNDER 2.5"))
        self.assertLess(board.index("⬇️ UNDER 2.5"), board.index("Epsilon vs Zeta"))

    def test_vip_board_prepends_a_per_market_side_results_table(self):
        rows = [
            {"label": "Over 2.5", "wins": 26, "losses": 12, "pushes": 1,
             "pending": 2, "win_rate": 68.421},
            {"label": "Under 2.5", "wins": 2, "losses": 2, "pushes": 0,
             "pending": 0, "win_rate": 50.0},
            {"label": "BTTS No", "wins": 1, "losses": 2, "pushes": 0,
             "pending": 0, "win_rate": 33.333},
        ]
        board = build_telegram_daily.build_vip_board(
            "2026-09-11", "", "", "", "", results=("2026-09-10", rows)
        )

        self.assertIn("📊 YESTERDAY · 2026-09-10", board)
        # The results block comes before today's picks.
        self.assertLess(board.index("📊 YESTERDAY"), board.index("⚽️ OVER / UNDER 2.5"))
        # Every side keeps its own row instead of a blended market total.
        for label in ("Over 2.5", "Under 2.5", "BTTS No"):
            self.assertIn(label, board)
        over_row = [line for line in board.split("\n") if line.startswith("Over 2.5")][0]
        self.assertIn("26", over_row)
        self.assertIn("68.4%", over_row)
        self.assertIn("33.3%", board)
        self.assertIn("TOTAL", board)
        # Totals sum every side: 29W-16L of 45 decided.
        total_row = [line for line in board.split("\n") if line.startswith("TOTAL")][0]
        self.assertIn("64.4%", total_row)

    def test_vip_board_says_so_when_yesterday_has_no_settled_picks(self):
        board = build_telegram_daily.build_vip_board(
            "2026-09-11", "", "", "", "", results=("2026-09-10", [])
        )
        self.assertIn("📊 YESTERDAY · 2026-09-10", board)
        self.assertIn("no settled picks yesterday", board)

    def test_vip_board_lists_each_pick_with_its_actual_result_and_score(self):
        rows = [
            {"label": "Over 2.5", "wins": 1, "losses": 1, "pushes": 0,
             "pending": 1, "win_rate": 50.0},
        ]
        detail = [
            {"label": "Over 2.5", "match": "Alpha vs Beta",
             "result": "win", "score": "3-1"},
            {"label": "Over 2.5", "match": "Gamma vs Delta",
             "result": "loss", "score": "0-0"},
            {"label": "Home to Score", "match": "Epsilon vs Zeta",
             "result": "pending", "score": "-"},
        ]
        board = build_telegram_daily.build_vip_board(
            "2026-09-11", "", "", "", "",
            results=("2026-09-10", rows),
            details=("2026-09-10", detail),
        )

        self.assertIn("📋 YESTERDAY PICKS · 2026-09-10", board)
        # The per-pick list sits under the summary table and before today.
        self.assertLess(board.index("📊 YESTERDAY"), board.index("📋 YESTERDAY PICKS"))
        self.assertLess(board.index("📋 YESTERDAY PICKS"), board.index("⚽️ OVER / UNDER 2.5"))
        # Both wins and losses surface, each with its final score.
        self.assertIn("Win", board)
        self.assertIn("Loss", board)
        self.assertIn("Pending", board)
        self.assertIn("3-1", board)
        self.assertIn("0-0", board)
        # Every pick keeps its own market-side label.
        win_row = [line for line in board.split("\n") if "Alpha vs Beta" in line][0]
        self.assertIn("Over 2.5", win_row)
        self.assertIn("Win", win_row)
        self.assertIn("3-1", win_row)
        loss_row = [line for line in board.split("\n") if "Gamma vs Delta" in line][0]
        self.assertIn("Loss", loss_row)
        self.assertIn("0-0", loss_row)

    def test_vip_board_omits_the_per_pick_list_when_yesterday_had_none(self):
        board = build_telegram_daily.build_vip_board(
            "2026-09-11", "", "", "", "",
            results=("2026-09-10", []),
            details=("2026-09-10", []),
        )
        self.assertIn("no settled picks yesterday", board)
        self.assertNotIn("📋 YESTERDAY PICKS", board)


class YesterdayBreakdownTests(unittest.TestCase):
    def test_breakdown_splits_sides_and_keeps_voids_out_of_the_win_rate(self):
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        history = {
            "over_under": [
                {"date": yesterday, "home_team": "A", "away_team": "B",
                 "prediction": "over", "result": "win", "final_score": "3-1"},
                {"date": yesterday, "home_team": "C", "away_team": "D",
                 "prediction": "under", "result": "loss", "final_score": "1-1"},
                {"date": yesterday, "home_team": "E", "away_team": "F",
                 "prediction": "under", "result": "push", "final_score": "0-2"},
            ],
            "btts": [
                {"date": yesterday, "home_team": "G", "away_team": "H",
                 "prediction": "no", "result": "win", "final_score": "1-0"},
            ],
            "home_win": [
                {"date": yesterday, "home_team": "I", "away_team": "J",
                 "prediction": "home_win", "result": "win", "final_score": "2-0"},
            ],
            "oo05": [
                {"date": yesterday, "home_team": "K", "away_team": "L",
                 "prediction": "away_team_goals", "result": "loss", "final_score": "0-0"},
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with open("history.json", "w", encoding="utf-8") as file:
                    json.dump(history, file)
                with patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    date, rows = prediction_tracker.get_yesterday_market_breakdown()
            finally:
                os.chdir(old_cwd)

        self.assertEqual(date, yesterday)
        by_label = {row["label"]: row for row in rows}
        self.assertEqual(
            sorted(by_label),
            ["Away to Score", "BTTS No", "Home Win", "Over 2.5", "Under 2.5"],
        )
        self.assertEqual(by_label["Over 2.5"]["wins"], 1)
        self.assertEqual(by_label["Under 2.5"]["losses"], 1)
        self.assertEqual(by_label["Under 2.5"]["pushes"], 1)
        self.assertEqual(by_label["Home Win"]["wins"], 1)
        self.assertEqual(by_label["Away to Score"]["losses"], 1)
        # Win rate is W/(W+L), so the void must not drag Under 2.5 to a third.
        self.assertEqual(by_label["Over 2.5"]["win_rate"], 100.0)
        self.assertEqual(by_label["Under 2.5"]["win_rate"], 0.0)
        # Sides with no picks yesterday are omitted rather than shown as zeros.
        self.assertNotIn("Home to Score", by_label)
        self.assertNotIn("BTTS Yes", by_label)

    def test_breakdown_splits_each_side_by_confidence_tier(self):
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        history = {
            "over_under": [
                {"date": yesterday, "home_team": "A", "away_team": "B",
                 "prediction": "over", "confidence": "perfect",
                 "result": "win", "final_score": "3-1"},
                {"date": yesterday, "home_team": "C", "away_team": "D",
                 "prediction": "over", "confidence": "qualified",
                 "result": "loss", "final_score": "0-0"},
                {"date": yesterday, "home_team": "E", "away_team": "F",
                 "prediction": "over", "confidence": "qualified",
                 "result": "win", "final_score": "4-1"},
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with open("history.json", "w", encoding="utf-8") as file:
                    json.dump(history, file)
                with patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    _, rows = prediction_tracker.get_yesterday_market_breakdown()
            finally:
                os.chdir(old_cwd)

        # perfect/qualified collapse onto the Premium/Solid VIP tiers.
        by_tier = {row["tier"]: row for row in rows}
        self.assertEqual(sorted(by_tier), ["Premium", "Solid"])
        self.assertTrue(all(row["label"] == "Over 2.5" for row in rows))
        self.assertEqual(by_tier["Premium"]["wins"], 1)
        self.assertEqual(by_tier["Solid"]["wins"], 1)
        self.assertEqual(by_tier["Solid"]["losses"], 1)
        self.assertEqual(by_tier["Solid"]["win_rate"], 50.0)

    def test_results_block_shows_a_tier_row_per_side_with_a_subtotal(self):
        rows = [
            {"label": "Over 2.5", "tier": "Premium", "wins": 1, "losses": 0,
             "pushes": 0, "pending": 0, "win_rate": 100.0},
            {"label": "Over 2.5", "tier": "Solid", "wins": 3, "losses": 1,
             "pushes": 0, "pending": 2, "win_rate": 75.0},
        ]
        block = "\n".join(build_telegram_daily._render_results_block(rows))
        self.assertIn("Premium", block)
        self.assertIn("Solid", block)
        # A side spanning two tiers gets an ALL subtotal summing both.
        subtotal = [line for line in block.split("\n") if "ALL" in line][0]
        self.assertIn("80.0%", subtotal)  # 4/(4+1)
        total = [line for line in block.split("\n") if line.startswith("TOTAL")][0]
        self.assertIn("80.0%", total)


class WeeklyReportSplitTests(unittest.TestCase):
    def test_negative_sides_are_tracked_separately_in_the_readme_report(self):
        history = {
            "over_under": [
                {"date": "2026-09-01", "prediction": "over", "result": "win"},
                {"date": "2026-09-01", "prediction": "under", "result": "loss"},
                {"date": "2026-09-01", "prediction": "under", "result": "win"},
            ],
            "btts": [
                {"date": "2026-09-01", "prediction": "yes", "result": "win"},
                {"date": "2026-09-01", "prediction": "no", "result": "loss"},
            ],
            "home_win": [{"date": "2026-09-01", "prediction": "home_win", "result": "win"}],
            "oo05": [{"date": "2026-09-01", "prediction": "over05_tg", "result": "win"}],
        }
        stats = generate_weekly_report.calculate_weekly_stats(history, weeks=6)

        self.assertEqual(stats["over_25"][0]["total"], 1)
        self.assertEqual(stats["under_25"][0]["total"], 2)
        self.assertEqual(stats["under_25"][0]["wins"], 1)
        self.assertEqual(stats["btts_yes"][0]["total"], 1)
        self.assertEqual(stats["btts_no"][0]["total"], 1)

        section = generate_weekly_report.generate_readme_section(stats)
        self.assertIn("### Over 2.5 Goals", section)
        self.assertIn("### Under 2.5 Goals", section)
        self.assertIn("### BTTS Yes", section)
        self.assertIn("### BTTS No", section)
        # The old merged headings must be gone, or the sides would hide each other.
        self.assertNotIn("### BTTS\n", section)
        self.assertIn("| 2 | 1 | 1 | 50.0% |", section)


class PublishGuardTests(unittest.TestCase):
    """CI must not re-post a board older than the publish date.

    Only run_local.bat builds a board, so without this guard the nightly
    publish-daily job re-sends the last committed picks under a fresh header.
    """

    def _publish(self, directory, board_date, publish_date):
        old_cwd = os.getcwd()
        try:
            os.chdir(directory)
            with open("telegram.txt", "w", encoding="utf-8") as file:
                file.write(f"📅 Daily Soccer Picks · {board_date}\n\n⚽️ OVER / UNDER 2.5\n")
            response = unittest.mock.Mock(status_code=200)
            with patch.dict(os.environ, {
                "TELEGRAM_BOT_TOKEN": "123456789:TESTTOKEN", "TELEGRAM_CHAT_ID": "chat",
                "TELEGRAM_VIP_CHAT_ID": "", "DATE": publish_date,
            }, clear=False), patch.object(send_daily_telegram.requests, "post", return_value=response) as post:
                code = send_daily_telegram.main()
        finally:
            os.chdir(old_cwd)
        return code, post

    def test_stale_board_is_not_republished(self):
        with tempfile.TemporaryDirectory() as directory:
            code, post = self._publish(directory, "2026-09-10", "2026-09-11")
        self.assertEqual(code, 0)
        post.assert_not_called()

    def test_board_matching_the_publish_date_is_sent(self):
        with tempfile.TemporaryDirectory() as directory:
            code, post = self._publish(directory, "2026-09-11", "2026-09-11")
        self.assertEqual(code, 0)
        self.assertTrue(post.called)


class OverGoalVolumeRuleTests(unittest.TestCase):
    """The one-sided goal-volume rule: the team scored, OR its opponent
    conceded, OVER_SCORED_OR_CONCEDED_MIN_6 over the last 6 — in contrast to
    the combined "total goals >= 18" rule, which needs both legs busy.
    """

    def setUp(self):
        self.hot = [(3, 0), (2, 0), (4, 0), (1, 0), (2, 0), (1, 0)]      # 13 scored
        self.cold = [(1, 0), (0, 1), (1, 0), (0, 0), (1, 0), (0, 1)]     # 3 scored
        self.stingy = [(0, 0), (1, 0), (0, 0), (1, 0), (0, 0), (1, 0)]   # 0 conceded
        self.sieve = [(0, 2), (0, 2), (0, 2), (0, 2), (0, 2), (0, 2)]    # 12 conceded

    def test_hot_attack_passes_without_a_leaky_opponent(self):
        scored, conceded, passed = over25_soccerbase._one_sided_goal_volume(
            self.hot, self.stingy, 6, 6
        )
        self.assertEqual((scored, conceded), (13, 0))
        self.assertTrue(passed)

    def test_leaky_opponent_passes_without_a_hot_attack(self):
        scored, conceded, passed = over25_soccerbase._one_sided_goal_volume(
            self.cold, self.sieve, 6, 6
        )
        self.assertEqual((scored, conceded), (3, 12))
        self.assertTrue(passed)

    def test_both_legs_cold_fails(self):
        scored, conceded, passed = over25_soccerbase._one_sided_goal_volume(
            self.cold, self.stingy, 6, 6
        )
        self.assertEqual((scored, conceded), (3, 0))
        self.assertFalse(passed)

    def test_threshold_scales_down_for_thin_data(self):
        # 3 games available drops the threshold from 10 to 5 (10 * 3 / 6).
        scored, _, passed = over25_soccerbase._one_sided_goal_volume(
            [(2, 0), (1, 1), (2, 0)], [], 3, 0
        )
        self.assertEqual(scored, 5)
        self.assertTrue(passed)

    def test_rulebook_records_the_volume_item_per_side(self):
        passed, failed, details, _ = over25_soccerbase.apply_over_algorithm(
            self.hot[:3], self.cold[:3], self.hot, self.cold
        )
        self.assertIn("Home goal volume (last 6)", details)
        self.assertIn("Home goal volume (last 6)", passed)
        # Away is cold on both legs here, so its item must fail, not vanish.
        self.assertIn("Away goal volume (last 6)", details)
        self.assertIn("Away goal volume (last 6)", failed)


class OverLambdaGateTests(unittest.TestCase):
    """The Over gate demands a real model lean: combined lambda must clear
    MIN_COMBINED_LAMBDA_OVER, which maps to a ~60% Poisson Over probability.
    """

    def test_weak_over_lean_is_rejected(self):
        # 2.75 combined ~= 52% Over probability: the old, too-loose bar.
        self.assertFalse(over25_soccerbase.lambda_gate_passes(1.40, 1.35, "over"))

    def test_strong_over_lean_passes(self):
        # 3.20 combined ~= 62% Over probability.
        self.assertTrue(over25_soccerbase.lambda_gate_passes(1.65, 1.55, "over"))

    def test_under_gate_is_unchanged_by_the_over_tightening(self):
        # 2.10 combined clears the Under ceiling (2.15) but not the Over bar.
        self.assertTrue(over25_soccerbase.lambda_gate_passes(1.05, 1.05, "under"))
        self.assertFalse(over25_soccerbase.lambda_gate_passes(1.05, 1.05, "over"))


class HomeWinCupVetoTests(unittest.TestCase):
    """Home Win skips the close band of cup fixtures (2026-12-08). Pooling every
    settled pick across markets showed cup ties settle at 50.0% overall and
    35.0% in the close tier against ~69% for the same league tier — stable in
    both date-halves — while cup picks above the Solid threshold held up.
    """

    def test_close_tier_cup_picks_are_vetoed(self):
        for league in ("English FA Cup", "FA Trophy", "Copa del Rey",
                       "Scottish League Cup", "Football League Trophy",
                       "Scottish League Challenge Cup"):
            blocked, reason = home_win_soccerbase._cup_competition_veto(league, 60.0)
            self.assertTrue(blocked, league)
            self.assertEqual(reason, "cup_close_tier")

    def test_higher_tier_cup_picks_are_kept(self):
        # Solid/qualified (>= HW_TIER_SOLID_PROB) and premium cup picks stay.
        for prob in (66.0, 70.0, 80.0):
            blocked, _ = home_win_soccerbase._cup_competition_veto("English FA Cup", prob)
            self.assertFalse(blocked, prob)

    def test_plain_leagues_are_not_vetoed(self):
        for league in ("Premier League", "Italian Serie A", "MLS",
                       "Swedish Allsvenskan", "Mexican Primera Apertura"):
            blocked, _ = home_win_soccerbase._cup_competition_veto(league, 60.0)
            self.assertFalse(blocked, league)

    def test_missing_league_or_prob_is_not_vetoed(self):
        self.assertFalse(home_win_soccerbase._cup_competition_veto(None, 60.0)[0])
        self.assertFalse(home_win_soccerbase._cup_competition_veto("", 60.0)[0])
        self.assertFalse(home_win_soccerbase._cup_competition_veto("English FA Cup", None)[0])


class HomeWinAwayRoadAttackVetoTests(unittest.TestCase):
    """Home Win away road-attack VOLUME veto (added 2026-12-08).

    Existing away-side Home Win vetoes are count/streak/rate based; none weigh
    how many goals the away side actually scores on the road. This veto fires
    when the away team's total goals across its last up to 10 away games reaches
    the threshold, provided a full 6-game sample exists.
    """

    @staticmethod
    def _games(gfs):
        return [{"gf": g, "ga": 0, "result": "W"} for g in gfs]

    def test_hot_away_road_attack_is_vetoed(self):
        form = self._games([2, 1, 2, 1, 1, 1, 1, 1, 0, 0])  # 10 goals
        blocked, reason = home_win_soccerbase._away_road_attack_volume_veto(form)
        self.assertTrue(blocked)
        self.assertEqual(reason, "away_road_gf_10_in_10")

    def test_boundary_is_inclusive(self):
        form = self._games([2, 2, 2, 1, 1, 1, 1, 0, 0, 0])  # exactly 10
        blocked, _ = home_win_soccerbase._away_road_attack_volume_veto(form)
        self.assertTrue(blocked)

    def test_blunt_away_road_attack_is_kept(self):
        form = self._games([1, 1, 1, 1, 1, 1, 1, 1, 1, 0])  # 9 goals
        blocked, _ = home_win_soccerbase._away_road_attack_volume_veto(form)
        self.assertFalse(blocked)

    def test_short_sample_never_trips_the_veto(self):
        # 10 goals but only 5 away games recorded => guard blocks it.
        form = self._games([2, 2, 2, 2, 2])
        blocked, _ = home_win_soccerbase._away_road_attack_volume_veto(form)
        self.assertFalse(blocked)

    def test_window_is_capped_at_ten(self):
        # 12 games given; only the first 10 (all 1s = 10 goals) count.
        form = self._games([1] * 12)
        blocked, reason = home_win_soccerbase._away_road_attack_volume_veto(form)
        self.assertTrue(blocked)
        self.assertEqual(reason, "away_road_gf_10_in_10")

    def test_empty_form_never_trips_the_veto(self):
        self.assertFalse(home_win_soccerbase._away_road_attack_volume_veto(None)[0])
        self.assertFalse(home_win_soccerbase._away_road_attack_volume_veto([])[0])


class OverHomeDrawHeavyVetoTests(unittest.TestCase):
    """Over 2.5 home draw-heavy veto (added 2026-12-08).

    A home side that draws its way through the recent stretch is a tight,
    low-separating side. The veto fires when >= 3 of the home team's last 5
    all-venue games were draws, provided at least 4 games exist in-window.
    """

    def test_draw_heavy_home_is_vetoed(self):
        form = [(1, 1), (2, 2), (0, 0), (3, 0), (1, 2)]  # 3 draws
        blocked, reason = over25_soccerbase._home_draw_heavy_over_veto(form)
        self.assertTrue(blocked)
        self.assertEqual(reason, "home_drew_3_of_5")

    def test_boundary_at_three_draws_is_vetoed(self):
        form = [(1, 1), (2, 2), (4, 4), (2, 1)]  # 3 draws in 4 games
        blocked, _ = over25_soccerbase._home_draw_heavy_over_veto(form)
        self.assertTrue(blocked)

    def test_two_draws_is_kept(self):
        form = [(1, 1), (2, 2), (3, 0), (1, 2), (0, 2)]  # 2 draws
        blocked, _ = over25_soccerbase._home_draw_heavy_over_veto(form)
        self.assertFalse(blocked)

    def test_short_sample_never_trips_the_veto(self):
        # 3 draws but only 3 games recorded => guard blocks it.
        form = [(1, 1), (2, 2), (3, 3)]
        blocked, _ = over25_soccerbase._home_draw_heavy_over_veto(form)
        self.assertFalse(blocked)

    def test_window_is_capped_at_five(self):
        # 6 games given; only the first 5 (1 draw) count => kept.
        form = [(1, 1), (2, 0), (3, 0), (1, 0), (0, 1), (2, 2)]
        blocked, _ = over25_soccerbase._home_draw_heavy_over_veto(form)
        self.assertFalse(blocked)

    def test_empty_form_never_trips_the_veto(self):
        self.assertFalse(over25_soccerbase._home_draw_heavy_over_veto(None)[0])
        self.assertFalse(over25_soccerbase._home_draw_heavy_over_veto([])[0])


class Oo05OpponentVenueDefenceVetoTests(unittest.TestCase):
    """The O0.5TG opponent venue-defence veto (added 2026-12-08).

    It adds a leakage-SEVERITY axis on top of the count-based defence gate: a
    stingy opponent (few cumulative goals conceded across its last 6 venue
    games) must be vetoed even though it passes the "conceded in 4/5" gate.
    """

    def test_stingy_opponent_is_vetoed(self):
        # 6 venue games, 5 goals shipped. Home-to-Score threshold is 5.
        blocked, reason = oo05_soccerbase._opponent_venue_solidity_veto(
            [(1, 1)] * 5 + [(1, 0)], oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME
        )
        self.assertTrue(blocked)
        self.assertEqual(reason, "opp_venue_conceded_5_of_6")

    def test_leaky_opponent_is_kept(self):
        blocked, _ = oo05_soccerbase._opponent_venue_solidity_veto(
            [(1, 3)] * 6, oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME
        )
        self.assertFalse(blocked)

    def test_threshold_boundary_is_inclusive(self):
        # Exactly at the threshold (5) is vetoed; one goal more is kept.
        blocked, _ = oo05_soccerbase._opponent_venue_solidity_veto(
            [(0, 1)] * 5 + [(0, 0)],  # 5
            oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME,
        )
        self.assertTrue(blocked)
        kept, _ = oo05_soccerbase._opponent_venue_solidity_veto(
            [(0, 1)] * 6,  # 6
            oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME,
        )
        self.assertFalse(kept)

    def test_short_sample_never_trips_the_veto(self):
        # Three clean sheets are not a 6-game venue read, so no veto.
        blocked, _ = oo05_soccerbase._opponent_venue_solidity_veto(
            [(0, 0), (0, 0), (0, 0)], oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME
        )
        self.assertFalse(blocked)

    def test_empty_form_never_trips_the_veto(self):
        self.assertFalse(oo05_soccerbase._opponent_venue_solidity_veto(
            None, oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME)[0])
        self.assertFalse(oo05_soccerbase._opponent_venue_solidity_veto(
            [], oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME)[0])

    def test_away_side_uses_the_tighter_home_venue_threshold(self):
        # The away market's threshold (3) is tighter than the home market's (5),
        # so it vetoes strictly less: a 4-goal opponent read is vetoed for the
        # home market but sits above the away market's cut.
        self.assertLess(oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_AWAY,
                        oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME)
        form = [(0, 1), (0, 1), (0, 1), (0, 1), (0, 0), (0, 0)]  # 4
        self.assertTrue(oo05_soccerbase._opponent_venue_solidity_veto(
            form, oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_HOME)[0])
        self.assertFalse(oo05_soccerbase._opponent_venue_solidity_veto(
            form, oo05_soccerbase.OO05_OPP_VENUE_GA6_VETO_AWAY)[0])


class BttsAwayHotFormVetoTests(unittest.TestCase):
    """BTTS Yes away winning-form veto (retuned 3 -> 4 for profit, 2026-12-08).

    A strong (winning-form) away side is the market-native BTTS Yes failure
    signal; the profit lens lifts the cut to >= 4 wins of the last 6 overall.
    """

    def test_four_wins_of_six_is_vetoed(self):
        form = [(2, 0), (1, 0), (3, 1), (2, 1), (0, 0), (1, 1)]
        blocked, reason = btts_soccerbase._away_hot_form_btts_veto(form)
        self.assertTrue(blocked)
        self.assertEqual(reason, "away_won_4_of_6_overall")

    def test_three_wins_of_six_is_now_kept(self):
        form = [(2, 0), (1, 0), (3, 1), (0, 0), (1, 1), (1, 2)]
        blocked, _ = btts_soccerbase._away_hot_form_btts_veto(form)
        self.assertFalse(blocked)

    def test_short_sample_never_trips_the_veto(self):
        blocked, _ = btts_soccerbase._away_hot_form_btts_veto([(2, 0), (1, 0)])
        self.assertFalse(blocked)

    def test_empty_form_never_trips_the_veto(self):
        self.assertFalse(btts_soccerbase._away_hot_form_btts_veto(None)[0])
        self.assertFalse(btts_soccerbase._away_hot_form_btts_veto([])[0])


class BttsAwayDefenceVetoTests(unittest.TestCase):
    """BTTS Yes away-defence veto (added 2026-12-08).

    BTTS Yes needs both sides to score, so a defensively solid away side is a
    risk; picks where it kept >= 3 clean sheets in its last 10 overall games
    lost far more often.
    """

    def test_solid_away_defence_is_vetoed(self):
        form = [(1, 0), (0, 0), (2, 0), (1, 1), (1, 1), (1, 1), (1, 1), (1, 1), (1, 1), (1, 1)]
        blocked, reason = btts_soccerbase._away_defensive_solidity_btts_veto(form)
        self.assertTrue(blocked)
        self.assertEqual(reason, "away_clean_sheets_3_of_10_overall")

    def test_porous_away_defence_is_kept(self):
        blocked, _ = btts_soccerbase._away_defensive_solidity_btts_veto(
            [(1, 1), (1, 2), (0, 1), (2, 2), (1, 1), (1, 3), (0, 2), (1, 1), (0, 1), (1, 1)]
        )
        self.assertFalse(blocked)

    def test_short_window_never_trips_the_veto(self):
        blocked, _ = btts_soccerbase._away_defensive_solidity_btts_veto(
            [(0, 0), (0, 0), (0, 0), (0, 0), (0, 0)]
        )
        self.assertFalse(blocked)

    def test_empty_form_never_trips_the_veto(self):
        self.assertFalse(btts_soccerbase._away_defensive_solidity_btts_veto(None)[0])
        self.assertFalse(btts_soccerbase._away_defensive_solidity_btts_veto([])[0])


class BttsNoCombinedBlankVetoTests(unittest.TestCase):
    """BTTS No combined-blanking veto (added 2026-12-08, tightened 2026-12-08).

    The No market's losses cluster in games where BOTH sides had recently been on
    a blanking run. The veto fires once the two sides' combined failed-to-score
    count over their last 10 overall games hits the threshold AND the away side
    itself owns most of that run (>= 4 of its last 10 blanks).
    """

    def test_combined_blanking_run_is_vetoed(self):
        home = [(0, 1)] * 4 + [(1, 1)] * 6   # 4 blanks
        away = [(0, 2)] * 4 + [(1, 0)] * 6   # 4 blanks  => combined 8
        blocked, reason = btts_soccerbase._combined_blanking_run_btts_no_veto(home, away)
        self.assertTrue(blocked)
        self.assertEqual(reason, "away_blanking_4_combined_8_over_10+10")

    def test_combined_blank_but_away_light_is_kept(self):
        # combined 8 clears the sum threshold, but the away side owns only 3 of
        # them -> the away-side confirmation holds the veto back (chosen 2026-12-08
        # because it lifts the kept rate while keeping more picks).
        home = [(0, 1)] * 5 + [(1, 1)] * 5   # 5 blanks
        away = [(0, 2)] * 3 + [(1, 0)] * 7   # 3 blanks  => combined 8
        blocked, _ = btts_soccerbase._combined_blanking_run_btts_no_veto(home, away)
        self.assertFalse(blocked)

    def test_one_blank_short_is_kept(self):
        home = [(0, 1)] * 4 + [(1, 1)] * 6   # 4 blanks
        away = [(1, 1), (0, 2), (1, 0)] + [(1, 0)] * 7  # 2 blanks => combined 6
        blocked, _ = btts_soccerbase._combined_blanking_run_btts_no_veto(home, away)
        self.assertFalse(blocked)

    def test_low_scoring_form_either_side_is_kept(self):
        blocked, _ = btts_soccerbase._combined_blanking_run_btts_no_veto(
            [(1, 0)] * 10, [(1, 1)] * 10
        )
        self.assertFalse(blocked)

    def test_short_sample_never_trips_the_veto(self):
        # 5 blanks but only 4 away games in-window => guard blocks the veto.
        blocked, _ = btts_soccerbase._combined_blanking_run_btts_no_veto(
            [(0, 1)] * 5 + [(1, 1)] * 5, [(0, 1)] * 4
        )
        self.assertFalse(blocked)

    def test_empty_form_never_trips_the_veto(self):
        self.assertFalse(btts_soccerbase._combined_blanking_run_btts_no_veto(None, None)[0])
        self.assertFalse(btts_soccerbase._combined_blanking_run_btts_no_veto([], [])[0])


class ConflictResolverTests(unittest.TestCase):
    """resolve_git_conflicts.py must union-merge the append-only data files.

    A conflicted `git pull --rebase --autostash` used to leave markers in
    prediction_history.json / manual_results.csv; committing them wiped history
    on 2026-11-07. These lock in the union behaviour that replaced that.
    """

    def test_history_union_keeps_both_sides_and_prefers_the_settled_copy(self):
        shared = {"date": "2026-09-11", "type": "home_win", "home_team": "A",
                  "away_team": "B", "prediction": "home_win", "recorded_at": "t1"}
        ours = json.dumps({"home_win": [{**shared, "result": "pending"}], "stats": {}})
        theirs = json.dumps({
            "home_win": [{**shared, "result": "win", "final_score": "2-0"}],
            "over_under": [{"date": "2026-09-12", "type": "over_under", "home_team": "C",
                            "away_team": "D", "prediction": "over", "recorded_at": "t2"}],
        })
        merged = json.loads(resolve_git_conflicts.merge_history_json(ours, theirs))
        self.assertEqual(len(merged["home_win"]), 1)
        self.assertEqual(merged["home_win"][0]["result"], "win")
        self.assertEqual(len(merged["over_under"]), 1)
        self.assertIn("stats", merged)

    def test_results_union_keeps_every_row_and_fills_the_score(self):
        ours = "date,home_team,away_team,score\n2026-09-11,A,B,\n"
        theirs = ("date,home_team,away_team,score\n2026-09-11,A,B,2-0\n"
                  "2026-09-12,C,D,1-0\n")
        rows = resolve_git_conflicts.merge_results_csv(ours, theirs).strip().splitlines()
        self.assertEqual(rows[0], "date,home_team,away_team,score")
        self.assertEqual(len(rows), 3)
        self.assertIn("2026-09-11,A,B,2-0", rows)
        self.assertIn("2026-09-12,C,D,1-0", rows)

    def test_marker_split_recovers_both_sides(self):
        conflicted = "head\n<<<<<<< ours\nX\n=======\nY\n>>>>>>> theirs\ntail\n"
        ours, theirs = resolve_git_conflicts.split_markers(conflicted)
        self.assertEqual(ours, "head\nX\ntail\n")
        self.assertEqual(theirs, "head\nY\ntail\n")

    def test_regenerable_boards_and_unknown_files_are_classified(self):
        self.assertTrue(resolve_git_conflicts.is_regenerable("ou_telegram.txt"))
        self.assertTrue(resolve_git_conflicts.is_regenerable("curated.json"))
        self.assertFalse(resolve_git_conflicts.is_regenerable("app.py"))


class OddsValueGateTests(unittest.TestCase):
    """The value gate: real per-fixture odds -> publish only genuine +EV picks.

    Every engine used to select on model probability alone, so an 82% pick priced
    at 1.12 (implied 89%) still shipped and lost. These lock in the matching,
    parsing and gating that supply the missing market-price half.
    """

    DATE = "2026-12-09"

    def _fixtures(self):
        return {"response": [
            {"fixture": {"id": 1001, "date": "2026-12-09T19:45:00+00:00"},
             "teams": {"home": {"name": "Manchester City"}, "away": {"name": "Brighton"}}},
            {"fixture": {"id": 1002, "date": "2026-12-09T20:00:00+00:00"},
             "teams": {"home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}}},
        ]}

    def _bet(self, name, *values):
        return {"name": name, "values": [{"value": v, "odd": str(o)} for v, o in values]}

    def _odds(self):
        return {"response": [
            {"fixture": {"id": 1001}, "bookmakers": [{"bets": [
                self._bet("Match Winner", ("Home", 1.50), ("Draw", 4.00), ("Away", 6.00)),
                self._bet("Both Teams to Score", ("Yes", 1.80), ("No", 1.90)),
                self._bet("Goals Over/Under", ("Over 2.5", 1.70), ("Under 2.5", 2.10)),
                self._bet("Team Goals Home Over/Under", ("Over 0.5", 1.15)),
            ]}]},
            {"fixture": {"id": 1002}, "bookmakers": [{"bets": [
                self._bet("Match Winner", ("Home", 2.20), ("Draw", 3.40), ("Away", 3.10)),
            ]}]},
        ]}

    def test_team_name_matching_is_conservative(self):
        self.assertTrue(odds.teams_match("man city", "manchester city"))
        self.assertFalse(odds.teams_match("man city", "man united"))
        # Alias resolves the Soccerbase short form onto the API name.
        self.assertEqual(odds._resolve_alias("Man City"), "Manchester City")

    def test_classify_bet_maps_the_four_markets(self):
        self.assertEqual(odds.classify_bet("Match Winner", "Home"), odds.HOME_WIN)
        self.assertIsNone(odds.classify_bet("Match Winner", "Draw"))
        self.assertEqual(odds.classify_bet("Both Teams to Score", "Yes"), odds.BTTS_YES)
        self.assertEqual(odds.classify_bet("Both Teams to Score", "No"), odds.BTTS_NO)
        self.assertEqual(odds.classify_bet("Goals Over/Under", "Over 2.5"), odds.OVER25_OVER)
        self.assertEqual(odds.classify_bet("Goals Over/Under", "Under 2.5"), odds.OVER25_UNDER)
        # Team totals must win over the whole-match block ("team goals" + home side).
        self.assertEqual(odds.classify_bet("Team Goals Home Over/Under", "Over 0.5"), odds.OO05_HOME)
        self.assertIsNone(odds.classify_bet("Corners Over/Under", "Over 9.5"))

    def test_parse_odds_joins_fixtures_and_aggregates_bookmakers(self):
        payload = {"response": [{"fixture": {"id": 1001}, "bookmakers": [
            {"bets": [self._bet("Match Winner", ("Home", 1.60))]},
            {"bets": [self._bet("Match Winner", ("Home", 1.80))]},
        ]}]}
        records = odds.parse_odds(self._fixtures(), payload, agg="mean")
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec["home"], "Manchester City")
        self.assertEqual(rec["home_norm"], "manchester city")
        self.assertAlmostEqual(rec["odds"]["home_win"], 1.70, places=2)

    def test_book_lookup_refuses_ambiguous_or_missing_matches(self):
        book = odds.OddsBook(odds.parse_odds(self._fixtures(), self._odds()))
        self.assertEqual(book.odds_for(self.DATE, "Man City", "Brighton", "home_win"), 1.50)
        # Different club on the same date -> no match, not a neighbouring price.
        self.assertIsNone(book.odds_for(self.DATE, "Everton", "Brighton", "home_win"))
        # Two identical fixtures would be ambiguous -> refuse both.
        dup = odds.parse_odds(self._fixtures(), self._odds())
        book2 = odds.OddsBook(dup + dup)
        self.assertIsNone(book2.odds_for(self.DATE, "Arsenal", "Chelsea", "home_win"))

    def test_gate_keeps_only_picks_that_beat_the_price(self):
        book = odds.OddsBook(odds.parse_odds(self._fixtures(), self._odds()))
        items = [
            {"match": {"date": self.DATE, "home": "Man City", "away": "Brighton"}, "prob": 70.0},  # +3.33 vs 66.67
            {"match": {"date": self.DATE, "home": "Arsenal", "away": "Chelsea"}, "prob": 60.0},    # 45.45 implied, +14.5
            {"match": {"date": self.DATE, "home": "Everton", "away": "Brighton"}, "prob": 70.0},   # no odds
        ]
        extract = lambda it: (it["match"]["date"], it["match"]["home"], it["match"]["away"], it["prob"])

        kept = odds.gate_items(items, book, odds.HOME_WIN, extract, require=True)
        self.assertEqual([i["match"]["home"] for i in kept], ["Man City", "Arsenal"])
        self.assertEqual(kept[0]["odds"], 1.50)
        self.assertEqual(kept[0]["edge_pct"], 3.33)

        # A pick whose model prob does NOT clear the price is dropped.
        weak = [{"match": {"date": self.DATE, "home": "Man City", "away": "Brighton"}, "prob": 68.0}]
        self.assertEqual(odds.gate_items(weak, book, odds.HOME_WIN, extract, require=True), [])

        # require=False keeps the unpriced pick, but only the value pick is annotated.
        kept_loose = odds.gate_items(items, book, odds.HOME_WIN, extract, require=False)
        self.assertEqual(len(kept_loose), 3)
        self.assertNotIn("odds", kept_loose[2])

    def test_disabled_gate_is_a_passthrough(self):
        with patch.object(odds, "ODDS_ENABLED", False):
            items = [{"match": {"date": self.DATE, "home": "X", "away": "Y"}, "prob": 1.0}]
            self.assertEqual(odds.gate_items(items, odds.OddsBook(), odds.HOME_WIN, lambda i: None), items)

    def test_price_edge_label(self):
        self.assertEqual(prediction_tracker.format_price_edge(1.75, 4.2), "@1.75 (+4.2% edge)")
        self.assertEqual(prediction_tracker.format_price_edge(2.0), "@2")
        self.assertEqual(prediction_tracker.format_price_edge(None, 4.2), "")


if __name__ == "__main__":
    unittest.main()
