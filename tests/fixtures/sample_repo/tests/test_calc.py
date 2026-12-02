"""Math tests."""

from calc import compute_total


def test_compute_total():
    assert compute_total([1.0, 2.0, 3.0]) == 6.0
