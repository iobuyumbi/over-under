"""Regression coverage for result tracking and source-selection fixes."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import backtest_shot_luck
import basketball_data
import basketball_q4_under
import btts_soccerbase
import calibration
import collect_flashscore_stats
import config
import fetch_results
import generate_weekly_report
import oo05_soccerbase
import over25_soccerbase
import prediction_tracker
import resolve_git_conflicts
import scraping
import send_daily_telegram
import send_local_telegram
import site_crosscheck
import build_telegram_daily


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

    def test_football_lanes_record_the_model_probability(self):
        """Home Win, Over/Under 2.5 and OO05 must persist ``prob`` so they can be
        audited and probability-banded like BTTS and the basketball lanes."""
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "HISTORY_FILE", "history.json"), \
                     patch.object(prediction_tracker, "is_statistical_block_only", return_value=False):
                    prediction_tracker.record_predictions(
                        "2026-09-11",
                        home_win_picks=[{
                            "home": "Home", "away": "Away", "league": "Test League",
                            "confidence": "qualified", "prob": 93.4,
                        }],
                        over_under_picks=[{
                            "home": "Home", "away": "Away", "league": "Test League",
                            "prediction": "under", "confidence": "qualified", "prob": 61.2,
                        }],
                        oo05_picks=[{
                            "home": "Home", "away": "Away", "league": "Test League",
                            "prediction": "home_team_goals", "confidence": "qualified", "prob": 88.7,
                        }],
                    )
                    history = prediction_tracker.load_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(history["home_win"][0]["prob"], 93.4)
        self.assertEqual(history["over_under"][0]["prob"], 61.2)
        self.assertEqual(history["oo05"][0]["prob"], 88.7)

    def test_yesterday_telegram_block_includes_every_settled_pick_by_default(self):
        results = ["first", "second", "third"]
        with patch.object(
            prediction_tracker,
            "get_yesterday_results",
            return_value=("2026-09-10", results, {"wins": 3, "losses": 0, "pushes": 0, "pending": 0}),
        ):
            block = prediction_tracker.build_telegram_yesterday_block()
        self.assertEqual([line for line in block if line in results], results)


class CalibrationTests(unittest.TestCase):
    """A model probability must be re-mapped onto the rate its band delivered."""

    def _rows(self, prob, wins, losses):
        return ([{"prob": prob, "result": "win"} for _ in range(wins)] +
                [{"prob": prob, "result": "loss"} for _ in range(losses)])

    def test_thin_history_leaves_the_probability_untouched(self):
        rows = self._rows(92.0, 4, 1)
        self.assertEqual(calibration.fit_curve(rows), [])
        self.assertEqual(calibration.calibrate(92.0, []), 92.0)

    def test_high_bands_are_pulled_down_to_their_realised_rate(self):
        # The lane claims 92% and 97% but settles at 60% and 84%.
        rows = self._rows(92.0, 18, 12) + self._rows(97.0, 21, 4)
        curve = calibration.fit_curve(rows)
        self.assertTrue(curve)
        self.assertAlmostEqual(calibration.calibrate(92.0, curve), 60.0, places=1)
        self.assertAlmostEqual(calibration.calibrate(97.0, curve), 84.0, places=1)

    def test_an_inversion_is_pooled_flat(self):
        # 85-90% wins 75% while 95-100% wins 25%: the curve must still rise,
        # so the two bands are pooled into one flat 58.3% step.
        rows = self._rows(85.0, 30, 10) + self._rows(97.0, 5, 15)
        curve = calibration.fit_curve(rows)
        rates = [rate for _lo, _hi, rate, _n in curve]
        self.assertEqual(rates, sorted(rates))
        self.assertEqual(len(curve), 1)
        self.assertAlmostEqual(calibration.calibrate(85.0, curve), calibration.calibrate(97.0, curve))

    def test_well_calibrated_lane_keeps_its_probability(self):
        rows = self._rows(96.0, 47, 3) + self._rows(92.0, 21, 4)
        curve = calibration.fit_curve(rows)
        self.assertAlmostEqual(calibration.calibrate(96.0, curve), 94.0, places=1)


class FixtureDedupTests(unittest.TestCase):
    """A fixture published on nearby dates (or under two spellings) is one bet."""

    def _record(self, date_str, picks, key):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "HISTORY_FILE", "history.json"), \
                     patch.object(prediction_tracker, "is_statistical_block_only", return_value=False):
                    first = prediction_tracker.record_predictions(date_str[0], **{key: [picks[0]]})
                    second = prediction_tracker.record_predictions(date_str[1], **{key: [picks[1]]})
                    history = prediction_tracker.load_history()
            finally:
                os.chdir(old_cwd)
        return first, second, history

    def test_consecutive_day_duplicate_is_recorded_once(self):
        base = {"home": "Ajax", "away": "Getafe", "league": "Test League",
                "confidence": "qualified"}
        first, second, history = self._record(
            ("2026-12-17", "2026-12-18"),
            [{**base, "date": "2026-12-17"}, {**base, "date": "2026-12-18"}],
            "home_win_picks",
        )
        self.assertEqual(first["added"], 1)
        self.assertEqual(second["added"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(len(history["home_win"]), 1)

    def test_rematch_outside_window_is_kept(self):
        base = {"home": "Ajax", "away": "Getafe", "league": "Test League",
                "confidence": "qualified"}
        first, second, history = self._record(
            ("2026-12-12", "2026-12-20"),
            [{**base, "date": "2026-12-12"}, {**base, "date": "2026-12-20"}],
            "home_win_picks",
        )
        self.assertEqual(first["added"], 1)
        self.assertEqual(second["added"], 1)
        self.assertEqual(len(history["home_win"]), 2)

    def test_same_day_spelling_variant_is_deduplicated(self):
        first, second, history = self._record(
            ("2026-12-17", "2026-12-17"),
            [{"home": "St. Truiden", "away": "Genk", "league": "Test League",
              "confidence": "qualified", "date": "2026-12-17"},
             {"home": "St Truiden", "away": "Genk", "league": "Test League",
              "confidence": "qualified", "date": "2026-12-17"}],
            "home_win_picks",
        )
        self.assertEqual(second["added"], 0)
        self.assertEqual(len(history["home_win"]), 1)

    def test_opposite_over_under_sides_are_both_kept(self):
        first, second, history = self._record(
            ("2026-12-17", "2026-12-18"),
            [{"home": "Home", "away": "Away", "league": "Test League",
              "confidence": "qualified", "prediction": "over", "date": "2026-12-17"},
             {"home": "Home", "away": "Away", "league": "Test League",
              "confidence": "qualified", "prediction": "under", "date": "2026-12-18"}],
            "over_under_picks",
        )
        self.assertEqual(first["added"], 1)
        self.assertEqual(second["added"], 1)
        self.assertEqual(len(history["over_under"]), 2)

    def test_dedupe_history_collapses_cross_day_duplicates_keeping_settled(self):
        history = {
            "home_win": [
                {"date": "2026-12-17", "type": "home_win", "home_team": "Ajax",
                 "away_team": "Getafe", "result": "pending",
                 "recorded_at": "2026-12-17T01:00:00"},
                {"date": "2026-12-18", "type": "home_win", "home_team": "Ajax",
                 "away_team": "Getafe", "result": "loss",
                 "recorded_at": "2026-12-18T01:00:00"},
            ],
            "over_under": [], "btts": [], "oo05": [],
        }
        cleaned, stats = prediction_tracker.dedupe_history(history=history, save=False)
        self.assertEqual(len(cleaned["home_win"]), 1)
        self.assertEqual(cleaned["home_win"][0]["result"], "loss")
        self.assertEqual(stats["home_win_removed"], 1)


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

    def test_elite_picks_get_a_combined_slate_above_the_market_tables(self):
        hw = (
            "  1. Saints vs Holywell\n"
            "     League: Welsh Premier\n"
            "     Pick: Home Win · High confidence (92.9%)\n"
            "     Category:\n"
            "       • Tier: 🎯 Elite (90%+ scenario)\n"
            "  2. Gamma vs Delta\n"
            "     League: Other League\n"
            "     Pick: Home Win · Medium confidence (60.0%)\n"
            "     Category:\n"
            "       • Tier: ✅ Solid\n"
        )
        board = build_telegram_daily.build_vip_board("2026-09-11", "", "", hw, "")
        # The Elite pick is its own tier, not folded into "Solid"...
        self.assertIn("🎯 ELITE PICKS · COMBINED  (1)", board)
        self.assertIn("Saints vs Holywell", board)
        self.assertIn("92.9%", board)
        # ...and the combined slate is the headline, above the per-market table.
        self.assertLess(board.index("🎯 ELITE PICKS · COMBINED"),
                        board.index("🏠 HOME WIN"))

    def test_elite_slate_says_none_when_no_lane_qualifies(self):
        hw = (
            "  1. Saints vs Holywell\n"
            "     League: Welsh Premier\n"
            "     Pick: Home Win · High confidence (92.9%)\n"
            "     Category:\n"
            "       • Tier: ✅ Solid\n"
        )
        board = build_telegram_daily.build_vip_board("2026-09-11", "", "", hw, "")
        self.assertIn("🎯 ELITE PICKS · COMBINED  (0)", board)
        self.assertIn("— none qualify today", board)

    def test_sure_slate_selects_the_proven_bands(self):
        bb_q4 = (
            "🔥 Premium (2)\n"
            "Alpha W vs Beta W · Q4U 51.0 · 96.3%\n"
            "Gamma W vs Delta W · Q4U 43.0 · 85.0%\n"
        )
        bb_hw = (
            "🔥 Premium (2)\n"
            "Epsilon W vs Zeta W · BB-HW · 87.4% · 2026-12-31\n"
            "Eta W vs Theta W · BB-HW · 74.0% · 2026-12-31\n"
        )
        board = build_telegram_daily.build_vip_board(
            "2026-12-31", "", "", "", "", bb_hw_body=bb_hw, bb_q4_body=bb_q4)
        self.assertIn("💎 SURE PICKS · 100% BAND  (2)", board)
        # The Q4 51 @96% and the 87% Home Win clear the proven bands...
        self.assertIn("Alpha W vs Beta W", board)
        self.assertIn("Epsilon W vs Zeta W", board)
        # ...the sub-band rows (85% Q4, 74% Home Win) stay out of the SURE list.
        sure_block = board.split("🎯 ELITE PICKS")[0]
        self.assertNotIn("Gamma W vs Delta W", sure_block)
        self.assertNotIn("Eta W vs Theta W", sure_block)

    def test_sure_slate_leads_the_board(self):
        bb_q4 = "🔥 Premium (1)\nAlpha W vs Beta W · Q4U 51.0 · 96.3%\n"
        board = build_telegram_daily.build_vip_board(
            "2026-12-31", "", "", "", "", bb_q4_body=bb_q4)
        self.assertLess(board.index("💎 SURE PICKS"),
                        board.index("🎯 ELITE PICKS"))

    def test_sure_slate_says_none_when_no_band_qualifies(self):
        bb_q4 = "🔥 Premium (1)\nGamma W vs Delta W · Q4U 43.0 · 85.0%\n"
        board = build_telegram_daily.build_vip_board(
            "2026-12-31", "", "", "", "", bb_q4_body=bb_q4)
        self.assertIn("💎 SURE PICKS · 100% BAND  (0)", board)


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


class OverUnderDataHardeningTests(unittest.TestCase):
    """Structural hardening (2026-12-19): both Over and Under 2.5 now require a
    minimum data volume per side (both windows) and cap how far thin data may
    relax the min rule-score bar. These are volume/quality floors, not momentum
    or streak filters (which caused the earlier Over regression).
    """

    FULL = [(1, 1)] * 6

    def test_volume_gate_blocks_shallow_venue_window(self):
        # Home side has only 3 venue games despite a full overall window.
        self.assertFalse(over25_soccerbase.ou_data_volume_ok(
            [(1, 1)] * 3, self.FULL, self.FULL, self.FULL
        ))

    def test_volume_gate_blocks_shallow_overall_window(self):
        # Home overall window is shallow even though venue form is full.
        self.assertFalse(over25_soccerbase.ou_data_volume_ok(
            self.FULL, self.FULL, [(1, 1)] * 3, self.FULL
        ))

    def test_volume_gate_passes_at_the_floor(self):
        four = [(1, 1)] * over25_soccerbase.OU_MIN_DATA_GAMES
        self.assertTrue(over25_soccerbase.ou_data_volume_ok(
            four, four, four, four
        ))

    def test_thin_data_gap_is_capped(self):
        # Previously the gap could reach 4 (dq=2); it is now capped.
        self.assertEqual(
            over25_soccerbase.ou_thin_data_gap(2),
            over25_soccerbase.OU_THIN_DATA_SCORE_GAP_CAP,
        )
        self.assertEqual(
            over25_soccerbase.ou_thin_data_gap(0),
            over25_soccerbase.OU_THIN_DATA_SCORE_GAP_CAP,
        )

    def test_thin_data_gap_zero_when_full(self):
        self.assertEqual(over25_soccerbase.ou_thin_data_gap(6), 0)

    def test_min_score_cannot_fall_below_base_minus_cap(self):
        # Strong-league Over base bar is MAX_OVER_SCORE - 4 (= 11 of 15). With the
        # gap capped at 2, a fully thin sample can only fall to 9, not the old 6.
        base_over_min = over25_soccerbase.MAX_OVER_SCORE - 4
        floor = max(6, base_over_min - over25_soccerbase.ou_thin_data_gap(0))
        self.assertEqual(floor, base_over_min - over25_soccerbase.OU_THIN_DATA_SCORE_GAP_CAP)
        self.assertGreater(floor, 6)


class OverRecentOver15GateTests(unittest.TestCase):
    """Both sides' last 6 OVERALL matches must each have >= 2 goals (over 1.5)."""

    def test_all_six_over_15_matches_pass(self):
        form = [(1, 1), (2, 0), (3, 1), (1, 2), (2, 2), (0, 2)]
        self.assertTrue(over25_soccerbase._team_over15_every_recent_match(form))

    def test_a_single_low_scoring_match_fails(self):
        form = [(1, 1), (2, 0), (3, 1), (1, 2), (2, 2), (1, 0)]
        self.assertFalse(over25_soccerbase._team_over15_every_recent_match(form))

    def test_only_the_last_six_are_considered(self):
        form = [(1, 1), (2, 0), (3, 1), (1, 2), (2, 2), (0, 2), (0, 0)]
        self.assertTrue(over25_soccerbase._team_over15_every_recent_match(form))

    def test_thin_data_cannot_prove_the_trend(self):
        form = [(1, 1), (2, 0), (3, 1)]
        self.assertFalse(over25_soccerbase._team_over15_every_recent_match(form))

    def test_under35_all_six_low_scoring_matches_pass(self):
        form = [(1, 1), (0, 2), (1, 0), (2, 1), (0, 0), (1, 2)]  # totals 2,2,1,3,0,3
        self.assertTrue(over25_soccerbase._team_under35_every_recent_match(form))

    def test_under35_a_four_goal_match_fails(self):
        form = [(1, 1), (0, 2), (1, 0), (2, 2), (0, 0), (1, 2)]  # 4-goal game fails
        self.assertFalse(over25_soccerbase._team_under35_every_recent_match(form))

    def test_under35_thin_data_cannot_prove_the_trend(self):
        self.assertFalse(over25_soccerbase._team_under35_every_recent_match([(1, 1), (0, 2)]))

    def test_venue_form_reuses_the_same_over15_helper(self):
        form_ok = [(1, 1), (2, 0), (3, 1), (1, 2), (2, 2), (0, 2)]
        form_bad = [(1, 1), (2, 0), (3, 1), (1, 2), (2, 2), (1, 0)]
        self.assertTrue(over25_soccerbase._team_over15_every_recent_match(form_ok))
        self.assertFalse(over25_soccerbase._team_over15_every_recent_match(form_bad))

    def test_default_is_strict_five_of_six_still_fails(self):
        form = [(1, 1), (2, 0), (3, 1), (1, 2), (2, 2), (1, 0)]  # 5 of 6 over 1.5
        self.assertFalse(over25_soccerbase._team_over15_every_recent_match(form))

    def test_min_hits_valve_relaxes_to_five_of_six(self):
        form = [(1, 1), (2, 0), (3, 1), (1, 2), (2, 2), (1, 0)]
        with patch.object(over25_soccerbase, "OVER_LAST6_MIN_HITS", 5):
            self.assertTrue(over25_soccerbase._team_over15_every_recent_match(form))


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


