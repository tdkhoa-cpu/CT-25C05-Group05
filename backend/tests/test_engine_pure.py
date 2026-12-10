"""Unit tests for app.engine (pure functions, standard library only).

No database, no web framework. Each test uses a value from the proposal's
hand calculations (Sections 3.1.4 and 3.2.4), so a failure points to the formula, not the API.

Run from the backend folder:
    python -m unittest discover -s tests -p "test_engine_pure.py" -v
"""

import unittest

from app import engine as e


class BktTests(unittest.TestCase):
    def test_correct_answer_hand_value(self):
        # 0.27 / 0.445 = 0.6067, then + (1 - 0.6067) * 0.15 = 0.6657 -> 0.67
        self.assertAlmostEqual(e.bkt_update(0.30, True), 0.6657, places=3)

    def test_wrong_answer_hand_value(self):
        # 0.03 / 0.555 = 0.0541, then + (1 - 0.0541) * 0.15 = 0.1960 -> 0.20
        self.assertAlmostEqual(e.bkt_update(0.30, False), 0.1960, places=3)

    def test_correct_raises_and_wrong_lowers(self):
        self.assertGreater(e.bkt_update(0.40, True), 0.40)
        self.assertLess(e.bkt_update(0.40, False), 0.40)

    def test_stays_in_unit_interval_on_grid(self):
        for p in (0.0, 0.001, 0.5, 0.999, 1.0):
            for ok in (True, False):
                value = e.bkt_update(p, ok)
                self.assertTrue(0.0 <= value <= 1.0, (p, ok, value))


class AncestorTests(unittest.TestCase):
    EDGES = [("a", "b"), ("a", "c"), ("b", "d"), ("c", "d"), ("d", "e")]

    def test_ancestors_of_leaf(self):
        self.assertEqual(sorted(e.ancestors(self.EDGES, "e")), ["a", "b", "c", "d"])

    def test_no_ancestors(self):
        self.assertEqual(e.ancestors(self.EDGES, "a"), [])

    def test_terminates_on_cycle(self):
        # Cycles are rejected by the database, but the search must still stop.
        self.assertEqual(sorted(e.ancestors([("a", "b"), ("b", "a")], "a")), ["b"])


class DiagnosisTests(unittest.TestCase):
    def test_confirmed_gap(self):
        # phys_mem 0.25 < tau_gap 0.40
        label, root, p_root = e.diagnose(
            "page_faults", {"phys_mem": 0.25, "virtual_mem": 0.55}, 0.85, 0.40
        )
        self.assertEqual((label, root, p_root), ("CONFIRMED_GAP", "phys_mem", 0.25))

    def test_slip_noise_when_all_ancestors_strong(self):
        label, _, _ = e.diagnose("x", {"a": 0.90, "b": 0.88, "c": 0.86}, 0.85, 0.40)
        self.assertEqual(label, "SLIP_NOISE")

    def test_uncertain_gap_between_thresholds(self):
        label, root, p_root = e.diagnose("x", {"a": 0.90, "b": 0.60}, 0.85, 0.40)
        self.assertEqual((label, root, p_root), ("UNCERTAIN_GAP", "b", 0.60))

    def test_no_ancestors_returns_failed_concept(self):
        self.assertEqual(e.diagnose("x", {}, 0.85, 0.40), ("UNCERTAIN_GAP", "x", None))


class ClassTestWeightTests(unittest.TestCase):
    def test_hard_item_hand_value(self):
        # c = 19, n = 28 -> p = 20/30 = 0.667, penalty = -10 * 1.667 = -16.7
        w = e.test_weight(19, 28)
        self.assertAlmostEqual(w["penalty"], -16.7, places=1)
        self.assertFalse(w["uniform"])

    def test_minimum_sample_rule_boundary(self):
        self.assertTrue(e.test_weight(6, 19)["uniform"])
        self.assertFalse(e.test_weight(6, 20)["uniform"])

    def test_uniform_weights_are_base_and_gamma_times_base(self):
        w = e.test_weight(6, 10, gamma=1.0, base=10)
        self.assertEqual((w["reward"], w["penalty"]), (10.0, -10.0))

    def test_gamma_changes_penalty_not_reward(self):
        a = e.test_weight(21, 34, gamma=1.0)
        b = e.test_weight(21, 34, gamma=2.0)
        self.assertEqual(a["reward"], b["reward"])
        self.assertAlmostEqual(b["penalty"], 2 * a["penalty"])

    def test_wrong_easy_item_costs_more_than_wrong_hard_item(self):
        easy = e.test_weight(24, 28)  # p ~ 0.83
        hard = e.test_weight(17, 41)  # p ~ 0.42
        self.assertLess(easy["penalty"], hard["penalty"])


