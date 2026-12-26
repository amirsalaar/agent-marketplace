#!/usr/bin/env python3
"""Anonymization, ranking parsing, and vote aggregation. Stdlib only.

All arithmetic that decides the leaderboard lives here so that no model is ever
asked to compute a tally.
"""

import random
import re

RANKING_HEADER = "FINAL RANKING:"
LABEL_PATTERN = re.compile(r"Response\s+([A-Z])\b")


def assign_letters(seat_ids, seed):
    """Map seat ids to anonymous letters using a seeded, reproducible shuffle."""
    letters = [chr(65 + i) for i in range(len(seat_ids))]
    # Seeded explicitly so a rerun of the same manifest reproduces the mapping.
    random.Random(seed).shuffle(letters)
    return dict(zip(seat_ids, letters))


def parse_ranking(text):
    """Extract the letters of the last FINAL RANKING block, best first."""
    if RANKING_HEADER not in text:
        return []
    # Take the last block: models sometimes emit a draft then a correction.
    section = text.rsplit(RANKING_HEADER, 1)[1]
    ordered = []
    for match in LABEL_PATTERN.findall(section):
        if match not in ordered:
            ordered.append(match)
    return ordered


def aggregate(reviews, letters, seats):
    """Compute Borda points and mean rank per seat and per vendor."""
    inverse = dict((letter, seat_id) for seat_id, letter in letters.items())
    vendor_of = dict((seat["id"], seat["vendor"]) for seat in seats)
    seat_count = len(seats)

    positions = dict((seat["id"], []) for seat in seats)
    borda = dict((seat["id"], 0) for seat in seats)
    unparsed = []

    for reviewer in sorted(reviews):
        ordered = parse_ranking(reviews[reviewer])
        if not ordered:
            unparsed.append(reviewer)
            continue
        for index, letter in enumerate(ordered):
            seat_id = inverse.get(letter)
            if seat_id is None:
                # Reviewer referenced a label no seat holds. Drop it rather than
                # guessing which seat was meant.
                continue
            rank = index + 1
            positions[seat_id].append(rank)
            borda[seat_id] += seat_count - rank

    by_seat = []
    for seat in seats:
        seat_id = seat["id"]
        ranks = positions[seat_id]
        by_seat.append(
            {
                "seat": seat_id,
                "vendor": vendor_of[seat_id],
                "letter": letters.get(seat_id),
                "borda": borda[seat_id],
                "mean_rank": (sum(ranks) / float(len(ranks))) if ranks else None,
                "ballots": len(ranks),
            }
        )
    # Best first: most Borda points wins, ties broken by lower mean rank.
    by_seat.sort(key=lambda row: (-row["borda"], row["mean_rank"] or seat_count + 1))

    vendor_rows = {}
    for row in by_seat:
        bucket = vendor_rows.setdefault(
            row["vendor"], {"vendor": row["vendor"], "borda": 0, "seats": 0, "_ranks": []}
        )
        bucket["borda"] += row["borda"]
        bucket["seats"] += 1
        if row["mean_rank"] is not None:
            bucket["_ranks"].append(row["mean_rank"])

    by_vendor = []
    for bucket in vendor_rows.values():
        ranks = bucket.pop("_ranks")
        bucket["mean_rank"] = (sum(ranks) / float(len(ranks))) if ranks else None
        by_vendor.append(bucket)
    by_vendor.sort(key=lambda row: -row["borda"])

    return {
        "by_seat": by_seat,
        "by_vendor": by_vendor,
        "unparsed_reviewers": unparsed,
    }