class FlashscoreStatsTests(unittest.TestCase):
    DAY_FEED = (
        "ZA\u00f7ENGLAND: Premier League\u00ac~"
        "AA\u00f7abc\u00acAE\u00f7Arsenal\u00acAF\u00f7Hull\u00acAG\u00f74\u00acAH\u00f72\u00acAB\u00f73\u00ac~"
        "AA\u00f7def\u00acAE\u00f7Chelsea\u00acAF\u00f7Fulham\u00acAG\u00f71\u00acAH\u00f71\u00acAB\u00f73\u00ac~"
        "ZA\u00f7SPAIN: LaLiga\u00ac~"
        "AA\u00f7ghi\u00acAE\u00f7Real\u00acAF\u00f7Barca\u00acAG\u00f72\u00acAH\u00f71\u00acAB\u00f73\u00ac"
    )
    STATS_FEED = (
        "SE\u00f7Match\u00ac~SF\u00f7Top stats\u00ac~"
        "SD\u00f712\u00acSG\u00f7Ball possession\u00acSH\u00f758%\u00acSI\u00f742%\u00ac~"
        "SD\u00f734\u00acSG\u00f7Total shots\u00acSH\u00f720\u00acSI\u00f75\u00ac~"
        "SE\u00f71st Half\u00ac~"
        "SD\u00f734\u00acSG\u00f7Total shots\u00acSH\u00f710\u00acSI\u00f71\u00ac"
    )

    def test_day_feed_carries_league_onto_each_match(self):
        cards = collect_flashscore_stats.parse_day_feed(self.DAY_FEED)
        self.assertEqual(len(cards), 3)
        self.assertEqual(cards[0]["league"], "ENGLAND: Premier League")
        self.assertEqual(cards[1]["league"], "ENGLAND: Premier League")
        self.assertEqual(cards[2]["league"], "SPAIN: LaLiga")
        self.assertEqual(cards[0]["home_goals"], 4)
        self.assertEqual(cards[0]["status"], "3")

    def test_stats_feed_splits_periods_and_strips_percent(self):
        stats = collect_flashscore_stats.parse_stats(self.STATS_FEED)
        self.assertEqual(stats["Match"]["Ball possession"], (58, 42))
        self.assertEqual(stats["Match"]["Total shots"], (20, 5))
        self.assertEqual(stats["1st Half"]["Total shots"], (10, 1))

    def test_stored_ids_are_skipped_on_re_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            db = os.path.join(directory, "stats.db")
            conn = collect_flashscore_stats.open_db(db)
            card = {"match_id": "abc", "league": "L", "home_team": "A",
                    "away_team": "B", "home_goals": 1, "away_goals": 0}
            collect_flashscore_stats.store_match(conn, "2026-12-11", card,
                                                 {"Match": {"Total shots": (3, 1)}})
            conn.commit()
            self.assertIn("abc", collect_flashscore_stats.stored_ids(conn))
            conn.close()


class ShotLuckBacktestTests(unittest.TestCase):
    """The shot-luck back-test must measure the signal without hindsight."""

    # Home plays three matches before the fixture being predicted, then the
    # fixture itself and a later match -- neither of which may leak in.
    MATCHES = [
        {"date": "2026-12-01", "home_team": "Home", "away_team": "X",
         "home_goals": 1, "away_goals": 0, "home_shots": 10, "away_shots": 5,
         "home_sot": 5, "away_sot": 2},
        {"date": "2026-12-03", "home_team": "Y", "away_team": "Home",
         "home_goals": 0, "away_goals": 1, "home_shots": 8, "away_shots": 9,
         "home_sot": 3, "away_sot": 4},
        {"date": "2026-12-05", "home_team": "Home", "away_team": "Z",
         "home_goals": 0, "away_goals": 1, "home_shots": 14, "away_shots": 6,
         "home_sot": 7, "away_sot": 2},
        {"date": "2026-12-10", "home_team": "Home", "away_team": "W",
         "home_goals": 9, "away_goals": 0, "home_shots": 30, "away_shots": 1,
         "home_sot": 20, "away_sot": 0},
        {"date": "2026-12-12", "home_team": "Home", "away_team": "V",
         "home_goals": 9, "away_goals": 0, "home_shots": 30, "away_shots": 1,
         "home_sot": 20, "away_sot": 0},
    ]

    def test_expected_goals_prefers_shots_on_target(self):
        self.assertAlmostEqual(backtest_shot_luck.expected_goals(None, 10), 3.2)
        self.assertAlmostEqual(backtest_shot_luck.expected_goals(20, None), 2.2)
        self.assertIsNone(backtest_shot_luck.expected_goals(None, None))

    def test_team_luck_uses_only_past_matches(self):
        index = backtest_shot_luck.build_team_index(self.MATCHES)
        luck = backtest_shot_luck.team_luck(index, "Home", "2026-12-10")
        self.assertEqual(luck["matches"], 3)
        self.assertEqual(luck["goals"], 2)
        expected = (5 + 4 + 7) * backtest_shot_luck.SOT_TO_GOAL
        self.assertAlmostEqual(luck["expected"], round(expected, 2))
        self.assertLess(luck["luck"], 0)

    def test_team_luck_needs_enough_matches(self):
        index = backtest_shot_luck.build_team_index(self.MATCHES)
        self.assertIsNone(backtest_shot_luck.team_luck(index, "W", "2026-12-10"))

    def test_build_team_index_orients_stats_per_side(self):
        index = backtest_shot_luck.build_team_index(self.MATCHES)
        # Y hosted Home 0-1: from Y's own point of view it scored 0.
        self.assertEqual(index["y"][0]["gf"], 0)
        self.assertEqual(index["home"][1]["gf"], 1)  # Home scored 1 as the away side

    def test_alignment_maps_each_market_to_its_regression_direction(self):
        due, lucky = {"luck_pm": -0.5}, {"luck_pm": 0.5}
        a = backtest_shot_luck.alignment
        self.assertTrue(a("over_under", "over", due, due))
        self.assertFalse(a("over_under", "over", lucky, lucky))
        self.assertTrue(a("over_under", "under", lucky, lucky))
        self.assertTrue(a("btts", "yes", due, due))
        self.assertTrue(a("btts", "no", lucky, lucky))
        self.assertTrue(a("oo05", "home_team_goals", due, lucky))
        self.assertFalse(a("oo05", "home_team_goals", lucky, due))
        self.assertTrue(a("oo05", "away_team_goals", lucky, due))
        self.assertTrue(a("home_win", None, due, lucky))
        self.assertFalse(a("home_win", None, lucky, due))
        self.assertIsNone(a("mystery", None, due, due))

    def test_evaluate_joins_picks_to_prior_shot_history(self):
        matches = []
        for day in ("01", "03", "05"):
            matches.append({
                "date": f"2026-12-{day}", "home_team": "Alpha", "away_team": "Beta",
                "home_goals": 1, "away_goals": 1, "home_shots": 10, "away_shots": 10,
                "home_sot": 5, "away_sot": 5,
            })
        index = backtest_shot_luck.build_team_index(matches)
        history = {"oo05": [{"date": "2026-12-10", "home_team": "Alpha",
                             "away_team": "Beta", "prediction": "home_team_goals",
                             "result": "win"}]}
        per_market, _ = backtest_shot_luck.evaluate(history, index)
        # Alpha: 3 goals on 15 shots on target (expected 4.8) -> due to score,
        # so the over-0.5 pick is aligned and the win lands in that bucket.
        self.assertEqual(per_market["oo05"]["usable"], 1)
        self.assertEqual(per_market["oo05"]["aligned"]["win"], 1)

    def test_evaluate_excludes_picks_without_shot_history(self):
        index = backtest_shot_luck.build_team_index(self.MATCHES)
        history = {"oo05": [{"date": "2026-12-10", "home_team": "Gamma",
                             "away_team": "Delta", "prediction": "home_team_goals",
                             "result": "win"}]}
        per_market, _ = backtest_shot_luck.evaluate(history, index)
        self.assertEqual(per_market["oo05"]["usable"], 0)
        self.assertEqual(per_market["oo05"]["no_history"], 1)

    def test_two_prop_z_signs_and_guards(self):
        self.assertGreater(backtest_shot_luck.two_prop_z(60, 100, 40, 100), 0)
        self.assertLess(backtest_shot_luck.two_prop_z(30, 100, 50, 100), 0)
        self.assertAlmostEqual(backtest_shot_luck.two_prop_z(50, 100, 50, 100), 0.0)
        self.assertIsNone(backtest_shot_luck.two_prop_z(1, 0, 1, 0))

    def test_team_names_match_loosely_but_not_across_clubs(self):
        self.assertEqual(backtest_shot_luck.normalize_team("Hamburger SV"), "hamburger sv")
        self.assertTrue(backtest_shot_luck.teams_match("Hamburg", "Hamburger SV"))
        self.assertFalse(backtest_shot_luck.teams_match("Arsenal", "Aston Villa"))


class HomeWinTeamBlockTests(unittest.TestCase):
    """Home-win team blocks must be market-scoped and name-precise."""

    ENTRIES = [
        {"name": "inter milan", "aliases": ["inter", "internazionale"]},
        {"name": "real madrid", "aliases": []},
        {"name": "independiente del valle", "aliases": ["independiente d v"]},
    ]

    def setUp(self):
        patcher = patch.object(prediction_tracker, "BLOCKED_HOME_WIN_TEAMS", self.ENTRIES)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.blocked = prediction_tracker.is_blocked_home_win_team
        self.static_match = prediction_tracker.is_static_blocked_match

    def test_listed_clubs_are_blocked(self):
        self.assertTrue(self.blocked("Inter"))
        self.assertTrue(self.blocked("Real Madrid"))
        self.assertFalse(self.blocked("Arsenal"))
        self.assertFalse(self.blocked("Real Sociedad"))

    def test_ambiguous_short_name_does_not_catch_other_clubs(self):
        self.assertFalse(self.blocked("Inter Miami CF"))
        self.assertFalse(self.blocked("Internacional"))
        self.assertFalse(self.blocked("FC Inter"))
        self.assertFalse(self.blocked("Independiente"))

    def test_aliases_cover_the_names_the_engine_actually_stores(self):
        # blacklist.json is edited with everyday club names, but the engine
        # stores shortened forms for some of them ("Independiente d V").
        self.assertTrue(self.blocked("Independiente d V"))
        self.assertTrue(self.blocked("Independiente del Valle"))
        self.assertTrue(self.blocked("Internazionale"))

    def test_block_applies_to_home_win_only(self):
        self.assertTrue(self.static_match(
            "Real Madrid", "Getafe", "Spanish La Liga",
            market=prediction_tracker.MARKET_HOME_WIN))
        self.assertFalse(self.static_match(
            "Real Madrid", "Getafe", "Spanish La Liga", market="over25"))
        self.assertFalse(self.static_match("Real Madrid", "Getafe", "Spanish La Liga"))

    def test_shipped_blacklist_lists_the_requested_clubs(self):
        # Read the shipped file directly: setUp patches the module attribute,
        # which would otherwise hide the real list.  Accept a club's display
        # name or any of its aliases, since some are stored shortened.
        shipped = prediction_tracker._load_blocked_home_win_teams()
        labels = set()
        for entry in shipped:
            labels.add(entry["name"])
            labels.update(entry["aliases"])
        for expected in ("real madrid", "atletico madrid", "real betis", "monaco",
                         "inter milan", "club brugge", "dynamo kyiv",
                         "rb salzburg", "maccabi tel aviv",
                         "independiente del valle", "shakhtar donetsk",
                         "juventus", "usm alger", "sepahan", "qarabag",
                         "thep can tho", "pogradeci", "palm city",
                         "hapoel tel aviv", "istanbul basaksehir",
                         "gokulam kerala"):
            self.assertIn(expected, labels)

    def test_caution_predicate_flags_club_list_only(self):
        self.assertTrue(prediction_tracker.is_home_win_team_blocked_fixture(
            {"home": "Real Madrid", "away": "Getafe", "league": "Spanish La Liga"}))
        self.assertFalse(prediction_tracker.is_home_win_team_blocked_fixture(
            {"home": "Arsenal", "away": "Getafe", "league": "Premier League"}))

    def test_blocked_home_win_pick_is_shown_in_a_caution_section(self):
        import home_win_soccerbase

        blocked = {
            "match": {"home": "Real Madrid", "away": "Getafe",
                      "date": "2026-12-20", "league": "Spanish La Liga"},
            "model": {"home_win_prob": 71, "confidence": "HIGH"},
        }
        report, *_ = home_win_soccerbase.build_report(
            [blocked], [], [], ["2026-12-20"], 1000, {},
            include_yesterday=False, include_header=False, include_footer=False)
        self.assertIn("Caution", report)
        self.assertIn("Real Madrid vs Getafe", report)
        self.assertIn("Not picked", report)

        clean = {
            "match": {"home": "Arsenal", "away": "Getafe",
                      "date": "2026-12-20", "league": "Premier League"},
            "model": {"home_win_prob": 71, "confidence": "HIGH"},
        }
        report2, *_ = home_win_soccerbase.build_report(
            [clean], [], [], ["2026-12-20"], 1000, {},
            include_yesterday=False, include_header=False, include_footer=False)
        self.assertNotIn("Caution", report2)


