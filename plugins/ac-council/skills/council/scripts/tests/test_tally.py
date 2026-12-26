import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import tally

SEAT_IDS = [
    "gpt.contrarian",
    "gpt.executor",
    "gem.first",
    "gem.expansionist",
    "cld.outsider",
]

SEATS = [
    {"id": "gpt.contrarian", "vendor": "gpt"},
    {"id": "gpt.executor", "vendor": "gpt"},
    {"id": "gem.first", "vendor": "gemini"},
    {"id": "gem.expansionist", "vendor": "gemini"},
    {"id": "cld.outsider", "vendor": "claude"},
]


class TestAssignLetters(unittest.TestCase):
    def test_is_deterministic_for_a_given_seed(self):
        first = tally.assign_letters(SEAT_IDS, 0)
        second = tally.assign_letters(SEAT_IDS, 0)
        self.assertEqual(first, second)

    def test_assigns_one_distinct_letter_per_seat(self):
        letters = tally.assign_letters(SEAT_IDS, 0)
        self.assertEqual(sorted(letters.values()), ["A", "B", "C", "D", "E"])
        self.assertEqual(set(letters.keys()), set(SEAT_IDS))

    def test_different_seeds_permute_differently(self):
        # Guards against a no-op shuffle that would leak seat order into letters.
        seeds = [tuple(sorted(tally.assign_letters(SEAT_IDS, s).items())) for s in range(8)]
        self.assertGreater(len(set(seeds)), 1)

    def test_does_not_assign_letters_in_seat_order(self):
        letters = tally.assign_letters(SEAT_IDS, 0)
        naive = {seat: chr(65 + i) for i, seat in enumerate(SEAT_IDS)}
        self.assertNotEqual(letters, naive)


class TestParseRanking(unittest.TestCase):
    def test_parses_numbered_block(self):
        text = (
            "Response A is thorough but narrow.\n"
            "Response B misses the cost angle.\n\n"
            "FINAL RANKING:\n"
            "1. Response C\n"
            "2. Response A\n"
            "3. Response B\n"
        )
        self.assertEqual(tally.parse_ranking(text), ["C", "A", "B"])

    def test_ignores_response_mentions_before_the_block(self):
        text = "Response E is best.\n\nFINAL RANKING:\n1. Response B\n2. Response E\n"
        self.assertEqual(tally.parse_ranking(text), ["B", "E"])

    def test_uses_last_block_when_model_emits_two(self):
        text = (
            "FINAL RANKING:\n1. Response A\n\n"
            "Correction, revised below.\n\n"
            "FINAL RANKING:\n1. Response D\n2. Response A\n"
        )
        self.assertEqual(tally.parse_ranking(text), ["D", "A"])

    def test_returns_empty_when_block_absent(self):
        self.assertEqual(tally.parse_ranking("I decline to rank these."), [])

    def test_returns_empty_when_block_present_but_has_no_labels(self):
        self.assertEqual(tally.parse_ranking("FINAL RANKING:\nthey were all fine\n"), [])

    def test_deduplicates_repeated_letters_keeping_first_position(self):
        text = "FINAL RANKING:\n1. Response A\n2. Response B\n3. Response A\n"
        self.assertEqual(tally.parse_ranking(text), ["A", "B"])


class TestAggregate(unittest.TestCase):
    def setUp(self):
        self.letters = tally.assign_letters(SEAT_IDS, 0)
        self.inverse = dict((v, k) for k, v in self.letters.items())

    def _ballot(self, seat_ids_best_first):
        lines = ["FINAL RANKING:"]
        for index, seat_id in enumerate(seat_ids_best_first, start=1):
            lines.append("%d. Response %s" % (index, self.letters[seat_id]))
        return "\n".join(lines)

    def test_unanimous_winner_ranks_first(self):
        ballot = self._ballot(
            ["cld.outsider", "gpt.contrarian", "gpt.executor", "gem.first", "gem.expansionist"]
        )
        reviews = dict((seat, ballot) for seat in SEAT_IDS)
        result = tally.aggregate(reviews, self.letters, SEATS)
        self.assertEqual(result["by_seat"][0]["seat"], "cld.outsider")
        self.assertEqual(result["by_seat"][0]["mean_rank"], 1.0)
        self.assertEqual(result["by_seat"][0]["ballots"], 5)

    def test_borda_points_reward_higher_placement(self):
        # 5 seats: first place scores 4 points, last scores 0.
        ballot = self._ballot(
            ["cld.outsider", "gpt.contrarian", "gpt.executor", "gem.first", "gem.expansionist"]
        )
        result = tally.aggregate({"gpt.contrarian": ballot}, self.letters, SEATS)
        points = dict((row["seat"], row["borda"]) for row in result["by_seat"])
        self.assertEqual(points["cld.outsider"], 4)
        self.assertEqual(points["gpt.contrarian"], 3)
        self.assertEqual(points["gem.expansionist"], 0)

    def test_records_reviewers_whose_ballot_could_not_be_parsed(self):
        good = self._ballot(["gem.first", "cld.outsider"])
        reviews = {"gpt.contrarian": good, "gpt.executor": "no ranking here"}
        result = tally.aggregate(reviews, self.letters, SEATS)
        self.assertEqual(result["unparsed_reviewers"], ["gpt.executor"])

    def test_seat_never_ranked_reports_zero_ballots(self):
        ballot = self._ballot(["gem.first", "cld.outsider"])
        result = tally.aggregate({"gpt.contrarian": ballot}, self.letters, SEATS)
        rows = dict((row["seat"], row) for row in result["by_seat"])
        self.assertEqual(rows["gpt.executor"]["ballots"], 0)
        self.assertIsNone(rows["gpt.executor"]["mean_rank"])

    def test_aggregates_vendor_totals_across_that_vendors_seats(self):
        ballot = self._ballot(
            ["gpt.contrarian", "gpt.executor", "gem.first", "gem.expansionist", "cld.outsider"]
        )
        result = tally.aggregate({"cld.outsider": ballot}, self.letters, SEATS)
        vendors = dict((row["vendor"], row) for row in result["by_vendor"])
        # gpt held the two best slots: 4 + 3 points.
        self.assertEqual(vendors["gpt"]["borda"], 7)
        self.assertEqual(vendors["gpt"]["seats"], 2)

    def test_ignores_letters_that_map_to_no_seat(self):
        # A reviewer hallucinating "Response Z" must not crash or invent a seat.
        text = "FINAL RANKING:\n1. Response Z\n2. Response %s\n" % self.letters["gem.first"]
        result = tally.aggregate({"gpt.contrarian": text}, self.letters, SEATS)
        rows = dict((row["seat"], row) for row in result["by_seat"])
        self.assertEqual(rows["gem.first"]["ballots"], 1)
        self.assertEqual(len(result["by_seat"]), 5)


if __name__ == "__main__":
    unittest.main()
