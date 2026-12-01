"""A realism finding states its measurement on the side of the limit it crossed.

A gzip ratio of 4.15 against a limit of 4 is reported as "4.2x", not "4x",
and a share of 39.8% against a floor of 40% as "39.8%", not "40%": a rounded
figure that lands on the limit reads as a pass.
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

from misata.tells import _check_text_diversity, _past


def test_past_keeps_a_value_on_its_side_of_the_limit():
    assert _past(4.15, 4.0) == "4.2"
    assert _past(4.004, 4.0) == "4.004"
    assert _past(5.6, 4.0) == "6"
    assert _past(39.8, 40.0) == "39.8"
    assert _past(12.0, 40.0) == "12"
    assert _past(0.149, 0.15, places=2) == "0.149"


def _sentences(seed: int, words: int, size: int = 600) -> pd.Series:
    rng = np.random.default_rng(seed)
    vocab = [f"w{i}" for i in range(words)]
    return pd.Series([" ".join(rng.choice(vocab, 12)) + "." for _ in range(size)])


def test_diversity_message_states_a_ratio_past_its_limit():
    check = _check_text_diversity("reviews", "body", _sentences(1, 15))
    assert 4.0 < check.evidence["gzip_ratio"] < 4.5
    ratio = re.search(r"compresses ([\d.]+)x", check.message)
    assert ratio and float(ratio.group(1)) > 4.0, check.message