class HomeWinCupDropTests(unittest.TestCase):
    """Cup/European Home Win fixtures are hard-dropped from every lane."""

    def _run(self, league):
        import home_win_soccerbase as hw

        forms = [{"result": "W"}] * 6
        with patch.multiple(
            hw,
            get_team_form=Mock(return_value=forms),
            get_team_overall_form=Mock(return_value=forms),
            hw_data_volume_penalty=Mock(return_value=1.0),
            apply_home_win_algorithm=Mock(return_value=(["a"] * 10, [], {}, False)),
            get_team_strength=Mock(return_value=5.0),
            calculate_home_win_prob=Mock(return_value=70),
            get_confidence=Mock(return_value="HIGH"),
            hw_model_gate_passes=Mock(return_value=True),
            _h2h_home_win_blocked=Mock(return_value=(False, [], "")),
            _away_strength_veto=Mock(return_value=(False, "")),
            _draw_risk_veto=Mock(return_value=(False, "")),
            _home_draw_streak_veto=Mock(return_value=(False, "")),
            _away_clean_sheet_streak_veto=Mock(return_value=(False, "")),
            _last_home_match_veto=Mock(return_value=(False, "")),
            _overall_form_symmetry_veto=Mock(return_value=(False, "")),
            _cold_home_attack_away_pocket_veto=Mock(return_value=(False, "")),
            _leaky_home_hot_away_shootout_veto=Mock(return_value=(False, "")),
            _away_recent_road_wins_veto=Mock(return_value=(False, "")),
            non_league_reliability_veto=Mock(return_value=(False, "")),
            _opponent_concession_gate=Mock(return_value=(True, "ok")),
            hw_compute_confidence_score=Mock(return_value=0.9),
            hw_tier_from_confidence=Mock(return_value="qualified"),
            calculate_kelly=Mock(return_value=0.0),
            is_weak_roi_league=Mock(
                side_effect=lambda name, kws: (
                    kws is hw.HW_CUP_COMPETITION_KEYWORDS
                    and any(k in name.lower() for k in kws)
                )),
        ):
            match = {"league": league, "home_team": "H", "away_team": "A",
                     "home_team_id": 1, "away_team_id": 2}
            return hw.process_single_match(match, "2026-12-19")["data"]

    def test_cup_tie_is_dropped(self):
        import home_win_soccerbase

        self.assertTrue(home_win_soccerbase.HW_DROP_CUP_COMPETITIONS)
        data = self._run("FA Cup")
        self.assertTrue(data["cup_dropped"])
        self.assertIsNone(data["tier"])

    def test_domestic_tie_is_kept(self):
        data = self._run("Premier League")
        self.assertFalse(data["cup_dropped"])
        self.assertEqual(data["tier"], "qualified")


class HomeWinWatchlistGuardTests(unittest.TestCase):
    """Vetoed Home Win picks must never resurface in the 👀 Watchlist lane.

    The lane is retired by default (config.HW_ALLOW_WATCHLIST=False); tests
    that exercise its mechanics re-enable it explicitly.
    """

    def _pick(self, **overrides):
        import home_win_soccerbase as hw

        data = {
            "tier": None,
            "score": hw.MAX_HOME_WIN_SCORE - 2,
            "strong_favourite_override": False,
            "away_defence_gate": {"passed": True, "label": "ok"},
        }
        data.update(overrides)
        return data

    def _enable_watchlist(self):
        import home_win_soccerbase as hw

        hw.HW_ALLOW_WATCHLIST = True
        self.addCleanup(setattr, hw, "HW_ALLOW_WATCHLIST", False)

    def test_vetoed_high_score_pick_is_not_surfaced(self):
        import home_win_soccerbase as hw

        # Thep Can Tho shape: high rule score, but overall-form symmetry veto.
        data = self._pick(symmetry_veto=True, draw_risk_veto=True)
        self.assertTrue(hw._hw_pick_is_vetoed(data))
        self.assertIsNone(hw.hw_lane_for_pick(data))

    def test_watchlist_lane_is_retired_by_default(self):
        import home_win_soccerbase as hw

        # A shape that would be a Watchlist near-miss never surfaces when the
        # lane is off.
        self.assertIsNone(hw.hw_lane_for_pick(self._pick()))

    def test_unvetoed_near_miss_still_reaches_the_watchlist(self):
        import home_win_soccerbase as hw

        self._enable_watchlist()
        data = self._pick()  # score at the bar, no veto fired
        self.assertFalse(hw._hw_pick_is_vetoed(data))
        self.assertEqual(hw.hw_lane_for_pick(data), "watchlist")

    def test_low_score_unvetoed_pick_is_not_surfaced(self):
        import home_win_soccerbase as hw

        data = self._pick(score=hw.MAX_HOME_WIN_SCORE - 4)
        self.assertIsNone(hw.hw_lane_for_pick(data))

    def test_strong_favourite_override_waves_draw_risk_through(self):
        import home_win_soccerbase as hw

        self._enable_watchlist()
        data = self._pick(draw_risk_veto=True, strong_favourite_override=True)
        self.assertFalse(hw._hw_pick_is_vetoed(data))
        self.assertEqual(hw.hw_lane_for_pick(data), "watchlist")

    def test_qualified_pick_with_last_home_veto_is_kept(self):
        import home_win_soccerbase as hw

        self._enable_watchlist()
        data = self._pick(tier="qualified", last_home_veto=True)
        self.assertEqual(hw.hw_lane_for_pick(data), "qualified")

    def test_last_home_veto_no_longer_blocks_when_retired(self):
        import home_win_soccerbase as hw

        data = self._pick(tier="qualified", last_home_veto=True)
        self.assertEqual(hw.hw_lane_for_pick(data), "qualified")

    def test_symmetry_veto_is_no_longer_a_hard_block(self):
        import home_win_soccerbase as hw

        # 2026-12-30 veto audit: overall-form symmetry double-counted the score
        # bar + model gate and blocked winners, so it is no longer decisive.
        data = self._pick(symmetry_veto=True)
        self.assertFalse(hw._hw_pick_is_vetoed(data))

    def test_perfect_tier_is_its_own_lane(self):
        import home_win_soccerbase as hw

        self.assertEqual(hw.hw_lane_for_pick(self._pick(tier="perfect")), "perfect")


class BlockedTeamsReviewTests(unittest.TestCase):
    """The blocked-teams review releases a club only once it behaves."""

    def _rows(self, picks):
        import review_blocked_teams as rbt

        return {r["name"]: r for r in rbt.summarize_blocked_teams({"caution": picks})}

    def _pick(self, club, result, score=None, date="2026-12-01"):
        return {"date": date, "home_team": club, "away_team": "X",
                "result": result, "final_score": score}

    def test_club_above_the_bar_is_releasable(self):
        rows = self._rows([
            self._pick("Inter", "win", "2-0"),
            self._pick("Inter", "win", "1-0"),
            self._pick("Inter", "loss", "0-2"),
        ])
        self.assertEqual(rows["Inter"]["settled"], 3)
        self.assertTrue(rows["Inter"]["release_candidate"])

    def test_fifty_percent_is_not_enough(self):
        rows = self._rows([
            self._pick("Betis", "win", "2-0"),
            self._pick("Betis", "win", "1-0"),
            self._pick("Betis", "win", "3-1"),
            self._pick("Betis", "loss", "0-2"),
            self._pick("Betis", "loss", "1-2"),
            self._pick("Betis", "loss", "0-1"),
        ])
        self.assertEqual(rows["Betis"]["settled"], 6)
        self.assertEqual(rows["Betis"]["win_rate"], 0.5)
        self.assertFalse(rows["Betis"]["release_candidate"])

    def test_club_below_the_settled_floor_is_held(self):
        rows = self._rows([
            self._pick("Monaco", "win", "2-0"),
            self._pick("Monaco", "win", "3-1"),
        ])
        self.assertFalse(rows["Monaco"]["release_candidate"])

    def test_club_still_drawing_is_not_released(self):
        rows = self._rows([
            self._pick("Real Madrid", "win", "1-0"),
            self._pick("Real Madrid", "loss", "1-1"),
            self._pick("Real Madrid", "loss", "2-2"),
        ])
        self.assertEqual(rows["Real Madrid"]["draws"], 2)
        self.assertEqual(rows["Real Madrid"]["losses"], 0)
        self.assertFalse(rows["Real Madrid"]["release_candidate"])

    def test_pending_results_are_not_settled(self):
        rows = self._rows([self._pick("Juventus", "pending")])
        self.assertEqual(rows["Juventus"]["settled"], 0)
        self.assertEqual(rows["Juventus"]["pending"], 1)
        self.assertFalse(rows["Juventus"]["release_candidate"])

    def test_fixtures_before_the_block_date_do_not_count(self):
        import review_blocked_teams as rbt

        picks = [
            self._pick("Foo", "win", "2-0", date="2026-01-01"),
            self._pick("Foo", "win", "1-0", date="2026-01-02"),
            self._pick("Foo", "loss", "0-1", date="2026-12-20"),
        ]
        rows = {r["name"]: r for r in rbt.summarize_blocked_teams(
            {"caution": picks}, block_dates={"foo": "2026-12-20"}
        )}
        self.assertEqual(rows["Foo"]["settled"], 1)
        self.assertEqual(rows["Foo"]["wins"], 0)
        self.assertEqual(rows["Foo"]["losses"], 1)


class HomeWinAutoBlockTests(unittest.TestCase):
    """A failed published home-win pick writes an auto-block into blacklist.json."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "blacklist.json")
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({
                "blocked_home_win_teams": ["Inter Milan"],
            }, f)
        self._patcher = patch.object(
            prediction_tracker, "_blacklist_path", return_value=self.path
        )
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def _names(self):
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [e if isinstance(e, str) else e["name"]
                for e in data["blocked_home_win_teams"]], data

    def test_new_club_is_blocked_with_a_date_and_reason(self):
        self.assertTrue(prediction_tracker.block_home_win_team(
            "Pogradeci", reason="lost 0-1 vs X", blocked_on="2026-12-20"
        ))
        names, data = self._names()
        entry = next(e for e in data["blocked_home_win_teams"]
                     if isinstance(e, dict) and e["name"] == "Pogradeci")
        self.assertTrue(entry["auto"])
        self.assertEqual(entry["blocked_on"], "2026-12-20")
        self.assertIn("Inter Milan", names)

    def test_blocking_the_same_club_twice_is_a_no_op(self):
        self.assertTrue(prediction_tracker.block_home_win_team("Pogradeci"))
        self.assertFalse(prediction_tracker.block_home_win_team("Pogradeci"))
        names, _ = self._names()
        self.assertEqual(names.count("Pogradeci"), 1)

    def test_a_club_already_listed_by_name_is_not_clobbered(self):
        self.assertFalse(prediction_tracker.block_home_win_team("inter milan"))
        names, _ = self._names()
        self.assertEqual(names.count("Inter Milan"), 1)
        self.assertNotIn("inter milan", names)

    def test_unblock_removes_a_club_and_is_idempotent(self):
        prediction_tracker.block_home_win_team("Pogradeci")
        self.assertTrue(prediction_tracker.unblock_home_win_team("Pogradeci"))
        self.assertFalse(prediction_tracker.unblock_home_win_team("Pogradeci"))
        names, _ = self._names()
        self.assertNotIn("Pogradeci", names)

    def test_block_dates_only_date_the_auto_blocks(self):
        prediction_tracker.block_home_win_team("Pogradeci", blocked_on="2026-12-20")
        dates = prediction_tracker.home_win_block_dates()
        self.assertEqual(dates["pogradeci"], "2026-12-20")
        self.assertIsNone(dates["inter milan"])


class HomeWinAutoReleaseFlowTests(unittest.TestCase):
    """Running the review frees a club that has crossed the bar (and only then)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "blacklist.json")
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"blocked_home_win_teams": [
                {"name": "Foo", "auto": True, "blocked_on": "2026-12-01"},
            ]}, f)
        self._patcher = patch.object(
            prediction_tracker, "_blacklist_path", return_value=self.path
        )
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def _run(self, argv):
        import review_blocked_teams as rbt

        history = {"caution": [
            {"date": "2026-12-02", "home_team": "Foo", "away_team": "A",
             "result": "win", "final_score": "2-0"},
            {"date": "2026-12-03", "home_team": "Foo", "away_team": "B",
             "result": "win", "final_score": "1-0"},
            {"date": "2026-12-04", "home_team": "Foo", "away_team": "C",
             "result": "win", "final_score": "3-1"},
        ]}
        with patch.object(rbt, "load_caution_history", return_value=history), \
                patch.object(rbt, "home_win_block_dates",
                             return_value={"foo": "2026-12-01"}):
            return rbt.main(argv)

    def _names(self):
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [e if isinstance(e, str) else e["name"]
                for e in data["blocked_home_win_teams"]]

    def test_club_at_the_bar_is_released(self):
        self.assertEqual(self._run([]), 0)
        self.assertNotIn("Foo", self._names())

    def test_dry_run_keeps_the_block(self):
        self.assertEqual(self._run(["--dry-run"]), 0)
        self.assertIn("Foo", self._names())


