"""``min_children`` coverage finds a donor row for every parent a row can reach.

Rows are offered to the owed parents in a seeded order. A parent that few
rows can reach must not cost the parents behind it the rows visited before
its own: each parent still owed after the first pass takes any eligible row
whose parent can spare it.
"""

from collections import Counter

import numpy as np
import pytest

from misata.simulator.foreign_keys import ForeignKeysMixin


class _Host:
    def __init__(self, seed: int):
        self.rng = np.random.default_rng(seed)


def _reassign(seed, values, needed, *, floor=lambda p: 0, eligibility=None, partition=None):
    values = np.asarray(values, dtype=object)
    batch = Counter(values.tolist())
    unplaced = ForeignKeysMixin._reassign_rows(
        _Host(seed), values, list(needed), batch, count=lambda p: batch[p], floor=floor,
        eligibility=eligibility, partition=partition)
    return values, unplaced


def _narrow_head():
    """A busy parent A; B in force only at moment 0, C at every moment.

    One row sits at moment 0, so the only cover gives that row to B and any
    other row to C.
    """
    values = ["A"] * 10
    moments = np.arange(10, dtype=np.int64) * 10
    return values, (({"B": 0, "C": 0}, moments, {"B": 0}))


@pytest.mark.parametrize("seed", range(200))
def test_a_parent_few_rows_reach_does_not_starve_the_parents_behind_it(seed):
    values, eligibility = _narrow_head()
    placed, unplaced = _reassign(seed, values, ["B", "C"], eligibility=eligibility)
    assert unplaced == []
    assert placed[0] == "B"
    assert "C" in placed.tolist()


def test_a_parent_no_row_reaches_is_reported_unplaced():
    values = ["A"] * 10
    moments = np.arange(10, dtype=np.int64) * 10
    eligibility = ({"B": 1_000, "C": 0}, moments, {})
    placed, unplaced = _reassign(3, values, ["B", "C"], eligibility=eligibility)
    assert unplaced == ["B"]
    assert "C" in placed.tolist() and "B" not in placed.tolist()


def test_a_donor_keeps_its_own_minimum():
    # A and D each hold exactly what they are owed: nothing can be given away.
    placed, unplaced = _reassign(5, ["A", "D"], ["B"], floor=lambda p: 1)
    assert unplaced == ["B"]
    assert placed.tolist() == ["A", "D"]


def test_a_row_is_only_given_inside_its_partition():
    values = ["A", "A", "A", "E"]
    partition = ({"B": "t1", "C": "t2"}, np.array(["t1", "t1", "t1", "t2"], dtype=object))
    for seed in range(50):
        placed, unplaced = _reassign(seed, values, ["B", "C"], partition=partition)
        assert unplaced == [], seed
        assert placed[3] == "C"
        assert "B" in placed[:3].tolist()


def test_nothing_changes_when_the_first_pass_covers_every_parent():
    values = ["A"] * 6 + ["D"] * 6
    first, unplaced = _reassign(9, values, ["B", "C"])
    assert unplaced == []
    rng = np.random.default_rng(9)
    order = rng.permutation(12)
    expected = np.asarray(values, dtype=object)
    expected[order[0]], expected[order[1]] = "B", "C"
    assert first.tolist() == expected.tolist()
