import pytest

from implementations.p2r_icanet.scoring import TYPES, score_clarity


def overall(*values):
    return score_clarity({"types": TYPES, "clarity_l3": values})["overall"]


def test_uses_continuous_subscores_even_when_the_overall_grade_is_the_same():
    for value in (60.1, 66.7, 79.67, 99.7):
        assert overall(value, 100, 100, 100) == value
    assert overall(100, 100, 100, 100) == 100
    assert overall(100, 0, 100, 100) == 0


def test_additional_blur_reduces_clarity_and_type_order_does_not_matter():
    assert overall(60, 60, 100, 100) == pytest.approx(56.8)
    assert overall(95, 95, 95, 95) == pytest.approx(94.7625)
    assert overall(100, 60, 100, 60) == overall(60, 60, 100, 100)
    scores = [overall(v, 60, 90, 85) for v in range(101)]
    assert scores == sorted(scores)


def test_returns_labelled_subscores_and_rejects_incomplete_reports():
    names = tuple(reversed(TYPES))
    result = score_clarity({"types": names, "clarity_l3": [90, 95, 75, 55]})
    assert result["by_type"] == {"haze": 90, "detail_loss": 95, "motion": 75, "defocus": 55}
    for invalid in ([90, 80], [100, None, 90, 70], [100, 101, 90, 70], [0, float("nan"), 90, 70]):
        with pytest.raises(ValueError):
            overall(*invalid)
    with pytest.raises(ValueError):
        score_clarity({"types": ["defocus"] * 4, "clarity_l3": [50] * 4})
