"""Regression: the float01 option clamp must drop non-finite values.

``normalize_options`` coerces ``vad_threshold`` through ``max(0.0, min(1.0, f))``.
A NaN reaches that clamp whole: ``min(1.0, nan)`` is ``1.0`` (NaN compares
False, so ``min`` keeps its first argument) and ``max(0.0, 1.0)`` is ``1.0``.
So a client sending ``{"vad_threshold": NaN}`` — JSON that Python's own
``json.loads`` accepts — silently got the MOST aggressive VAD threshold
instead of having the option dropped like every other uncoercible value
(``normalize_options``'s contract, and what ``_coerce_int`` does for the int
options since the sw4 fixpack, whose docstring assumed this clamp already
neutralised NaN).

Hermetic pure-seam test: no socket, no network, no model, no Tk root.
On the pre-fix code the NaN assertions see ``{'vad_threshold': 1.0}`` and
FAIL.
"""
from __future__ import annotations

import math

from core.server.httpd import normalize_options


def test_float01_nan_is_dropped():
    assert normalize_options({"vad_threshold": float("nan")}) == {}


def test_float01_nan_text_is_dropped():
    for raw in ("nan", "NaN", "+nan", " -NaN "):
        assert normalize_options({"vad_threshold": raw}) == {}


def test_float01_infinities_are_dropped():
    # -inf used to clamp to 0.0 and +inf to 1.0; a non-finite value is not a
    # threshold at all, so like the int options it is dropped cleanly.
    assert normalize_options({"vad_threshold": float("inf")}) == {}
    assert normalize_options({"vad_threshold": float("-inf")}) == {}
    assert normalize_options({"vad_threshold": "1e400"}) == {}


def test_float01_finite_values_still_clamp():
    out = normalize_options({"vad_threshold": 0.5})
    assert out == {"vad_threshold": 0.5}
    assert normalize_options({"vad_threshold": 2}) == {"vad_threshold": 1.0}
    assert normalize_options({"vad_threshold": -1}) == {"vad_threshold": 0.0}


def test_finite_options_survive_alongside_a_dropped_nan():
    out = normalize_options({
        "vad_threshold": math.nan,
        "vad_min_silence_ms": 300,
    })
    assert out == {"vad_min_silence_ms": 300}
