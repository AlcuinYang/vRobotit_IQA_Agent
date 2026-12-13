"""Continuous overall clarity for the P2R HTTP implementation (0–100, higher is clearer)."""

import math


TYPES = ("defocus", "motion", "detail_loss", "haze")
SCORE_VERSION = "clarity2"


def score_clarity(continuous):
    """Fuse the four image-level posterior expectations, in clarity units.

    Each input is 100 * (1 - E[type severity] / 3), before any rounding.
    The lowest subscore sets the starting point. Reduce it in proportion to
    the dominant blur severity times the mean severity of the other three.
    A single blur keeps its subscore. This fixed rule has no fitted parameters.
    """
    names = continuous["types"]
    values = continuous["clarity_l3"]
    if len(names) != len(TYPES) or set(names) != set(TYPES) or len(values) != len(TYPES):
        raise ValueError("Expected one clarity subscore for each of the four blur types")
    if any(isinstance(v, bool) or not isinstance(v, (int, float))
           or not math.isfinite(v) or not 0 <= v <= 100 for v in values):
        raise ValueError("Clarity subscores must be finite numbers between 0 and 100")

    by_type = dict(zip(names, values))
    primary, *others = sorted(values)
    primary_severity = (100 - primary) / 100
    secondary_severity = math.fsum((100 - v) / 100 for v in others) / len(others)
    overall = primary * (1 - primary_severity * secondary_severity)
    return {"version": SCORE_VERSION, "by_type": by_type, "overall": overall}
