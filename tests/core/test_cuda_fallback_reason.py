"""The CUDA fallback reason reads as separate sentences."""

from core.hardware import _RUNTIME_LIBS_REASON, cuda_fallback_reason


def test_error_without_full_stop_gets_one():
    error = "Library cublas64_12.dll is not found or cannot be loaded"
    assert cuda_fallback_reason(error, _RUNTIME_LIBS_REASON) == f"{error}. {_RUNTIME_LIBS_REASON}"


def test_error_with_closing_punctuation_is_kept():
    assert cuda_fallback_reason("CUDA failed.", "Why.") == "CUDA failed. Why."
    assert cuda_fallback_reason(" out of memory! ", "Why.") == "out of memory! Why."


def test_empty_error_leaves_only_the_reason():
    assert cuda_fallback_reason("", "Why.") == "Why."
