import pytest

from toolbox.gui.presentation import estimate_run_seconds


@pytest.mark.parametrize("n,driver,quota,effective,item,batch,seconds", [
    (0, "real", None, 0, 0, 0, [0, 0]),
    (1, "real", None, 1, 0, 0, [13, 23]),
    (1, "fake", None, 1, 0, 0, [10, 20]),
    (3, "real", None, 3, 2, 0, [213, 263]),
    (4, "real", None, 4, 2, 1, [343, 423]),
    (7, "fake", None, 7, 4, 2, [670, 820]),
    (8, "real", 4, 4, 2, 1, [343, 423]),
    (4, "real", 0, 0, 0, 0, [0, 0]),
])
def test_estimate_run_seconds(n, driver, quota, effective, item, batch, seconds):
    pacing = dict(items_per_batch=3, gap_seconds=[90, 100], batch_gap_seconds=[120, 140])
    result = estimate_run_seconds(n, pacing, [10, 20], driver, daily_remaining=quota)
    assert result["seconds"] == seconds
    assert (result["effective_count"], result["item_waits"], result["batch_waits"]) == (effective, item, batch)
    assert result["truncated"] is (n > effective)