class BasketballHomeWinAutoBlockTests(unittest.TestCase):
    """A failed published basketball home-win pick writes a bb auto-block."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "blacklist.json")
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"blocked_basketball_home_win_teams": [
                {"name": "Real Madrid", "aliases": ["Real Madrid Baloncesto"]},
            ]}, f)
        self._patcher = patch.object(
            prediction_tracker, "_blacklist_path", return_value=self.path
        )
        self._patcher.start()
        self.addCleanup(self._patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def _data(self):
        with open(self.path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _names(self):
        return [e if isinstance(e, str) else e["name"]
                for e in self._data()["blocked_basketball_home_win_teams"]]

    def test_new_club_is_blocked_with_a_date(self):
        self.assertTrue(prediction_tracker.block_basketball_home_win_team(
            "Panathinaikos", reason="lost 80-91 vs X", blocked_on="2026-12-20"
        ))
        entry = next(e for e in self._data()["blocked_basketball_home_win_teams"]
                     if isinstance(e, dict) and e["name"] == "Panathinaikos")
        self.assertTrue(entry["auto"])
        self.assertEqual(entry["blocked_on"], "2026-12-20")

    def test_club_already_listed_by_alias_is_not_clobbered(self):
        self.assertFalse(prediction_tracker.block_basketball_home_win_team("Real Madrid Baloncesto"))
        self.assertEqual(self._names().count("Real Madrid"), 1)

    def test_unblock_and_block_dates(self):
        prediction_tracker.block_basketball_home_win_team("Panathinaikos", blocked_on="2026-12-20")
        dates = prediction_tracker.basketball_home_win_block_dates()
        self.assertEqual(dates["panathinaikos"], "2026-12-20")
        self.assertIsNone(dates["real madrid"])
        self.assertTrue(prediction_tracker.unblock_basketball_home_win_team("Panathinaikos"))
        self.assertFalse(prediction_tracker.unblock_basketball_home_win_team("Panathinaikos"))

    def test_basketball_block_leaves_the_football_list_alone(self):
        prediction_tracker.block_basketball_home_win_team("Panathinaikos")
        self.assertNotIn("blocked_home_win_teams", self._data())


class BasketballAutoBlockOnSettleTests(unittest.TestCase):
    """Settlement auto-blocks the losing home club of a published bb pick."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "blacklist.json")
        self.hist = os.path.join(self._tmp.name, "history.json")
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"blocked_basketball_home_win_teams": []}, f)
        with open(self.hist, "w", encoding="utf-8") as f:
            json.dump({"bb_home_win": [{
                "date": "2026-12-01", "home_team": "Panathinaikos", "away_team": "X",
                "confidence": "qualified", "result": "pending", "published": True,
            }], "bb_q4_under": []}, f)
        for target, attr, value in (
                (prediction_tracker, "_blacklist_path", lambda: self.path),
                (prediction_tracker, "HISTORY_FILE", self.hist)):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def _names(self):
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [e if isinstance(e, str) else e["name"]
                for e in data["blocked_basketball_home_win_teams"]]

    def _settle(self, home_score, away_score):
        import basketball_data
        with patch.object(basketball_data, "open_results_db", return_value=Mock()), \
                patch.object(basketball_data, "find_result",
                             return_value={"home_score": home_score,
                                           "away_score": away_score}):
            return prediction_tracker.settle_basketball_predictions()

    def test_a_loss_blocks_the_home_club(self):
        self.assertEqual(self._settle(80, 91)["settled"], 1)
        self.assertIn("Panathinaikos", self._names())

    def test_a_win_does_not_block(self):
        self.assertEqual(self._settle(95, 80)["settled"], 1)
        self.assertEqual(self._names(), [])


