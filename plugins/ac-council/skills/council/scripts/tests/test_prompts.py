import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import prompts

QUESTION = "Should we migrate the billing service off Postgres onto DynamoDB?"


class TestLenses(unittest.TestCase):
    def test_defines_exactly_the_five_council_lenses(self):
        self.assertEqual(
            set(prompts.LENSES),
            {"contrarian", "executor", "first_principles", "expansionist", "outsider"},
        )

    def test_every_lens_has_a_title_and_brief(self):
        for key, lens in prompts.LENSES.items():
            self.assertTrue(lens["title"], key)
            self.assertTrue(lens["brief"], key)


class TestSeatPrompt(unittest.TestCase):
    def test_embeds_the_framed_question_verbatim(self):
        text = prompts.seat_prompt("contrarian", QUESTION)
        self.assertIn(QUESTION, text)

    def test_names_the_assigned_lens(self):
        text = prompts.seat_prompt("executor", QUESTION)
        self.assertIn(prompts.LENSES["executor"]["title"], text)

    def test_does_not_leak_other_lenses_into_the_prompt(self):
        text = prompts.seat_prompt("executor", QUESTION)
        self.assertNotIn(prompts.LENSES["contrarian"]["title"], text)

    def test_instructs_the_seat_not_to_hedge(self):
        text = prompts.seat_prompt("outsider", QUESTION)
        self.assertIn("hedge", text.lower())

    def test_states_the_word_budget(self):
        text = prompts.seat_prompt("first_principles", QUESTION)
        self.assertIn("150", text)
        self.assertIn("300", text)

    def test_rejects_unknown_lens(self):
        with self.assertRaises(KeyError):
            prompts.seat_prompt("devils_advocate", QUESTION)

    def test_identical_question_yields_identical_body_across_lenses(self):
        # The framed question must reach every seat byte-identically.
        a = prompts.seat_prompt("contrarian", QUESTION)
        b = prompts.seat_prompt("executor", QUESTION)
        marker = prompts.QUESTION_OPEN
        self.assertEqual(a.split(marker, 1)[1], b.split(marker, 1)[1])


class TestReviewPrompt(unittest.TestCase):
    def setUp(self):
        self.lettered = [("A", "first take"), ("B", "second take"), ("C", "third take")]

    def test_includes_every_lettered_response(self):
        text = prompts.review_prompt(QUESTION, self.lettered)
        for letter, body in self.lettered:
            self.assertIn("Response %s" % letter, text)
            self.assertIn(body, text)

    def test_never_reveals_seat_or_vendor_identity(self):
        text = prompts.review_prompt(QUESTION, self.lettered)
        for leaked in ("gpt", "gemini", "claude", "terra", "opus", "contrarian"):
            self.assertNotIn(leaked, text.lower())

    def test_asks_the_three_review_questions(self):
        text = prompts.review_prompt(QUESTION, self.lettered).lower()
        self.assertIn("strongest", text)
        self.assertIn("blind spot", text)
        # Matches both "miss" and "missed" so wording tweaks do not break it.
        self.assertIn("miss", text)

    def test_demands_the_exact_ranking_header(self):
        text = prompts.review_prompt(QUESTION, self.lettered)
        self.assertIn("FINAL RANKING:", text)

    def test_shows_the_ranking_format_example(self):
        text = prompts.review_prompt(QUESTION, self.lettered)
        self.assertIn("1. Response", text)


if __name__ == "__main__":
    unittest.main()
