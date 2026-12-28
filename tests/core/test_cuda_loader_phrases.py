from core.hardware import classify_cuda_load_failure


def test_missing_runtime_phrases():
    for message in ("Could not locate cudnn_ops64_9.dll", "cublas64_12.dll was not found"):
        assert classify_cuda_load_failure(message) == "runtime_libs"
    assert classify_cuda_load_failure("model.bin was not found") == "unknown"