class BasketballAutoReleaseFlowTests(unittest.TestCase):
    """Running the review frees a behaving basketball club (and only then)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "blacklist.json")
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"blocked_basketball_home_win_teams": [
                {"name": "Panathinaikos", "auto": True, "blocked_on": "2026-12-01"},
            ]}, f)
        self._patcher = patch.object(
            prediction_tracker, "_blacklist_path", return_value=self.path
        )
        self._patcher.start()
        self.addCleanup(self._patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def _names(self):
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [e if isinstance(e, str) else e["name"]
                for e in data["blocked_basketball_home_win_teams"]]

    def _run(self, argv):
        import review_blocked_teams as rbt

        history = {"caution": [], "banker": [], "bb_caution": [
            {"date": "2026-12-02", "home_team": "Panathinaikos", "away_team": "A",
             "result": "win", "final_score": "90-80"},
            {"date": "2026-12-03", "home_team": "Panathinaikos", "away_team": "B",
             "result": "win", "final_score": "88-70"},
            {"date": "2026-12-04", "home_team": "Panathinaikos", "away_team": "C",
             "result": "win", "final_score": "101-99"},
        ]}
        with patch.object(rbt, "load_caution_history", return_value=history), \
                patch.object(rbt, "home_win_block_dates", return_value={}), \
                patch.object(rbt, "basketball_home_win_block_dates",
                             return_value={"panathinaikos": "2026-12-01"}):
            return rbt.main(argv)

    def test_club_at_the_bar_is_released(self):
        self.assertEqual(self._run([]), 0)
        self.assertNotIn("Panathinaikos", self._names())

    def test_dry_run_keeps_the_block(self):
        self.assertEqual(self._run(["--dry-run"]), 0)
        self.assertIn("Panathinaikos", self._names())


class TeamScoreCupDropTests(unittest.TestCase):
    """Cup/European fixtures are hard-dropped from team-to-score (oo05)."""

    def _run(self, league):
        import oo05_soccerbase as oo05

        form = [(1, 0)] * 8
        overall = [(1, 0)] * 12
        with patch.multiple(
            oo05,
            get_team_form=Mock(return_value=form),
            get_team_overall_form=Mock(return_value=overall),
            apply_algorithm=Mock(return_value=(["a"] * 8, [], {}, True)),
            check_streak_gate=Mock(return_value=(True, "streak ok", None, None)),
            check_defence_gate=Mock(return_value=(True, "def ok", False)),
            get_team_xg=Mock(return_value=1.6),
            calculate_poisson_team_over05=Mock(return_value=80.0),
            data_volume_penalty=Mock(return_value=1.0),
            _early_season_penalty=Mock(return_value=1.0),
            compute_confidence_score=Mock(return_value=0.9),
            tier_from_confidence=Mock(return_value="qualified"),
            calculate_kelly=Mock(return_value=0.0),
            _h2h_shutout_bogey_veto=Mock(return_value=(False, None, "")),
            _combined_mutual_cold_start_veto=Mock(return_value=(False, "")),
            _scoring_drought_veto=Mock(return_value=(False, "")),
            _opponent_defensive_wall_veto=Mock(return_value=(False, "")),
            _derby_veto=Mock(return_value=(False, "")),
        ):
            match = {"league": league, "home": "H", "away": "A",
                     "home_team_id": 1, "away_team_id": 2}
            return oo05.process_single_match(match, "2026-12-19")["data"]

    def test_cup_tie_is_dropped(self):
        import oo05_soccerbase

        self.assertTrue(oo05_soccerbase.OO05_DROP_CUP_COMPETITIONS)
        data = self._run("FA Cup")
        self.assertTrue(data["cup_dropped"])
        self.assertIsNone(data["home_team_goals"]["tier"])
        self.assertIsNone(data["away_team_goals"]["tier"])

    def test_domestic_tie_is_kept(self):
        data = self._run("Premier League")
        self.assertFalse(data["cup_dropped"])
        self.assertEqual(data["home_team_goals"]["tier"], "qualified")
        self.assertEqual(data["away_team_goals"]["tier"], "qualified")


class BasketballHomeWinBlockTests(unittest.TestCase):
    """Basketball home-win blocks are their own list, kept apart from football."""

    def setUp(self):
        patcher = patch.object(
            prediction_tracker, "BLOCKED_BASKETBALL_HOME_WIN_TEAMS",
            [{"name": "real madrid", "aliases": ["real madrid baloncesto"]}])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.blocked = prediction_tracker.is_blocked_basketball_home_win_team

    def test_listed_club_is_blocked(self):
        self.assertTrue(self.blocked("Real Madrid"))
        self.assertTrue(self.blocked("Real Madrid Baloncesto"))

    def test_other_clubs_are_not_blocked(self):
        self.assertFalse(self.blocked("Barcelona"))
        self.assertFalse(self.blocked("Panathinaikos"))

    def test_blocked_home_win_pick_is_dropped(self):
        import basketball_home_win

        card = {"home_team": "Real Madrid", "away_team": "Barcelona",
                "league": "Spain ACB", "home_team_id": "1", "away_team_id": "2",
                "date": "2026-12-20"}
        # process_match closes on the block before touching the database, so a
        # None connection is safe here.
        self.assertIsNone(basketball_home_win.process_match(None, card))

    def test_shipped_basketball_blacklist_lists_real_madrid(self):
        shipped = prediction_tracker._load_blocked_basketball_home_win_teams()
        labels = set()
        for entry in shipped:
            labels.add(entry["name"])
            labels.update(entry["aliases"])
        self.assertIn("real madrid", labels)

    def test_shipped_lists_do_not_leak_between_sports(self):
        # Real Madrid is on both lists, but the football-only clubs (Monaco,
        # Maccabi Tel Aviv) must not block basketball home wins.
        with patch.object(prediction_tracker, "BLOCKED_BASKETBALL_HOME_WIN_TEAMS",
                          prediction_tracker._load_blocked_basketball_home_win_teams()):
            self.assertTrue(prediction_tracker.is_blocked_basketball_home_win_team("Real Madrid"))
            self.assertFalse(prediction_tracker.is_blocked_basketball_home_win_team("Monaco"))
            self.assertFalse(prediction_tracker.is_blocked_basketball_home_win_team("Maccabi Tel Aviv"))


class Q4UnderEdgeGateTests(unittest.TestCase):
    """The per-line Q4 edge buffer is a hard gate, not just a score column."""

    def _conn_with_games(self, directory, league, home_q4, away_q4):
        """Two finished games for a home side and two for an away side.

        With every game carrying the same q4 pair, the shrinkage against the
        league baseline leaves the expected Q4 total exactly home_q4+away_q4,
        so the edge to any line can be set precisely.
        """
        conn = basketball_data.open_results_db(os.path.join(directory, "bb.db"))
        rows = [
            ("g1", "2026-12-01", league, "Home FC", "Rival One"),
            ("g2", "2026-12-02", league, "Home FC", "Rival Two"),
            ("g3", "2026-12-03", league, "Rival Three", "Away FC"),
            ("g4", "2026-12-04", league, "Rival Four", "Away FC"),
        ]
        for mid, date, lg, ht, at in rows:
            # q1-q3 are non-zero so the row is a real four-quarter game (not a
            # two-half record) and the quarters sum to the final score.
            q1 = q2 = q3 = 20
            hs = q1 + q2 + q3 + home_q4
            as_ = q1 + q2 + q3 + away_q4
            conn.execute(
                "INSERT INTO bball_results (match_id, date, league, home_team, "
                "away_team, home_score, away_score, q1_home, q1_away, q2_home, "
                "q2_away, q3_home, q3_away, q4_home, q4_away) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, date, lg, ht, at, hs, as_,
                 q1, q1, q2, q2, q3, q3, home_q4, away_q4),
            )
        conn.commit()
        return conn

    def test_marginal_43_line_is_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            # Expected Q4 total 42 clears 43 by only 1.0, under the 2.0 buffer.
            conn = self._conn_with_games(directory, "TEST: Edge42", 22, 20)
            card = {"home_team": "Home FC", "away_team": "Away FC",
                    "league": "TEST: Edge42", "date": "2026-12-14"}
            try:
                picks = basketball_q4_under.process_match(conn, card)
            finally:
                conn.close()
        lines = {p["line"] for p in picks}
        self.assertNotIn(43.0, lines)
        # 40 also fails the buffer here (expected ~41.6 sits barely under it).
        self.assertNotIn(40.0, lines)
        # 51 sits at ~84% on this expected total, below its 0.92 floor.
        self.assertNotIn(51.0, lines)

    def test_51_line_publishes_when_it_clears_its_floor(self):
        self.assertIn(51.0, basketball_q4_under.BB_Q4_LINES)
        with tempfile.TemporaryDirectory() as directory:
            # Expected Q4 total ~31: 51 clears easily (~99%) and publishes.
            conn = self._conn_with_games(directory, "TEST: EdgeLow", 16, 15)
            card = {"home_team": "Home FC", "away_team": "Away FC",
                    "league": "TEST: EdgeLow", "date": "2026-12-14"}
            try:
                picks = basketball_q4_under.process_match(conn, card)
            finally:
                conn.close()
        lines = {p["line"] for p in picks}
        self.assertIn(43.0, lines)
        self.assertIn(51.0, lines)
        # The 40 line is retired below its high floor: expected ~31 gives it
        # ~84%, under the 0.92 gate.
        self.assertNotIn(40.0, lines)

    def test_43_line_with_a_real_margin_survives(self):
        with tempfile.TemporaryDirectory() as directory:
            # Expected Q4 total 33 clears 43 by 10.0, so the under-probability
            # (~87%) clears the 43 floor (0.80, raised 2026-12-30) and the pick
            # publishes.  Q4 Under is Premium-only, so a margin must clear the
            # probability floor as well as the edge buffer -- a thinner margin
            # (e.g. expected 37, ~74%) now falls below the floor and is dropped.
            conn = self._conn_with_games(directory, "TEST: Edge38", 16, 17)
            card = {"home_team": "Home FC", "away_team": "Away FC",
                    "league": "TEST: Edge38", "date": "2026-12-14"}
            try:
                picks = basketball_q4_under.process_match(conn, card)
            finally:
                conn.close()
        self.assertIn(43.0, {p["line"] for p in picks})


class Q4UnderReportedLinesTests(unittest.TestCase):
    """Every configured Q4 line must have a reported side on the VIP board.

    The 51 line was added back to ``config.BB_Q4_LINES`` on 2026-12-31 and the
    results block then died with ``KeyError: 'BB Q4 Under 51'`` because the
    reported labels were a hand-written copy of that list.
    """

    def test_every_configured_line_has_a_reported_side(self):
        for line in config.BB_Q4_LINES:
            label = prediction_tracker.bb_q4_side_label({"line": line})
            self.assertIn(label, prediction_tracker.VIP_RESULT_GROUPS)
            self.assertEqual(
                prediction_tracker._LABEL_TO_MARKET[label],
                prediction_tracker.MARKET_BB_Q4_UNDER,
            )

    def test_reported_sides_match_the_configured_lines(self):
        reported = [
            label for label in prediction_tracker.VIP_RESULT_GROUPS
            if label.startswith("BB Q4 Under ")
        ]
        self.assertEqual(
            reported,
            [f"BB Q4 Under {int(float(line))}"
             for line in sorted(config.BB_Q4_LINES)],
        )


class Q4UnderHistoryGateTests(unittest.TestCase):
    """The tight 40 line also demands both teams have a real under-40 record.

    Raised alongside the 2026-12-30 probability floors: at prob>=0.78 the 40
    line ran 88.9%, and requiring both teams' recent combined Q4 to have landed
    under 40 in at least 60% of games lifted the same band to 91.9%.
    """

    def _hist_rate(self, pairs):
        form = {"games": [{"q4_for": f, "q4_against": a} for f, a in pairs]}
        return basketball_q4_under._hist_u40_rate(form)

    def test_rate_counts_combined_q4_under_40(self):
        # 3 of 4 recent games finished under 40 combined.
        self.assertAlmostEqual(
            self._hist_rate([(16, 14), (18, 20), (22, 25), (16, 16)]),
            0.75,
        )

    def test_rate_skips_games_without_valid_quarters(self):
        # A game missing Q4 (stored as None) is ignored, not counted as a miss.
        form = {"games": [{"q4_for": 16, "q4_against": 14},
                          {"q4_for": None, "q4_against": 14}]}
        self.assertEqual(basketball_q4_under._hist_u40_rate(form), 1.0)

    def test_rate_is_none_without_history(self):
        self.assertIsNone(self._hist_rate([]))

    def _conn(self, directory, league, home_games, away_games):
        """Insert the given (q4_home, q4_away) pairs for Home FC / Away FC."""
        conn = basketball_data.open_results_db(os.path.join(directory, "bb.db"))

        def ins(mid, date, ht, at, q4h, q4a):
            q1 = q2 = q3 = 20
            conn.execute(
                "INSERT INTO bball_results (match_id, date, league, home_team, "
                "away_team, home_score, away_score, q1_home, q1_away, q2_home, "
                "q2_away, q3_home, q3_away, q4_home, q4_away) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, date, league, ht, at,
                 q1 + q2 + q3 + q4h, q1 + q2 + q3 + q4a,
                 q1, q1, q2, q2, q3, q3, q4h, q4a),
            )

        for i, (q4h, q4a) in enumerate(home_games):
            ins("h%d" % i, "2026-12-0%d" % (i + 1), "Home FC",
                "Rival H%d" % i, q4h, q4a)
        for i, (q4h, q4a) in enumerate(away_games):
            ins("a%d" % i, "2026-12-1%d" % (i + 1), "Rival A%d" % i,
                "Away FC", q4h, q4a)
        conn.commit()
        return conn

    def _picks(self, directory, league, home_games, away_games):
        conn = self._conn(directory, league, home_games, away_games)
        card = {"home_team": "Home FC", "away_team": "Away FC",
                "league": league, "date": "2026-12-20"}
        try:
            return basketball_q4_under.process_match(conn, card)
        finally:
            conn.close()

    def test_40_line_is_retired_below_its_high_floor(self):
        with tempfile.TemporaryDirectory() as directory:
            # Expected Q4 total ~28 clears the 43 line (~91%) but leaves the 40
            # line at ~91% too -- just under the raised 0.92 floor, so the 40
            # line is retired here (it ran only 70% at 85-88% before the tune).
            picks = self._picks(directory, "TEST: BothU40",
                                [(15, 13), (15, 13)], [(13, 15), (13, 15)])
        lines = {p["line"] for p in picks}
        self.assertNotIn(40.0, lines)
        self.assertIn(43.0, lines)

    def test_40_line_blocked_when_a_team_lacks_under40_history(self):
        with tempfile.TemporaryDirectory() as directory:
            # Away FC has one combined Q4 of 42 in its last two games, so its
            # under-40 rate is 0.5 -- below the 0.60 gate.  The model still
            # likes the 40 (expected ~31.5, ~83%), so without the gate this
            # would publish; the gate drops it, while the looser 43 line (no
            # gate, ~90%) survives.
            picks = self._picks(directory, "TEST: OneU40",
                                [(15, 13), (15, 13)], [(13, 15), (21, 21)])
        lines = {p["line"] for p in picks}
        self.assertNotIn(40.0, lines)
        self.assertIn(43.0, lines)


class BasketballHomeWinFloorTests(unittest.TestCase):
    """The Home Win probability floor was raised 0.68 -> 0.72 (2026-12-30).

    The 2026-12-30 backtest (944 major-league fixtures) showed the whole lane
    running 89.9% at prob>=0.68 but 92.2% at prob>=0.72, so the floor moved up
    to hold the lane at 90%+.
    """

    def _conn(self, directory, home_margin, away_margin):
        """Home FC wins its two games by `home_margin`; Away FC loses away by
        `away_margin`.  Strength is the shrinkage-adjusted average point diff
        (weight 0.55), so a raw +/-X becomes +/-0.45*X."""
        conn = basketball_data.open_results_db(os.path.join(directory, "bb.db"))
        rows = [
            ("g1", "2026-12-01", "Home FC", "Rival A", 100, 100 - home_margin),
            ("g2", "2026-12-02", "Home FC", "Rival B", 100, 100 - home_margin),
            ("g3", "2026-12-03", "Rival C", "Away FC", 90 + away_margin, 90),
            ("g4", "2026-12-04", "Rival D", "Away FC", 90 + away_margin, 90),
        ]
        for mid, date, ht, at, hs, as_ in rows:
            conn.execute(
                "INSERT INTO bball_results (match_id, date, league, home_team, "
                "away_team, home_score, away_score) VALUES (?,?,?,?,?,?,?)",
                (mid, date, "TEST: HWFloor", ht, at, hs, as_),
            )
        conn.commit()
        return conn

    def _pick(self, directory, home_margin, away_margin):
        import basketball_home_win
        conn = self._conn(directory, home_margin, away_margin)
        card = {"home_team": "Home FC", "away_team": "Away FC",
                "league": "TEST: HWFloor", "date": "2026-12-20"}
        try:
            return basketball_home_win.process_match(conn, card)
        finally:
            conn.close()

    def test_pick_below_the_floor_is_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            # Strength gap ~12.6 -> margin ~15.6 -> prob ~70%, inside the band
            # that used to publish under the old 0.68 floor.
            pick = self._pick(directory, 20, 8)
        self.assertIsNone(pick)

    def test_pick_above_the_floor_publishes(self):
        with tempfile.TemporaryDirectory() as directory:
            # Strength gap ~20.7 -> prob ~79%, above the raised floor.
            pick = self._pick(directory, 40, 6)
        self.assertIsNotNone(pick)
        self.assertGreaterEqual(pick["model"]["home_win_prob"], 0.72)


class OO05VenueStreakGateTests(unittest.TestCase):
    """Team-Games-O0.5 venue branch now demands a perfect scoring record."""

    # Never lets the overall branch of the streak gate pass.
    WEAK_OVERALL = [(0, 1)] * 10

    def _gate(self, venue):
        return oo05_soccerbase.check_streak_gate(self.WEAK_OVERALL, venue)

    def test_full_six_game_venue_record_must_be_perfect(self):
        passed, _, scored, n = self._gate([(1, 1)] * 6)
        self.assertTrue(passed)
        self.assertEqual((scored, n), (6, 6))

    def test_six_game_record_with_one_blank_fails(self):
        # A blank six games ago with the last five all scored used to clear the
        # shorter venue window; the perfect-record rule now rejects it.
        passed, _, _, _ = self._gate([(0, 1)] + [(1, 1)] * 5)
        self.assertFalse(passed)

    def test_short_sample_of_five_all_scored_passes(self):
        passed, _, scored, n = self._gate([(1, 1)] * 5)
        self.assertTrue(passed)
        self.assertEqual((scored, n), (5, 5))

    def test_short_sample_with_a_blank_fails(self):
        passed, _, _, _ = self._gate([(0, 1)] + [(1, 1)] * 4)
        self.assertFalse(passed)

    def test_short_sample_of_four_all_scored_passes(self):
        passed, _, scored, n = self._gate([(1, 1)] * 4)
        self.assertTrue(passed)
        self.assertEqual((scored, n), (4, 4))

    def test_three_game_venue_record_is_too_short(self):
        # Below the smallest configured window, so the venue branch cannot
        # judge it; a weak overall form leaves the pick rejected.
        passed, _, _, _ = self._gate([(1, 1)] * 3)
        self.assertFalse(passed)

    def test_three_game_venue_record_defers_to_overall(self):
        passed, label, _, _ = oo05_soccerbase.check_streak_gate(
            [(1, 1)] * 10, [(1, 1)] * 3
        )
        self.assertTrue(passed)
        self.assertTrue(label.startswith("overall_"))

    def test_overall_form_no_longer_overrides_a_failed_venue_record(self):
        # 10/10 overall but only 5/6 at venue: the demoted overall branch must
        # not rescue a side that lacks a perfect venue record.
        passed, _, _, _ = oo05_soccerbase.check_streak_gate(
            [(1, 1)] * 10, [(0, 1)] + [(1, 1)] * 5
        )
        self.assertFalse(passed)

    def test_overall_form_still_covers_thin_venue_data(self):
        # Only two venue games on record: too few to judge a perfect record,
        # so the overall fallback applies.
        passed, label, _, _ = oo05_soccerbase.check_streak_gate(
            [(1, 1)] * 10, [(1, 1), (1, 1)]
        )
        self.assertTrue(passed)
        self.assertTrue(label.startswith("overall_"))


class SiteCrosscheckOo05StreakTests(unittest.TestCase):
    """Team-to-score cross-check only shows a goal streak of 10+ in a row."""

    def _verdict(self, home_facts, away_facts, side="home"):
        pick = site_crosscheck.OurPick("Home", "Away", "oo05", side=side)
        row = site_crosscheck.TCRow("Home", "Away", f"{home_facts} {away_facts}".strip())
        return site_crosscheck._oo05_verdict(pick, row, False)

    def test_long_scoring_streak_agrees(self):
        status, value, _ = self._verdict(
            "Home team scored goal(s) in all of their last 12 matches", "")
        self.assertEqual(status, site_crosscheck.AGREE)
        self.assertIn("scored 12 in a row", value)

    def test_short_scoring_streak_is_dropped(self):
        status, _, detail = self._verdict(
            "Home team scored goal(s) in all of their last 9 matches", "")
        self.assertEqual(detail, site_crosscheck._OO05_SKIP)

    def test_exactly_ten_matches_is_shown(self):
        status, value, _ = self._verdict(
            "Home team scored goal(s) in all of their last 10 matches", "")
        self.assertEqual(status, site_crosscheck.AGREE)
        self.assertIn("scored 10 in a row", value)

    def test_long_conceded_streak_on_opponent_diverges(self):
        # Away side's opponent (Home) conceded in 11 straight -> opposes a
        # home-to-score pick, and is long enough to be shown.
        status, value, _ = self._verdict(
            "Home team conceded goal(s) in all of their last 11 matches", "")
        self.assertEqual(status, site_crosscheck.DIVERGE)
        self.assertIn("we conceded 11 in a row", value)

    def test_short_streaks_on_both_sides_are_dropped(self):
        _, _, detail = self._verdict(
            "Home team scored goal(s) in all of their last 5 matches",
            "Away team conceded goal(s) in all of their last 6 matches")
        self.assertEqual(detail, site_crosscheck._OO05_SKIP)


class O25TipsOverHardGateTests(unittest.TestCase):
    """Over 2.5 must satisfy all six published over25tips.com conditions."""

    def _conditions(self, home_3, away_3):
        return over25_soccerbase._o25tips_over_conditions(home_3, away_3)

    def test_all_six_conditions_pass(self):
        # home: 8 total goals, 2 of 3 over 2.5 -> H1, H2 pass
        # away: 9 total, last match 4 goals, scored 3/3, 2 of 3 over 2.5 -> A1-A4
        home_3 = [(3, 1), (2, 1), (1, 0)]
        away_3 = [(2, 2), (2, 1), (1, 1)]
        ok, conditions = self._conditions(home_3, away_3)
        self.assertTrue(ok)
        self.assertTrue(all(conditions.values()))

    def test_home_goal_total_below_seven_fails_h1(self):
        home_3 = [(1, 0), (1, 0), (1, 0)]
        away_3 = [(2, 2), (2, 1), (1, 1)]
        ok, conditions = self._conditions(home_3, away_3)
        self.assertFalse(ok)
        self.assertFalse(conditions["H1"])

    def test_home_over_frequency_below_two_fails_h2(self):
        home_3 = [(4, 0), (2, 0), (1, 0)]  # 7 total (H1 ok) but only 1 over 2.5
        away_3 = [(2, 2), (2, 1), (1, 1)]
        ok, conditions = self._conditions(home_3, away_3)
        self.assertFalse(ok)
        self.assertTrue(conditions["H1"])
        self.assertFalse(conditions["H2"])

    def test_away_last_match_below_two_goals_fails_a2(self):
        home_3 = [(3, 1), (2, 1), (1, 0)]
        away_3 = [(1, 0), (2, 1), (2, 1)]  # previous away match had 1 goal
        ok, conditions = self._conditions(home_3, away_3)
        self.assertFalse(ok)
        self.assertFalse(conditions["A2"])

    def test_away_blank_in_majority_fails_a3(self):
        home_3 = [(3, 1), (2, 1), (1, 0)]
        away_3 = [(0, 2), (0, 2), (1, 1)]  # scored in only 1 of 3
        ok, conditions = self._conditions(home_3, away_3)
        self.assertFalse(ok)
        self.assertFalse(conditions["A3"])

    def test_empty_away_form_does_not_crash_and_fails(self):
        # A side with no venue form on record must not raise on away_3[0];
        # the gate closes (A2 unconfirmable) instead of crashing the engine.
        ok, conditions = self._conditions([(3, 1), (2, 1), (1, 0)], [])
        self.assertFalse(ok)
        self.assertFalse(conditions["A2"])


class Over25HotVenueGateTests(unittest.TestCase):
    """Over 2.5 needs at least one side with a perfect over-2.5 venue record."""

    def _gate(self, home_6, away_6):
        return over25_soccerbase._hot_venue_over_gate(home_6, away_6)

    def test_home_six_of_six_over_25_passes(self):
        passed, details = self._gate([(2, 1)] * 6, [(1, 0)] * 6)
        self.assertTrue(passed)
        self.assertTrue(details["hot_venue_home"])
        self.assertFalse(details["hot_venue_away"])

    def test_away_short_perfect_sample_passes(self):
        passed, details = self._gate([(1, 0)] * 6, [(2, 1)] * 5)
        self.assertTrue(passed)
        self.assertTrue(details["hot_venue_away"])

    def test_four_of_four_minimum_window_passes(self):
        passed, _ = self._gate([(2, 1)] * 4, [(1, 0)] * 4)
        self.assertTrue(passed)

    def test_neither_side_hot_fails(self):
        passed, details = self._gate([(1, 0)] * 6, [(1, 1)] * 6)
        self.assertFalse(passed)
        self.assertTrue(details["hot_venue_evaluated"])

    def test_too_little_venue_data_does_not_block(self):
        # Neither side has the minimum venue games to judge a perfect record,
        # so the requirement is skipped rather than failing the pick.
        passed, details = self._gate([(1, 1)] * 3, [(1, 1)] * 3)
        self.assertTrue(passed)
        self.assertFalse(details["hot_venue_evaluated"])


class BTTSHotVenueGateTests(unittest.TestCase):
    """BTTS Yes needs at least one side with a perfect over-2.5 venue record."""

    def _gate(self, home_6, away_6):
        return btts_soccerbase._hot_venue_over_gate(home_6, away_6)

    def test_home_six_of_six_over_25_passes(self):
        passed, details = self._gate([(2, 1)] * 6, [(1, 1)] * 6)
        self.assertTrue(passed)
        self.assertTrue(details["hot_venue_home"])
        self.assertFalse(details["hot_venue_away"])

    def test_away_short_perfect_sample_passes(self):
        passed, details = self._gate([(1, 1)] * 6, [(2, 1)] * 5)
        self.assertTrue(passed)
        self.assertTrue(details["hot_venue_away"])

    def test_four_of_four_minimum_window_passes(self):
        passed, _ = self._gate([(2, 1)] * 4, [(1, 1)] * 4)
        self.assertTrue(passed)

    def test_neither_side_hot_fails(self):
        passed, details = self._gate([(1, 1)] * 6, [(1, 0)] * 6)
        self.assertFalse(passed)
        self.assertTrue(details["hot_venue_evaluated"])

    def test_too_little_venue_data_does_not_block(self):
        # Neither side has the minimum venue games to judge a perfect record,
        # so the requirement is skipped rather than failing the pick.
        passed, details = self._gate([(1, 1)] * 3, [(1, 1)] * 3)
        self.assertTrue(passed)
        self.assertFalse(details["hot_venue_evaluated"])


class BTTSHotBttsVenueGateTests(unittest.TestCase):
    """BTTS Yes also needs at least one side with a perfect 6/6 BTTS venue record."""

    def _gate(self, home_6, away_6):
        return btts_soccerbase._hot_venue_btts_gate(home_6, away_6)

    def test_home_perfect_btts_venue_passes(self):
        passed, details = self._gate([(2, 1)] * 6, [(1, 0)] * 6)
        self.assertTrue(passed)
        self.assertTrue(details["hot_btts_venue_home"])
        self.assertFalse(details["hot_btts_venue_away"])

    def test_away_perfect_btts_venue_passes(self):
        passed, details = self._gate([(1, 0)] * 6, [(1, 1)] * 6)
        self.assertTrue(passed)
        self.assertTrue(details["hot_btts_venue_away"])

    def test_one_all_games_count_as_btts(self):
        # 1-1 is BTTS but NOT over 2.5, so this distinguishes this gate from the
        # over-2.5 heat gate above.
        passed, details = self._gate([(1, 1)] * 6, [(2, 2)] * 6)
        self.assertTrue(passed)
        self.assertTrue(details["hot_btts_venue_home"])

    def test_neither_side_hot_fails(self):
        passed, details = self._gate([(1, 0)] * 6, [(0, 1)] * 6)
        self.assertFalse(passed)
        self.assertTrue(details["hot_btts_venue_evaluated"])

    def test_too_little_venue_data_does_not_block(self):
        passed, details = self._gate([(1, 1)] * 3, [(1, 1)] * 3)
        self.assertTrue(passed)
        self.assertFalse(details["hot_btts_venue_evaluated"])


class BTTSCupDropTests(unittest.TestCase):
    """Cup/European fixtures are hard-dropped from BTTS (both lanes).

    Settled BTTS Yes picks run 42.3% in cups against 64.0% in league play, the
    same blunting effect already documented for Home Win and team-to-score.
    """

    def _run(self, league, yes_pct=80.0, no_pct=80.0):
        form = [(1, 1)] * 6
        overall = [(1, 1)] * 6
        with patch.multiple(
            btts_soccerbase,
            get_team_form=Mock(return_value=form),
            get_team_overall_form=Mock(return_value=overall),
            data_volume_penalty=Mock(return_value=1.0),
            get_match_lambdas=Mock(return_value=(1.4, 1.3)),
            calculate_poisson_btts_yes=Mock(return_value=yes_pct),
            calculate_poisson_btts_no=Mock(return_value=no_pct),
            apply_btts_yes_algorithm=Mock(return_value=(["a"] * 12, [], {}, True)),
            apply_btts_no_algorithm=Mock(return_value=(["a"] * 12, [], {}, True)),
            _chaos_btts_bonus=Mock(return_value=False),
            _compact_btts_no_bonus=Mock(return_value=False),
            lambda_gate_passes=Mock(return_value=True),
            _btts_gate_passes=Mock(return_value=True),
            _non_btts_gate_passes=Mock(return_value=True),
            _h2h_btts_yes_blocked=Mock(return_value=(False, [])),
            _h2h_btts_yes_blocked_2game=Mock(return_value=(False, [])),
            _h2h_btts_no_blocked=Mock(return_value=(False, [])),
            _h2h_btts_no_blocked_2game=Mock(return_value=(False, [])),
            _venue_h2h_btts_bogey_veto=Mock(return_value=(False, [])),
            calculate_o25tips_btts_score=Mock(
                return_value=(0.0, {"o25tips_yes_ok": True, "o25tips_no_ok": True})),
            _hot_venue_over_gate=Mock(return_value=(True, {})),
            _hot_venue_btts_gate=Mock(return_value=(True, {})),
            _scoring_drought_veto=Mock(return_value=(False, "")),
            _defensive_wall_veto=Mock(return_value=(False, "")),
            _lambda_mismatch_veto=Mock(return_value=(False, "")),
            _recent_shutout_shock_veto=Mock(return_value=(False, "")),
            _extended_scoring_drought_veto=Mock(return_value=(False, "")),
            _minimum_attack_rate_veto=Mock(return_value=(False, "")),
            _clean_sheet_and_blank_frequency_veto=Mock(return_value=(False, "")),
            _non_league_reliability_veto=Mock(return_value=(False, "")),
            _overall_btts_symmetry_veto=Mock(return_value=(False, "")),
            _home_winless_scoreless_crisis_veto=Mock(return_value=(False, "")),
            _overall_shutout_frequency_veto=Mock(return_value=(False, "")),
            _elite_defence_vs_dead_attack_veto=Mock(return_value=(False, "")),
            _tightened_mismatch_with_form_veto=Mock(return_value=(False, "")),
            _recent_heavy_blowout_loss_veto=Mock(return_value=(False, "")),
            _dominant_favourite_clean_sheet_veto=Mock(return_value=(False, "")),
            _extreme_shutout_potential_veto=Mock(return_value=(False, "")),
            _mutual_consistent_scoring_conceding_veto=Mock(return_value=(False, "")),
            _last_two_matches_both_scored_veto=Mock(return_value=(False, "")),
            _even_game_leaky_defences_veto=Mock(return_value=(False, "")),
            _defensive_permeability_check=Mock(return_value=([], [], {})),
            compute_confidence_score=Mock(return_value=0.9),
            tier_from_confidence=Mock(return_value="qualified"),
            calculate_kelly=Mock(return_value=0.0),
            _is_weak_roi_league=Mock(return_value=False),
        ):
            match = {"league": league, "home": "H", "away": "A",
                     "home_team_id": 1, "away_team_id": 2}
            return btts_soccerbase.process_single_match(match, "2026-12-30")["data"]

    def test_cup_tie_is_dropped_on_both_sides(self):
        self.assertTrue(btts_soccerbase.BTTS_DROP_CUP_COMPETITIONS)
        data = self._run("English FA Cup")
        self.assertTrue(data["guards"]["cup_dropped"])
        self.assertIsNone(data["yes"]["tier"])
        self.assertIsNone(data["no"]["tier"])

    def test_foreign_cup_names_are_dropped(self):
        for league in ("NETHERLANDS: KNVB Beker", "PORTUGAL: Taça de Portugal",
                       "SPAIN: Copa del Rey", "THAILAND: Thai FA Cup"):
            with self.subTest(league=league):
                self.assertTrue(self._run(league)["guards"]["cup_dropped"])

    def test_domestic_tie_is_kept(self):
        data = self._run("Premier League")
        self.assertFalse(data["guards"]["cup_dropped"])
        self.assertEqual(data["yes"]["tier"], "qualified")
        self.assertEqual(data["no"]["tier"], "qualified")

    def test_cup_filter_does_not_catch_ordinary_leagues(self):
        for league in ("SPAIN: La Liga", "ITALY: Serie A", "TOGO: Championnat National"):
            with self.subTest(league=league):
                self.assertFalse(btts_soccerbase._is_cup_competition(league))

    def test_model_prob_floor_is_raised_to_75(self):
        self.assertEqual(btts_soccerbase.BTTS_MIN_MODEL_PROB, 0.75)

    def test_prob_below_the_floor_does_not_qualify(self):
        data = self._run("Premier League", yes_pct=70.0, no_pct=70.0)
        self.assertIsNone(data["yes"]["tier"])
        self.assertIsNone(data["no"]["tier"])


class CautionTrackingTests(unittest.TestCase):
    """Blocked home-win clubs are tracked in their own file, never as picks."""

    def test_caution_picks_are_stored_apart_from_the_main_history(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"), \
                     patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    first = prediction_tracker.record_caution_predictions("2026-12-01", [{
                        "home": "Real Madrid", "away": "Getafe",
                        "league": "Spanish La Liga", "date": "2026-12-01",
                        "prob": 71, "confidence": "qualified",
                    }])
                    second = prediction_tracker.record_caution_predictions("2026-12-01", [{
                        "home": "Real Madrid", "away": "Getafe",
                        "league": "Spanish La Liga", "date": "2026-12-01",
                    }])
                    caution = prediction_tracker.load_caution_history()
                    main_history_written = os.path.exists("history.json")
            finally:
                os.chdir(old_cwd)
        self.assertEqual(first["added"], 1)
        self.assertEqual(second["added"], 0)
        self.assertEqual(len(caution["caution"]), 1)
        self.assertEqual(caution["caution"][0]["result"], "pending")
        # Nothing leaked into the picks' history file.
        self.assertFalse(main_history_written)

    def test_settle_caution_predictions_reads_results_and_stays_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions("2026-12-01", [{
                        "home": "Real Madrid", "away": "Getafe",
                        "league": "Spanish La Liga", "date": "2026-12-01",
                    }])
                    with patch.object(fetch_results, "fetch_match_results", return_value=[{
                        "home_team": "Real Madrid", "away_team": "Getafe",
                        "score": "1-1", "source": "test",
                    }]):
                        out = prediction_tracker.settle_caution_predictions()
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(out["settled"], 1)
        self.assertEqual(caution["caution"][0]["result"], "loss")  # a draw is a Home Win loss
        self.assertEqual(caution["caution"][0]["final_score"], "1-1")


class HomeBankerTests(unittest.TestCase):
    """The add-on 'Home banker' lane must stay separate from value picks."""

    ENTRIES = [{"name": "real madrid", "aliases": []}]

    def _banker(self, home, away="Getafe", prob=88.6):
        return {
            "match": {"home": home, "away": away, "date": "2026-12-20", "league": "Test Liga"},
            "model": {"home_win_prob": prob, "confidence": "HIGH"},
        }

    def test_banker_is_shown_in_its_own_block(self):
        import home_win_soccerbase

        report, *_ = home_win_soccerbase.build_report(
            [], [], [], ["2026-12-20"], 1000, {},
            include_yesterday=False, include_header=False, include_footer=False,
            bankers=[self._banker("LASK Linz")])
        self.assertIn("Home bankers", report)
        self.assertIn("LASK Linz vs Getafe", report)
        self.assertIn("not a value pick", report)

    def test_blocked_club_is_not_a_banker(self):
        import home_win_soccerbase

        with patch.object(prediction_tracker, "BLOCKED_HOME_WIN_TEAMS", self.ENTRIES):
            report, *_ = home_win_soccerbase.build_report(
                [], [], [], ["2026-12-20"], 1000, {},
                include_yesterday=False, include_header=False, include_footer=False,
                bankers=[self._banker("Real Madrid")])
        self.assertNotIn("Home bankers", report)

    def test_banker_goes_to_the_banker_list_only(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"), \
                     patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Aus. Vienna",
                          "league": "Austrian Bundesliga", "date": "2026-12-01", "prob": 88.6}],
                        kind="banker")
                    caution = prediction_tracker.load_caution_history()
                    main_history_written = os.path.exists("history.json")
            finally:
                os.chdir(old_cwd)
        self.assertEqual(len(caution["banker"]), 1)
        self.assertEqual(caution["banker"][0]["type"], "home_win_banker")
        self.assertEqual(caution["caution"], [])
        self.assertFalse(main_history_written)

    def test_settle_covers_both_lists(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Aus. Vienna",
                          "league": "Austrian Bundesliga", "date": "2026-12-01"}],
                        kind="banker")
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "Real Madrid", "away": "Getafe",
                          "league": "Spanish La Liga", "date": "2026-12-01"}],
                        kind="caution")
                    with patch.object(fetch_results, "fetch_match_results", return_value=[
                        {"home_team": "LASK Linz", "away_team": "Aus. Vienna",
                         "score": "2-0", "source": "test"},
                        {"home_team": "Real Madrid", "away_team": "Getafe",
                         "score": "1-1", "source": "test"},
                    ]):
                        out = prediction_tracker.settle_caution_predictions()
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(out["settled"], 2)
        self.assertEqual(caution["banker"][0]["result"], "win")
        self.assertEqual(caution["caution"][0]["result"], "loss")


class HomeEliteTests(unittest.TestCase):
    """The strict >=90% 'Home Elite' lane (home dominance vs a leaky traveller)."""

    ENTRIES = [{"name": "real madrid", "aliases": []}]

    @staticmethod
    def _form(result, n, gf=1, ga=1):
        return [{"result": result, "gf": gf, "ga": ga} for _ in range(n)]

    def _home_form(self):
        # 5 wins + 1 draw at home, conceding only 1 goal in the 6 games.
        return self._form("W", 5, gf=2, ga=0) + [{"result": "D", "gf": 1, "ga": 1}]

    def _away_form(self):
        # 4 losses in the last 5 away games.
        return self._form("L", 4, gf=0, ga=2) + [{"result": "W", "gf": 2, "ga": 0}]

    def test_elite_gate_passes_on_the_strict_scenario(self):
        import home_win_soccerbase

        passed, detail = home_win_soccerbase.hw_elite_gate(self._home_form(), self._away_form())
        self.assertTrue(passed, detail)

    def test_elite_gate_fails_when_away_is_not_bad_enough(self):
        import home_win_soccerbase

        away = self._form("L", 3, gf=0, ga=2) + self._form("W", 2, gf=2, ga=0)
        passed, _ = home_win_soccerbase.hw_elite_gate(self._home_form(), away)
        self.assertFalse(passed)

    def test_elite_gate_fails_on_leaky_home(self):
        import home_win_soccerbase

        home = self._form("W", 5, gf=3, ga=1) + [{"result": "D", "gf": 1, "ga": 1}]
        passed, _ = home_win_soccerbase.hw_elite_gate(home, self._away_form())
        self.assertFalse(passed)

    def test_elite_gate_needs_min_games(self):
        import home_win_soccerbase

        passed, _ = home_win_soccerbase.hw_elite_gate(self._form("W", 3), self._form("L", 5, gf=0, ga=2))
        self.assertFalse(passed)

    def _elite_item(self, home, away="Getafe"):
        return {
            "match": {"home": home, "away": away, "date": "2026-12-20", "league": "Test Liga"},
            "model": {"home_win_prob": 71.0, "confidence": "HIGH"},
            "kelly": 2.0,
            "score": 11,
        }

    def test_elite_is_shown_in_its_own_block(self):
        import home_win_soccerbase

        report, *_ = home_win_soccerbase.build_report(
            [], [], [], ["2026-12-20"], 1000, {},
            include_yesterday=False, include_header=False, include_footer=False,
            elite=[self._elite_item("LASK Linz")])
        self.assertIn("Home Elite", report)
        self.assertIn("LASK Linz vs Getafe", report)

    def test_blocked_club_is_not_elite(self):
        import home_win_soccerbase

        with patch.object(prediction_tracker, "BLOCKED_HOME_WIN_TEAMS", self.ENTRIES):
            report, *_ = home_win_soccerbase.build_report(
                [], [], [], ["2026-12-20"], 1000, {},
                include_yesterday=False, include_header=False, include_footer=False,
                elite=[self._elite_item("Real Madrid")])
        self.assertNotIn("Home Elite", report)

    def test_elite_goes_to_the_elite_list_only(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"), \
                     patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "Real Madrid", "away": "Getafe",
                          "league": "Spanish La Liga", "date": "2026-12-01",
                          "confidence": "elite", "prob": 71.0}],
                        kind="elite")
                    caution = prediction_tracker.load_caution_history()
                    main_history_written = os.path.exists("history.json")
            finally:
                os.chdir(old_cwd)
        self.assertEqual(len(caution["elite"]), 1)
        self.assertEqual(caution["elite"][0]["type"], "home_win_elite")
        self.assertEqual(caution["caution"], [])
        self.assertFalse(main_history_written)

    def test_settle_covers_the_elite_list(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "Real Madrid", "away": "Getafe",
                          "league": "Spanish La Liga", "date": "2026-12-01",
                          "confidence": "elite"}],
                        kind="elite")
                    with patch.object(fetch_results, "fetch_match_results", return_value=[
                        {"home_team": "Real Madrid", "away_team": "Getafe",
                         "score": "3-0", "source": "test"},
                    ]):
                        out = prediction_tracker.settle_caution_predictions()
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(out["settled"], 1)
        self.assertEqual(caution["elite"][0]["result"], "win")


class TeamScoreEliteTests(unittest.TestCase):
    """The strict 100% 'Team Score Elite' lane for team-to-score (oo05)."""

    def _home_streak(self, n=12):
        # scored in every one of the last n matches (any venue)
        return [(1, 0)] * n

    def _opp_away(self, conceded=5):
        # visitor conceded in all of its last away games
        return [(0, 2)] * conceded + [(0, 1)] * 3

    def test_elite_gate_passes_on_the_strict_scenario(self):
        import oo05_soccerbase

        passed, detail = oo05_soccerbase.oo05_elite_gate(self._home_streak(12), self._opp_away(5))
        self.assertTrue(passed, detail)

    def test_elite_gate_fails_when_streak_is_broken(self):
        import oo05_soccerbase

        home = [(1, 1)] * 5 + [(0, 0)] + [(1, 1)] * 6
        passed, _ = oo05_soccerbase.oo05_elite_gate(home, self._opp_away(5))
        self.assertFalse(passed)

    def test_elite_gate_fails_when_opponent_is_not_conceding(self):
        import oo05_soccerbase

        opp = [(1, 0)] * 2 + [(0, 1)] * 3  # kept clean sheets away
        passed, _ = oo05_soccerbase.oo05_elite_gate(self._home_streak(12), opp)
        self.assertFalse(passed)

    def test_elite_gate_needs_a_full_streak(self):
        import oo05_soccerbase

        passed, _ = oo05_soccerbase.oo05_elite_gate(self._home_streak(9), self._opp_away(5))
        self.assertFalse(passed)

    def test_cup_filter_catches_foreign_cup_names(self):
        import oo05_soccerbase

        self.assertTrue(oo05_soccerbase._is_cup_competition("NETHERLANDS: KNVB Beker"))
        self.assertTrue(oo05_soccerbase._is_cup_competition("PORTUGAL: Taça de Portugal"))
        self.assertTrue(oo05_soccerbase._is_cup_competition("POLAND: Polish Cup"))
        self.assertFalse(oo05_soccerbase._is_cup_competition("SPAIN: La Liga"))

    def _elite_item(self, home, away="Getafe"):
        tgt = {
            "prob": 71.0, "tier": None, "kelly": 2.0, "score": 12, "xg": 2.1,
            "streak_label": "venue_6/6", "defence_label": "venue_5/5",
            "defence_elite": True, "confidence": "HIGH", "details": {},
        }
        return {
            "match": {"home": home, "away": away, "date": "2026-12-20", "league": "Test Liga"},
            "home_team_goals": tgt, "away_team_goals": dict(tgt),
        }

    def test_elite_is_shown_in_its_own_block(self):
        import oo05_soccerbase

        report, *_ = oo05_soccerbase.build_report(
            [], [], [], [], [], [], [], [], ["2026-12-20"], 1000, 1.9, 2.1,
            include_header=False, include_footer=False,
            elite=[self._elite_item("LASK Linz")])
        self.assertIn("Team Score Elite", report)
        self.assertIn("LASK Linz vs Getafe", report)

    def test_elite_goes_to_oo05_elite_list_only(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"), \
                     patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prob": 71.0,
                          "prediction": "home_team_goals"}],
                        kind="oo05_elite")
                    caution = prediction_tracker.load_caution_history()
                    main_history_written = os.path.exists("history.json")
            finally:
                os.chdir(old_cwd)
        self.assertEqual(len(caution["oo05_elite"]), 1)
        self.assertEqual(caution["oo05_elite"][0]["type"], "oo05_elite")
        self.assertEqual(caution["caution"], [])
        self.assertFalse(main_history_written)

    def test_settle_uses_team_to_score_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "home_team_goals"}],
                        kind="oo05_elite")
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "Shutout FC", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "home_team_goals"}],
                        kind="oo05_elite")
                    with patch.object(fetch_results, "fetch_match_results", return_value=[
                        {"home_team": "LASK Linz", "away_team": "Getafe", "score": "2-0", "source": "test"},
                        {"home_team": "Shutout FC", "away_team": "Getafe", "score": "0-1", "source": "test"},
                    ]):
                        out = prediction_tracker.settle_caution_predictions()
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(out["settled"], 2)
        # A home win by team-to-score is "did the home side score", not the result.
        results = {p["home_team"]: p["result"] for p in caution["oo05_elite"]}
        self.assertEqual(results["LASK Linz"], "win")
        self.assertEqual(results["Shutout FC"], "loss")

    # ── strict away sub-lane ────────────────────────────────────────────────
    def _away_streak(self, n=6):
        # scored in every one of the last n AWAY games
        return [(1, 0)] * n

    def _host_leaky(self, conceded=12):
        # host conceded in every one of its last `conceded` matches (overall)
        return [(1, 2)] * conceded

    def test_away_elite_gate_passes_on_the_strict_scenario(self):
        import oo05_soccerbase

        passed, detail = oo05_soccerbase.oo05_elite_away_gate(self._away_streak(6), self._host_leaky(12))
        self.assertTrue(passed, detail)

    def test_away_elite_gate_fails_when_host_is_not_leaking(self):
        import oo05_soccerbase

        host = [(1, 0)] * 2 + [(1, 2)] * 10  # two clean sheets -> not 12 in a row
        passed, _ = oo05_soccerbase.oo05_elite_away_gate(self._away_streak(6), host)
        self.assertFalse(passed)

    def test_away_elite_gate_fails_when_away_streak_is_broken(self):
        import oo05_soccerbase

        away = [(1, 1)] * 5 + [(0, 1)]  # blanked in the most recent away game
        passed, _ = oo05_soccerbase.oo05_elite_away_gate(away, self._host_leaky(12))
        self.assertFalse(passed)

    def test_away_elite_is_shown_in_its_block(self):
        import oo05_soccerbase

        report, *_ = oo05_soccerbase.build_report(
            [], [], [], [], [], [], [], [], ["2026-12-20"], 1000, 1.9, 2.1,
            include_header=False, include_footer=False,
            elite_away=[self._elite_item("LASK Linz", away="Getafe")])
        self.assertIn("Team Score Elite", report)
        self.assertIn("Away side scored", report)
        self.assertIn("LASK Linz vs Getafe", report)

    def test_home_and_away_elite_are_kept_apart(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "home_team_goals"},
                         {"home": "LASK Linz", "away": "Getafe", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "away_team_goals"}],
                        kind="oo05_elite")
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        predictions = sorted(p["prediction"] for p in caution["oo05_elite"])
        self.assertEqual(predictions, ["away_team_goals", "home_team_goals"])


class UnderEliteTests(unittest.TestCase):
    """The strict >=90% 'Under Elite' lane for Under 2.5 (quiet host vs solid visitor)."""

    def _quiet_home(self, quiet=8, total=10):
        # `quiet` of `total` overall games finished under 2.5 goals.
        return [(1, 0)] * quiet + [(3, 3)] * (total - quiet)

    def _solid_away(self):
        # scores 2.0/game, concedes 1.0/game overall.
        return [(2, 1)] * 10

    def test_elite_gate_passes_on_the_strict_scenario(self):
        import over25_soccerbase

        passed, detail = over25_soccerbase.under_elite_gate(self._quiet_home(), self._solid_away())
        self.assertTrue(passed, detail)

    def test_elite_gate_fails_when_host_is_not_quiet(self):
        import over25_soccerbase

        home = self._quiet_home(quiet=7)  # only 7 of 10 under 2.5
        passed, _ = over25_soccerbase.under_elite_gate(home, self._solid_away())
        self.assertFalse(passed)

    def test_elite_gate_fails_when_visitor_does_not_score(self):
        import over25_soccerbase

        away = [(1, 1)] * 10  # 1.0 scored/game, below the floor
        passed, _ = over25_soccerbase.under_elite_gate(self._quiet_home(), away)
        self.assertFalse(passed)

    def test_elite_gate_fails_when_visitor_leaks(self):
        import over25_soccerbase

        away = [(2, 2)] * 10  # concedes 2.0/game, too leaky
        passed, _ = over25_soccerbase.under_elite_gate(self._quiet_home(), away)
        self.assertFalse(passed)

    def test_elite_gate_needs_min_games(self):
        import over25_soccerbase

        passed, detail = over25_soccerbase.under_elite_gate([(1, 0)] * 5, self._solid_away())
        self.assertFalse(passed)
        self.assertIn("thin", detail)

    def _elite_item(self, home, away="Getafe"):
        return {
            "match": {"home": home, "away": away, "date": "2026-12-20", "league": "Test Liga"},
            "poisson": {"under25_prob": 71.0, "over25_prob": 29.0,
                        "home_lambda": 1.1, "away_lambda": 0.8},
            "under": {"tier": None, "confidence": "HIGH", "kelly": 2.0, "score": 11,
                      "details": {}},
        }

    def test_elite_is_shown_in_its_own_block(self):
        import over25_soccerbase

        report, *_ = over25_soccerbase.build_report(
            [], [], [], [], [], [], [], [], ["2026-12-20"], 1000, 1.9, 2.1,
            include_yesterday=False, include_header=False, include_footer=False,
            elite=[self._elite_item("LASK Linz")])
        self.assertIn("Under 2.5 Elite", report)
        self.assertIn("LASK Linz vs Getafe", report)

    def test_elite_goes_to_under_elite_list_only(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"), \
                     patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prob": 71.0,
                          "prediction": "under"}],
                        kind="under_elite")
                    caution = prediction_tracker.load_caution_history()
                    main_history_written = os.path.exists("history.json")
            finally:
                os.chdir(old_cwd)
        self.assertEqual(len(caution["under_elite"]), 1)
        self.assertEqual(caution["under_elite"][0]["type"], "under_elite")
        self.assertEqual(caution["caution"], [])
        self.assertFalse(main_history_written)

    def test_settle_uses_over_under_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "under"}],
                        kind="under_elite")
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "Goal Fest FC", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "under"}],
                        kind="under_elite")
                    with patch.object(fetch_results, "fetch_match_results", return_value=[
                        {"home_team": "LASK Linz", "away_team": "Getafe", "score": "1-0", "source": "test"},
                        {"home_team": "Goal Fest FC", "away_team": "Getafe", "score": "2-2", "source": "test"},
                    ]):
                        out = prediction_tracker.settle_caution_predictions()
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(out["settled"], 2)
        results = {p["home_team"]: p["result"] for p in caution["under_elite"]}
        self.assertEqual(results["LASK Linz"], "win")
        self.assertEqual(results["Goal Fest FC"], "loss")


class TestOverEliteLane(unittest.TestCase):
    """The strict >=90% 'Over Elite' lane for Over 2.5 (high-scoring pair, host reverts after a blank)."""

    def _hot_home(self):
        # blanked last game, then scored in 9 of 10 → 1.8/game, scored rate 90%.
        return [(0, 1)] + [(2, 1)] * 9

    def _hot_away(self):
        return [(2, 1)] * 10

    def test_elite_gate_passes_on_the_strict_scenario(self):
        import over25_soccerbase

        passed, detail = over25_soccerbase.over_elite_gate(self._hot_home(), self._hot_away())
        self.assertTrue(passed, detail)

    def test_elite_gate_fails_when_combined_scoring_is_low(self):
        import over25_soccerbase

        away = [(1, 1)] * 10  # 1.0/game → combined well under the floor
        passed, _ = over25_soccerbase.over_elite_gate(self._hot_home(), away)
        self.assertFalse(passed)

    def test_elite_gate_fails_when_host_did_not_just_blank(self):
        import over25_soccerbase

        home = [(2, 1)] * 10  # scored in the last game → no reversion trigger
        passed, _ = over25_soccerbase.over_elite_gate(home, self._hot_away())
        self.assertFalse(passed)

    def test_elite_gate_needs_min_games(self):
        import over25_soccerbase

        passed, detail = over25_soccerbase.over_elite_gate([(0, 1)] * 5, self._hot_away())
        self.assertFalse(passed)
        self.assertIn("thin", detail)

    def _elite_item(self, home, away="Getafe"):
        return {
            "match": {"home": home, "away": away, "date": "2026-12-20", "league": "Test Liga"},
            "poisson": {"over25_prob": 71.0, "under25_prob": 29.0,
                        "home_lambda": 1.6, "away_lambda": 1.5},
            "over": {"tier": None, "confidence": "HIGH", "kelly": 2.0, "score": 11,
                     "details": {}},
        }

    def test_elite_is_shown_in_its_own_block(self):
        import over25_soccerbase

        report, *_ = over25_soccerbase.build_report(
            [], [], [], [], [], [], [], [], ["2026-12-20"], 1000, 1.9, 2.1,
            include_yesterday=False, include_header=False, include_footer=False,
            elite_over=[self._elite_item("LASK Linz")])
        self.assertIn("Over 2.5 Elite", report)
        self.assertIn("LASK Linz vs Getafe", report)

    def test_elite_goes_to_over_elite_list_only(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"), \
                     patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prob": 71.0,
                          "prediction": "over"}],
                        kind="over_elite")
                    caution = prediction_tracker.load_caution_history()
                    main_history_written = os.path.exists("history.json")
            finally:
                os.chdir(old_cwd)
        self.assertEqual(len(caution["over_elite"]), 1)
        self.assertEqual(caution["over_elite"][0]["type"], "over_elite")
        self.assertEqual(caution["caution"], [])
        self.assertFalse(main_history_written)

    def test_settle_uses_over_under_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "Goal Fest FC", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "over"}],
                        kind="over_elite")
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "over"}],
                        kind="over_elite")
                    with patch.object(fetch_results, "fetch_match_results", return_value=[
                        {"home_team": "Goal Fest FC", "away_team": "Getafe", "score": "2-2", "source": "test"},
                        {"home_team": "LASK Linz", "away_team": "Getafe", "score": "1-0", "source": "test"},
                    ]):
                        out = prediction_tracker.settle_caution_predictions()
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(out["settled"], 2)
        results = {p["home_team"]: p["result"] for p in caution["over_elite"]}
        self.assertEqual(results["Goal Fest FC"], "win")
        self.assertEqual(results["LASK Linz"], "loss")


class TestBttsYesEliteLane(unittest.TestCase):
    """The strict >=90% 'BTTS Yes Elite' lane (both sides live in both-teams-scored games and scoring)."""

    def _live_side(self, gf=2, ga=1):
        return [(gf, ga)] * 10

    def test_elite_gate_passes_on_the_strict_scenario(self):
        import btts_soccerbase

        passed, detail = btts_soccerbase.btts_yes_elite_gate(
            self._live_side(2, 1), self._live_side(2, 2))
        self.assertTrue(passed, detail)

    def test_elite_gate_fails_when_a_side_rarely_concedes(self):
        import btts_soccerbase

        away = [(2, 0)] * 10  # clean sheets everywhere → BTTS rate 0%
        passed, _ = btts_soccerbase.btts_yes_elite_gate(self._live_side(2, 1), away)
        self.assertFalse(passed)

    def test_elite_gate_fails_when_a_side_under_scores(self):
        import btts_soccerbase

        away = [(1, 1)] * 10  # 1.0/game → below the scoring floor
        passed, _ = btts_soccerbase.btts_yes_elite_gate(self._live_side(2, 1), away)
        self.assertFalse(passed)

    def test_elite_gate_needs_min_games(self):
        import btts_soccerbase

        passed, detail = btts_soccerbase.btts_yes_elite_gate([(2, 1)] * 5, self._live_side(2, 2))
        self.assertFalse(passed)
        self.assertIn("thin", detail)

    def _elite_item(self, home, away="Getafe"):
        return {
            "match": {"home": home, "away": away, "date": "2026-12-20", "league": "Test Liga"},
            "poisson": {"btts_yes_prob": 71.0, "btts_no_prob": 29.0,
                        "home_lambda": 1.6, "away_lambda": 1.5},
            "yes": {"tier": None, "confidence": "HIGH", "kelly": 2.0, "score": 11,
                    "details": {}},
            "no": {"tier": None, "confidence": "LOW", "kelly": 0.0, "score": 3,
                   "details": {}},
        }

    def test_elite_is_shown_in_its_own_block(self):
        import btts_soccerbase

        report, *_ = btts_soccerbase.build_report(
            [], [], [], [], [], [], ["2026-12-20"], 1.9, 2.1,
            include_yesterday=False, include_header=False, include_footer=False,
            elite_yes=[self._elite_item("LASK Linz")])
        self.assertIn("BTTS Yes Elite", report)
        self.assertIn("LASK Linz vs Getafe", report)

    def test_elite_goes_to_btts_yes_elite_list_only(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"), \
                     patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prob": 71.0,
                          "prediction": "yes"}],
                        kind="btts_yes_elite")
                    caution = prediction_tracker.load_caution_history()
                    main_history_written = os.path.exists("history.json")
            finally:
                os.chdir(old_cwd)
        self.assertEqual(len(caution["btts_yes_elite"]), 1)
        self.assertEqual(caution["btts_yes_elite"][0]["type"], "btts_yes_elite")
        self.assertEqual(caution["caution"], [])
        self.assertFalse(main_history_written)

    def test_settle_uses_btts_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "Goal Fest FC", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "yes"}],
                        kind="btts_yes_elite")
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "yes"}],
                        kind="btts_yes_elite")
                    with patch.object(fetch_results, "fetch_match_results", return_value=[
                        {"home_team": "Goal Fest FC", "away_team": "Getafe", "score": "2-2", "source": "test"},
                        {"home_team": "LASK Linz", "away_team": "Getafe", "score": "1-0", "source": "test"},
                    ]):
                        out = prediction_tracker.settle_caution_predictions()
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(out["settled"], 2)
        results = {p["home_team"]: p["result"] for p in caution["btts_yes_elite"]}
        self.assertEqual(results["Goal Fest FC"], "win")
        self.assertEqual(results["LASK Linz"], "loss")


class TestBttsNoEliteLane(unittest.TestCase):
    """The strict >=90% 'BTTS No Elite' lane (reliable visitor vs a low-event host)."""

    def _quiet_home(self, quiet=8, total=10):
        return [(1, 0)] * quiet + [(3, 3)] * (total - quiet)

    def _reliable_away(self):
        return [(2, 1)] * 10

    def test_elite_gate_passes_on_the_strict_scenario(self):
        import btts_soccerbase

        passed, detail = btts_soccerbase.btts_no_elite_gate(
            self._quiet_home(), self._reliable_away())
        self.assertTrue(passed, detail)

    def test_elite_gate_fails_when_host_is_not_quiet(self):
        import btts_soccerbase

        home = self._quiet_home(quiet=7)  # only 7 of 10 under 2.5
        passed, _ = btts_soccerbase.btts_no_elite_gate(home, self._reliable_away())
        self.assertFalse(passed)

    def test_elite_gate_fails_when_visitor_does_not_score(self):
        import btts_soccerbase

        away = [(0, 1)] * 10  # never scores → cannot keep btts-no alive on the road
        passed, _ = btts_soccerbase.btts_no_elite_gate(self._quiet_home(), away)
        self.assertFalse(passed)

    def test_elite_gate_needs_min_games(self):
        import btts_soccerbase

        passed, detail = btts_soccerbase.btts_no_elite_gate([(1, 0)] * 5, self._reliable_away())
        self.assertFalse(passed)
        self.assertIn("thin", detail)

    def _elite_item(self, home, away="Getafe"):
        return {
            "match": {"home": home, "away": away, "date": "2026-12-20", "league": "Test Liga"},
            "poisson": {"btts_yes_prob": 29.0, "btts_no_prob": 71.0,
                        "home_lambda": 0.8, "away_lambda": 1.6},
            "yes": {"tier": None, "confidence": "LOW", "kelly": 0.0, "score": 3,
                    "details": {}},
            "no": {"tier": None, "confidence": "HIGH", "kelly": 2.0, "score": 11,
                   "details": {}},
        }

    def test_elite_is_shown_in_its_own_block(self):
        import btts_soccerbase

        report, *_ = btts_soccerbase.build_report(
            [], [], [], [], [], [], ["2026-12-20"], 1.9, 2.1,
            include_yesterday=False, include_header=False, include_footer=False,
            elite_no=[self._elite_item("LASK Linz")])
        self.assertIn("BTTS No Elite", report)
        self.assertIn("LASK Linz vs Getafe", report)

    def test_elite_goes_to_btts_no_elite_list_only(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"), \
                     patch.object(prediction_tracker, "HISTORY_FILE", "history.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prob": 71.0,
                          "prediction": "no"}],
                        kind="btts_no_elite")
                    caution = prediction_tracker.load_caution_history()
                    main_history_written = os.path.exists("history.json")
            finally:
                os.chdir(old_cwd)
        self.assertEqual(len(caution["btts_no_elite"]), 1)
        self.assertEqual(caution["btts_no_elite"][0]["type"], "btts_no_elite")
        self.assertEqual(caution["caution"], [])
        self.assertFalse(main_history_written)

    def test_settle_uses_btts_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.object(prediction_tracker, "CAUTION_HISTORY_FILE", "caution.json"):
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "Quiet FC", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "no"}],
                        kind="btts_no_elite")
                    prediction_tracker.record_caution_predictions(
                        "2026-12-01",
                        [{"home": "LASK Linz", "away": "Getafe",
                          "league": "Austrian Bundesliga", "date": "2026-12-01",
                          "confidence": "elite", "prediction": "no"}],
                        kind="btts_no_elite")
                    with patch.object(fetch_results, "fetch_match_results", return_value=[
                        {"home_team": "Quiet FC", "away_team": "Getafe", "score": "0-0", "source": "test"},
                        {"home_team": "LASK Linz", "away_team": "Getafe", "score": "2-2", "source": "test"},
                    ]):
                        out = prediction_tracker.settle_caution_predictions()
                    caution = prediction_tracker.load_caution_history()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(out["settled"], 2)
        results = {p["home_team"]: p["result"] for p in caution["btts_no_elite"]}
        self.assertEqual(results["Quiet FC"], "win")
        self.assertEqual(results["LASK Linz"], "loss")


class EliteFloorTests(unittest.TestCase):
    """The shared ELITE_MIN_PROB floor must stay wired into every Elite lane.

    Each Elite lane is a form-pattern gate with no probability check of its own,
    so without this floor it publishes picks well under its "90%+" banner (the
    C Palace 83.5% and CR Belouizdad 82.9% losses).  The floor is applied at the
    call site in each engine, so pin the wiring at source level.
    """

    # engine source file -> number of Elite lanes in it (each needs the check)
    LANE_SITES = {
        "home_win_soccerbase.py": 1,   # Home Elite
        "oo05_soccerbase.py": 2,       # Team Score Elite (home + away)
        "over25_soccerbase.py": 2,     # Under Elite + Over Elite
        "btts_soccerbase.py": 2,       # BTTS Yes Elite + BTTS No Elite
    }

    def test_floor_is_a_probability(self):
        self.assertIsInstance(config.ELITE_MIN_PROB, (int, float))
        self.assertGreater(config.ELITE_MIN_PROB, 0.0)
        self.assertLessEqual(config.ELITE_MIN_PROB, 1.0)

    def test_floor_wired_into_every_elite_lane(self):
        for filename, lanes in self.LANE_SITES.items():
            with self.subTest(engine=filename):
                with open(filename, "r", encoding="utf-8") as f:
                    source = f.read()
                self.assertIn(
                    "ELITE_MIN_PROB", source,
                    f"{filename} no longer uses ELITE_MIN_PROB",
                )
                found = source.count("< ELITE_MIN_PROB")
                self.assertEqual(
                    found, lanes,
                    f"{filename} should gate {lanes} Elite lane(s) on "
                    f"ELITE_MIN_PROB; found {found}",
                )


if __name__ == "__main__":
    unittest.main()