class ScoreTestTests(unittest.TestCase):
    def test_right_wrong_and_skipped(self):
        w_uniform = e.test_weight(6, 10)  # reward 10, penalty -10
        w_hard = e.test_weight(17, 41)  # reward ~15.8, penalty ~-14.2
        items = [(1, "A", w_uniform), (2, "B", w_uniform), (3, "B", w_hard)]
        total, rows = e.score_test(items, {1: "A", 2: "C", 3: None})
        self.assertEqual(total, 0.0)  # +10 right, -10 wrong, 0 skipped
        self.assertEqual([r["status"] for r in rows], ["Right", "Wrong", "Skipped"])
        self.assertEqual(rows[2]["points"], 0.0)


class EloTests(unittest.TestCase):
    def test_expected_score_equal_ratings(self):
        self.assertAlmostEqual(e.expected_score(1500, 1500), 0.5)

    def test_expected_score_hand_value(self):
        self.assertAlmostEqual(e.expected_score(1500, 1560), 0.415, places=3)

    def test_win_against_stronger_gains_more(self):
        self.assertGreater(
            e.elo_delta(1400, 1550, 1.0, 32), e.elo_delta(1400, 1400, 1.0, 32)
        )

    def test_hand_delta_for_win(self):
        self.assertEqual(e.elo_delta(1500, 1560, 1.0, 32), 19)

    def test_apply_elo_floor(self):
        self.assertEqual(e.apply_elo(1005, -50), 1000)

    def test_decay_one_half_life_halves_distance_to_baseline(self):
        self.assertAlmostEqual(e.decay_elo(1600, 14, 14), 1550.0, places=6)
        self.assertAlmostEqual(e.decay_elo(1300, 14, 14), 1400.0, places=6)

    def test_decay_zero_idle_is_unchanged(self):
        self.assertEqual(e.decay_elo(1700, 0, 14), 1700)

    def test_decay_negative_idle_is_clamped_to_zero(self):
        self.assertEqual(e.decay_elo(1600, -5, 14), 1600)

class EssayTests(unittest.TestCase):
    def test_threshold_boundary(self):
        self.assertEqual(e.essay_to_observation(0.69), (0.69, 0))
        self.assertEqual(e.essay_to_observation(0.70), (0.70, 1))

    def test_clamping(self):
        self.assertEqual(e.essay_to_observation(1.5), (1.0, 1))
        self.assertEqual(e.essay_to_observation(-0.2), (0.0, 0))

    def test_nan_is_rejected(self):
        with self.assertRaises(ValueError):
            e.essay_to_observation(float("nan"))

    def test_non_numeric_is_rejected(self):
        with self.assertRaises(ValueError):
            e.essay_to_observation("high")


class GradingTests(unittest.TestCase):
    def test_mcq_is_case_insensitive_and_trimmed(self):
        self.assertEqual(e.grade_mcq(" a ", "A"), 1.0)
        self.assertEqual(e.grade_mcq("B", "A"), 0.0)

    def test_fill_blank_normalises_case_space_and_punctuation(self):
        # Rule chosen: punctuation becomes a space, then whitespace is collapsed.
        self.assertEqual(e.grade_fill_blank("  Virtual Memory. ", ["virtual memory"]), 1.0)

    def test_fill_blank_hyphen_matches_space(self):
        self.assertEqual(e.grade_fill_blank("virtual-memory", ["virtual memory"]), 1.0)

    def test_fill_blank_wrong_answer(self):
        self.assertEqual(e.grade_fill_blank("paging", ["virtual memory"]), 0.0)

    def test_normalise_text(self):
        self.assertEqual(e.normalise_text("  Page-Table,  Entry! "), "page table entry")

    def test_normalise_text_preserves_unicode_accents(self):
        self.assertEqual(e.normalise_text("  Bộ-nhớ,  ảo! "), "bộ nhớ ảo")
        self.assertEqual(e.grade_fill_blank("Bộ nhớ", ["bộ nhớ"]), 1.0)


class MasteryGateTests(unittest.TestCase):
    def test_four_complete_days_give_mastered(self):
        res = e.mastery_status(0.90, complete_days=4)
        self.assertEqual(res["status"], "Mastered")
        self.assertTrue(res["mastered"])

    def test_three_complete_days_do_not_give_mastered(self):
        res = e.mastery_status(0.90, complete_days=3)
        self.assertEqual(res["status"], "Developing")
        self.assertFalse(res["mastered"])

    def test_incomplete_day_is_not_counted(self):
        days = [
            {"day": "2026-11-26", "resolved": 10},
            {"day": "2026-11-27", "resolved": 10},
            {"day": "2026-11-28", "resolved": 10},
            {"day": "2026-11-29", "resolved": 7},
        ]
        complete = e.count_complete_days(days, set_size=10)
        self.assertEqual(complete, 3)
        self.assertEqual(e.mastery_status(0.95, complete)["status"], "Developing")

    def test_timed_out_item_is_not_sent_to_bkt(self):
        self.assertEqual(e.apply_attempt_to_mastery(0.30, False, timed_out=True), 0.30)
        self.assertEqual(e.apply_attempt_to_mastery(0.30, True, timed_out=True), 0.30)


if __name__ == "__main__":
    unittest.main()