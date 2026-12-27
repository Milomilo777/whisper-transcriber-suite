"""Exercise the ordinary desktop imports and converter without optional engines."""
import importlib
import importlib.util
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENGINES = ("sherpa_onnx", "mlx_whisper", "torch")


def _child(hidden):
    def block_network(event, args):
        if event.startswith("socket.") and event not in ("socket.__new__", "socket.gethostname"):
            raise AssertionError(event)

    sys.addaudithook(block_network)
    profile = Path(os.environ["WTS_PROFILE_DIR"])
    sys.path.insert(0, str(profile))
    assert not set(ENGINES).intersection(sys.modules)
    attempts = []

    class Hide:
        def find_spec(self, fullname, path=None, target=None):
            if fullname.partition(".")[0] == hidden:
                attempts.append(fullname)
                raise ModuleNotFoundError(fullname, name=fullname)

    finder = Hide()
    sys.meta_path.insert(0, finder)
    if hidden:
        try:
            finder.find_spec(hidden + ".child")
        except ModuleNotFoundError as error:
            assert error.name == hidden + ".child"
        else:
            raise AssertionError("child module exposed")
        for name in (hidden, hidden + ".child"):
            for probe in (importlib.util.find_spec, importlib.import_module):
                try:
                    probe(name)
                except ModuleNotFoundError as error:
                    assert error.name == hidden
                else:
                    raise AssertionError(name)
        assert importlib.import_module(hidden + "_neighbor").ok
        attempts.clear()

    import gui
    import app.app
    import tkinter
    from core import convert, diarization

    with redirect_stdout(io.StringIO()) as help_text:
        try:
            gui._build_argparser().parse_args(["transcribe", "--help"])
        except SystemExit as exit_status:
            assert exit_status.code == 0
        else:
            raise AssertionError("help did not exit")
    assert "transcribe" in help_text.getvalue()
    convert.convert_file(str(profile / "گفت‌وگو.srt"), "vtt", str(profile / "result.vtt"))
    assert tkinter._default_root is None
    assert not attempts, attempts
    assert not set(ENGINES).intersection(sys.modules)
    if hidden == "sherpa_onnx":
        assert not diarization.is_available()
        try:
            diarization.diarize(str(ROOT / "tests/fixtures/sample.wav"))
        except diarization.DiarizationUnavailable as error:
            assert "sherpa-onnx Python package not installed" in str(error)
        else:
            raise AssertionError("missing speaker engine accepted")
    if not hidden:
        for name in ENGINES:
            assert importlib.util.find_spec(name)
            module = importlib.import_module(name)
            if name != "sherpa_onnx":
                assert module.sentinel
            else:
                assert module.OfflineSpeakerDiarization
    print(json.dumps({"completed": hidden}))


@pytest.mark.timeout(500)  # Four independent 120 s deadlines plus process startup.
def test_optional_engine_isolation(tmp_path):
    reference = None
    for hidden in ("", *ENGINES):
        profile = tmp_path / (hidden or "control")
        (profile / "config").mkdir(parents=True)
        (profile / "config/config.json").write_text(json.dumps(dict(
            telemetry_opt_in=False, update_check_enabled=False, work_offline=True)))
        for name in ENGINES[1:]:
            (profile / (name + ".py")).write_text("sentinel = True")
        (profile / (hidden + "_neighbor.py")).write_text("ok = True")
        source = ROOT / "tests/integrations/fixtures/sample_unicode.srt"
        (profile / "گفت‌وگو.srt").write_bytes(source.read_bytes())
        child = subprocess.run(
            [sys.executable, "-c", "import runpy, sys; runpy.run_path(sys.argv[1])['_child'](sys.argv[2])",
             str(Path(__file__).resolve()), hidden],
            cwd=ROOT, timeout=120, capture_output=True, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=dict(os.environ, WTS_PROFILE_DIR=str(profile), WHISPER_TELEMETRY_URL="",
                     PYTHONUTF8="1", PYTHONOPTIMIZE="0", HF_HUB_OFFLINE="1"),
        )
        assert child.returncode == 0, child.stderr
        assert json.loads(child.stdout.splitlines()[-1]) == {"completed": hidden}
        data = (profile / "result.vtt").read_bytes()
        assert b"WEBVTT" in data and "café".encode() in data
        if reference is None:
            reference = data
        assert data == reference
