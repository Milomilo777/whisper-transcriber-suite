"""The local AI provider over the app's own llama-server: install plan, runner, long transcripts."""
from __future__ import annotations

import contextlib
import sys
import threading
from pathlib import Path

import pytest

from core import chapters, llama_runtime, llm
from core import local_llm_server as lls

FAKE = Path(__file__).with_name("_fake_llama_server.py")


@pytest.fixture(autouse=True)
def _own_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "model_dir", lambda: tmp_path / "llm")
    monkeypatch.setattr(llama_runtime, "runtime_root", lambda: tmp_path / "llama.cpp")
    monkeypatch.setattr(lls, "user_log_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(lls, "_shared", None)
    monkeypatch.setattr(llm.verified_download, "_opener", None)  # no test may reach the network
    monkeypatch.setattr(llm, "_total_ram_mb", lambda: 16_000)
    monkeypatch.setattr(llama_runtime, "unsupported_reason", lambda *_a: "")
    yield
    lls.stop_all()


def _install_engine(monkeypatch, tmp_path):
    exe = tmp_path / "llama-server"
    monkeypatch.setattr(llama_runtime, "installed_server", lambda: exe)


def _install_model(model: llm.LocalModel) -> None:
    model.path.parent.mkdir(parents=True, exist_ok=True)
    with model.path.open("wb") as f:
        f.truncate(model.size)


# ---------------------------------------------------------------- plan


@pytest.mark.parametrize("ram", [16_000, 5_800, None])
def test_one_model_is_offered_where_it_fits(monkeypatch, ram):
    monkeypatch.setattr(llm, "_total_ram_mb", lambda: ram)
    monkeypatch.setattr(llama_runtime, "installed_server", lambda: None)
    plan = llm.local_ai_plan()
    assert plan.model is llm.LOCAL_MODELS[0] and plan.engine == llama_runtime.asset_for()
    assert plan.engine is None or plan.size == plan.engine.size + plan.model.size


def test_an_installed_part_is_not_counted_again(monkeypatch, tmp_path):
    _install_engine(monkeypatch, tmp_path)
    _install_model(llm.LOCAL_MODELS[0])
    plan = llm.local_ai_plan()
    assert plan.engine is None and plan.model_present and plan.size == 0


def test_unsupported_system_and_little_memory_say_so(monkeypatch):
    monkeypatch.setattr(llama_runtime, "installed_server", lambda: None)
    monkeypatch.setattr(llm, "_total_ram_mb", lambda: 4_000)
    with pytest.raises(llm.LocalAIUnsupported) as e:
        llm.local_ai_plan()
    assert e.value.min_ram_gb == 6
    monkeypatch.setattr(llama_runtime, "unsupported_reason", lambda *_a: "needs macOS 13.3 or newer")
    monkeypatch.setattr(llm.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(llm.LocalAIUnsupported, match="macOS 13.3") as e:
        llm.local_ai_plan()
    assert not e.value.min_ram_gb


def test_source_install_without_an_engine_build_still_gets_the_small_model(monkeypatch):
    monkeypatch.setattr(llama_runtime, "unsupported_reason", lambda *_a: "no build")
    monkeypatch.setattr(llm.importlib.util, "find_spec", lambda name: object())
    plan = llm.local_ai_plan()
    assert plan.engine is None and plan.model is llm.LOCAL_MODELS[-1]


def test_install_checks_the_engine_before_the_model_and_reports_one_total(monkeypatch, tmp_path):
    asset = llama_runtime.ASSETS[("windows", "x86_64")]
    calls, seen = [], []

    def engine(*, progress_cb, cancel_event):
        calls.append("engine")
        progress_cb(asset.size, asset.size)
        return tmp_path / "llama-server"

    def model(url, dest, *, size, progress_cb, **_kw):
        calls.append(dest.name)
        progress_cb(size, size)

    monkeypatch.setattr(llama_runtime, "install_runtime", engine)
    monkeypatch.setattr(llama_runtime, "server_version", lambda exe: calls.append("runs"))
    monkeypatch.setattr(llm.verified_download, "download_verified", model)
    plan = llm.LocalAIPlan(asset, llm.LOCAL_MODELS[0], False)
    llm.install_local_ai(plan, progress_cb=lambda done, total: seen.append((done, total)))
    assert calls == ["engine", "runs", llm.LOCAL_MODELS[0].file_name]
    assert seen == [(asset.size, plan.size), (plan.size, plan.size)]


# ---------------------------------------------------------------- which runner


LOCAL = {"ai_enabled": True, "llm_provider": "local"}


def test_installed_engine_and_model_give_the_server_runner(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "runtime_available", lambda: False)
    assert llm.build_runner_from_config(LOCAL) is None
    _install_engine(monkeypatch, tmp_path)
    assert llm.build_runner_from_config(LOCAL) is None
    _install_model(llm.LOCAL_MODELS[-1])
    runner = llm.build_runner_from_config(LOCAL)
    assert isinstance(runner, llm.LocalServerRunner)
    assert runner.options.model == llm.LOCAL_MODELS[-1].path
    _install_model(llm.LOCAL_MODELS[0])
    runner = llm.build_runner_from_config(LOCAL)
    assert isinstance(runner, llm.LocalServerRunner)
    assert runner.options.model == llm.LOCAL_MODELS[0].path


def test_source_install_with_llama_cpp_python_keeps_its_runner(monkeypatch):
    monkeypatch.setattr(llm, "runtime_available", lambda: True)
    monkeypatch.setattr(llama_runtime, "installed_server", lambda: None)
    monkeypatch.setattr(llm.LLMRunner, "load", lambda self: None)
    _install_model(llm.LOCAL_MODELS[-1])
    assert isinstance(llm.build_runner_from_config(LOCAL), llm.LLMRunner)


# ---------------------------------------------------------------- the runner


class _Stream:
    def __init__(self, text: str, finish: str) -> None:
        self.text, self.finish_reason = text, finish

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def __iter__(self):
        return iter([self.text])


class _Server:
    """Counts one token per word and answers from ``reply(prompt)``."""

    def __init__(self, reply=lambda prompt: "- point", finish: str = "stop") -> None:
        self.prompts: list[str] = []
        self.limits: list[int] = []
        self.options: list[dict | None] = []
        self.reply, self.finish, self.stopped, self.starts = reply, finish, 0, 0
        self.error: str = ""

    def ensure_running(self) -> None:
        self.starts += 1
        if self.error:
            raise lls.LocalLLMError(self.error)

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def open_chat(self, messages, *, max_tokens, temperature, options=None):
        self.options.append(options)
        self.prompts.append(messages[-1]["content"])
        self.limits.append(max_tokens)
        return _Stream(self.reply(self.prompts[-1]), self.finish)

    def stop(self) -> None:
        self.stopped += 1

    def used_by(self, _runner):
        return contextlib.nullcontext()

    def stop_unless_used(self, _runner) -> None:
        self.stop()


def _runner(server: _Server, tmp_path) -> llm.LocalServerRunner:
    options = lls.ServerOptions(model=tmp_path / "m.gguf", peak_ram_mb=1, context=llm.LOCAL_CONTEXT)
    return llm.LocalServerRunner(options, server)  # type: ignore[arg-type]


def _hour() -> str:
    return "\n".join(f"line{i} " + "word " * 19 for i in range(600))  # 12,000 tokens


def test_an_hour_is_summarised_in_parts_that_cover_every_line(tmp_path):
    server = _Server(lambda p: f"- point {p.split('line')[1].split()[0]}\n- the same everywhere\n")
    runner = _runner(server, tmp_path)
    result = runner.summarise(_hour())
    assert len(server.prompts) > 3 and result.count("- point") == len(server.prompts)
    assert result.count("- the same everywhere") == 1
    assert all(len(p.split()) + n < llm.LOCAL_CONTEXT for p, n in zip(server.prompts, server.limits))
    together = " ".join(server.prompts).split()
    assert [w for w in together if w.startswith("line") and w[4:].isdigit()] == [f"line{i}" for i in range(600)]
    assert not runner.last_trimmed


def test_a_short_transcript_is_one_request(tmp_path):
    server = _Server()
    assert _runner(server, tmp_path).summarise("One short line.") == "- point"
    assert len(server.prompts) == 1 and "the 8 most important points" in server.prompts[0]


def test_a_summary_names_the_language_and_cannot_run_on(tmp_path):
    server = _Server(lambda p: "- one\n- two\n- cut in the mid", finish="length")
    assert _runner(server, tmp_path).summarise("Texto corto.", max_bullets=5) == "- one\n- two"
    assert "Write in the language of the transcript" in server.prompts[0]
    assert server.options[0] is not None and "line{1,5}" in server.options[0]["grammar"]


def test_a_summary_of_one_cut_line_is_kept(tmp_path):
    server = _Server(lambda p: "- one long line", finish="length")
    assert _runner(server, tmp_path).summarise("Texto corto.") == "- one long line"


def test_text_without_line_ends_is_split_too():
    text = "word " * 10_000
    parts = llm._split_text(text, lambda t: len(t.split()), 3000)
    assert all(len(p.split()) <= 3000 for p in parts)
    assert "".join("".join(parts).split()) == "word" * 10_000


def test_no_part_is_a_small_rest():
    lines = "\n".join(f"line{i} " + "word " * (i % 23) for i in range(900))
    sizes = [len(p.split()) for p in llm._split_text(lines, lambda t: len(t.split()), 3000)]
    assert len(sizes) == 4 and min(sizes) > 0.8 * max(sizes)


def test_action_items_of_all_parts_without_repeats(tmp_path):
    server = _Server(lambda p: '["call Ann"]' if "line0 " in p else '["call Ann", "buy wire"]')
    assert _runner(server, tmp_path).action_items(_hour()) == ["call Ann", "buy wire"]


def test_one_bad_action_item_reply_keeps_every_reply(tmp_path):
    server = _Server(lambda p: '["call Ann"]' if "line0 " in p else "sorry, no list")
    with pytest.raises(llm.ActionItemsFormatError) as e:
        _runner(server, tmp_path).action_items(_hour())
    assert '["call Ann"]' in e.value.reply and "sorry" in e.value.reply


def test_a_question_about_an_hour_gets_the_matching_passage_and_says_so(tmp_path):
    text = _hour().replace("line431 ", "the lighthouse was built in 1873 ")
    server = _Server(lambda p: "1873")
    runner = _runner(server, tmp_path)
    assert runner.ask(text, "When was the lighthouse built?") == "1873"
    assert "lighthouse was built in 1873" in server.prompts[0]
    assert runner.last_trimmed
    runner.ask("The lighthouse was built in 1873.", "When?")
    assert not runner.last_trimmed


def test_translation_of_a_long_text_covers_the_first_part_and_says_so(tmp_path):
    server = _Server(lambda p: "translated")
    runner = _runner(server, tmp_path)
    assert runner.translate(_hour(), target_language="German") == "translated"
    assert runner.last_trimmed and "line0 " in server.prompts[0] and "line599 " not in server.prompts[0]
    runner.translate("Hello.")
    assert not runner.last_trimmed


def test_a_cut_translation_is_never_complete(tmp_path):
    with pytest.raises(llm.TranslationCutoff):
        _runner(_Server(finish="length"), tmp_path).translate("Hello.")


def test_low_memory_is_the_message_and_stops_a_bilingual_pass(tmp_path, monkeypatch):
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(lls, "available_ram_mb", lambda: 100)
    runner = llm.LocalServerRunner(lls.ServerOptions(model=model, peak_ram_mb=2000))
    with pytest.raises(llm.LLMUnavailable, match="GB of free memory"):
        runner.summarise("Hello.")
    with pytest.raises(llm.LLMUnavailable, match="GB of free memory"):
        llm.translate_segments(runner, [{"text": "One"}, {"text": "Two"}])


def test_a_failed_start_is_tried_once_per_batch_and_chapters_keep_plain_titles(tmp_path):
    server = _Server()
    server.error = "does not start"
    segments = [{"start": i, "end": i + 1, "text": f"Topic {i} here"} for i in range(4)]
    bounds = [chapters.ChapterBoundary(float(i), float(i + 1), i, i) for i in range(4)]
    titles = chapters.title_chapters_with_llm(segments, bounds, runner=_runner(server, tmp_path))
    assert len(titles) == 4 and all(titles) and server.starts == 1


def test_a_batch_gives_the_memory_back(tmp_path):
    server = _Server(lambda p: "x")
    assert llm.translate_segments(_runner(server, tmp_path), [{"text": "One"}]) == ["x"]
    assert server.stopped == 1


# ---------------------------------------------------------------- the shared server


def _options(tmp_path, name: str = "m.gguf") -> lls.ServerOptions:
    model = tmp_path / name
    model.write_bytes(b"GGUF")
    return lls.ServerOptions(model=model, peak_ram_mb=1, load_timeout_s=60)


def test_real_child_counts_tokens_and_is_shared(tmp_path, monkeypatch):
    monkeypatch.setattr(lls.LocalLLMServer, "_resolve_command", lambda self: [sys.executable, str(FAKE)])
    options = _options(tmp_path)
    runner = llm.LocalServerRunner(options)
    assert runner.summarise("one two three") == "p0 p1 p2"
    server = lls.shared_server(options)
    assert server.running() and server.count_tokens("one two three") == 3
    other = lls.shared_server(_options(tmp_path, "other.gguf"))
    assert other is not server and not server.running()


def test_the_end_of_a_batch_leaves_the_server_to_the_other_window(tmp_path, monkeypatch):
    monkeypatch.setattr(lls.LocalLLMServer, "_resolve_command", lambda self: [sys.executable, str(FAKE)])
    options = _options(tmp_path)
    summary, subtitle = llm.LocalServerRunner(options), llm.LocalServerRunner(options)
    server = lls.shared_server(options)
    assert summary.summarise("one two three") == "p0 p1 p2"  # may be the first of many parts
    llm.translate_segments(subtitle, [{"text": "One"}])
    assert server.running()
    llm.translate_segments(summary, [{"text": "One"}])
    assert not server.running()


def test_a_waiting_request_keeps_the_server(tmp_path, monkeypatch):
    server = lls.LocalLLMServer(lls.ServerOptions(model=tmp_path / "m.gguf", peak_ram_mb=1, idle_sleep_s=0))
    stops: list[int] = []
    monkeypatch.setattr(server, "stop", lambda: stops.append(1))
    with server.used_by("a"):
        server.stop_unless_used("b")
        assert not stops
    server.stop_unless_used("b")
    assert stops


def test_no_server_starts_once_the_app_is_exiting(tmp_path, monkeypatch):
    monkeypatch.setattr(lls, "_exiting", False)
    monkeypatch.setattr(lls.LocalLLMServer, "_resolve_command", lambda self: [sys.executable, str(FAKE)])
    server = lls.shared_server(_options(tmp_path))
    server.start()
    lls._stop_at_exit()
    assert not server.running()
    failed: list[BaseException] = []

    def late() -> None:
        try:
            server.ensure_running()
        except lls.LocalLLMError as e:
            failed.append(e)

    thread = threading.Thread(target=late)
    thread.start()
    thread.join(30)
    assert failed and server.pid is None
