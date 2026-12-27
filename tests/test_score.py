import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import score                                                          # noqa: E402


def test_envelope_counts_each_outcome():
    truth = {"a#p1": {"total": "$1,000.00", "tax": "5.00", "subtotal": "9.00", "discount": ""}}
    got = {"a#p1": {"envelope": {"total": "1000.00", "tax": "", "subtotal": "8.00",
                                 "discount": "0%"}}}
    assert score.score_envelope(truth, got) == {
        "right": 1, "wrong": 1, "blank": 1, "invented": 1}


def test_a_page_with_no_output_scores_blank():
    assert score.score_envelope({"a#p1": {"total": "5"}}, {})["blank"] == 1
