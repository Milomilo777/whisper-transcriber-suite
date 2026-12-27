"""LLM panel — a small model on this computer, or a remote OpenAI-compatible
endpoint the user points at themselves.

The AI Layer (v0.8 Phase 2) provides post-processing of a finished
transcript, from either provider:

  * **Summarise**  — bullet-point digest of the conversation.
  * **Action items** — extracted as a JSON list (best-effort parse of
    the model's response).
  * **Ask question** — single-turn Q&A scoped to the transcript.
  * **Translate**  — language-pair translation through the LLM, so
    we don't need a separate NLLB model.

Three runners with the same 4-method surface. ``config["llm_provider"]``
picks between "local" (the default: the first two) and "remote":

  * :class:`LocalServerRunner` — the pinned ``llama-server``
    (``core.llama_runtime``, ``core.local_llm_server``, ADR 0013) with one
    of :data:`LOCAL_MODELS`. Nothing is bundled: :func:`install_local_ai`
    downloads engine and model after the user agreed
    (``app.dialogs.ai_install``). A long transcript is worked through in
    parts instead of being cut to the model's context.
  * :class:`LLMRunner` — the same small model in this process through
    ``llama-cpp-python``, for source installs that have that package and
    have not installed the engine above. **Lazy import**, so the module is
    safe to import without the optional dep.
  * :class:`RemoteLLMRunner` — any OpenAI-compatible
    ``/chat/completions`` endpoint the user configures with their own
    base URL, model name, and API key (the real OpenAI API, or a
    self-hosted server such as Ollama/LM Studio/vLLM, or a third-party
    proxy like OpenRouter). No local model, no extra dependency —
    every call is one ``urllib.request`` HTTP round trip.

:func:`build_runner_from_config` picks the configured provider so
callers (the auto-chapter titler, the transcript viewer's AI panel)
don't need to know which one is active.

When neither provider is available/configured, every public function
either returns ``None`` / raises :class:`LLMUnavailable` /
:class:`RemoteLLMError` so the UI can swap to a "feature off"
placeholder. No silent partial work.
"""
from __future__ import annotations

import contextlib
import datetime
import email.utils
import http.client
import importlib.util
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

from . import APP_USER_AGENT, offline, transcript_qa, verified_download
from ._gc_import_guard import gc_disabled_import
from .config import user_cache_dir
from .storage import cache_root
from .text_metrics import count_words

# The Store build leaves the llama.cpp modules out, so they are imported where they are used.
if TYPE_CHECKING:
    from . import llama_runtime, local_llm_server

logger = logging.getLogger(__name__)


DEFAULT_MODEL_NAME = "qwen2.5-1.5b-instruct-q4_k_m.gguf"
DEFAULT_MODEL_URL = (
    "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/"
    "resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf"
)
DEFAULT_MODEL_SIZE_BYTES = 1_117_320_736
DEFAULT_MODEL_SHA256 = "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"


@dataclass(frozen=True)
class LocalModel:
    """A model file the app can install: pinned revision, size and SHA-256."""

    label: str
    licence: str
    file_name: str
    url: str
    size: int
    sha256: str
    peak_ram_mb: int  # measured with llama-server at LOCAL_CONTEXT

    @property
    def path(self) -> Path:
        return model_dir() / self.file_name


# The first is the one to install. The last, which gets more facts wrong, stays for those who have it and
# for llama-cpp-python (LLMRunner).
LOCAL_MODELS: tuple[LocalModel, ...] = (
    LocalModel(
        "Qwen3.5 2B", "Apache-2.0", "Qwen3.5-2B-Q4_K_M.gguf",
        "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/"
        "resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf",
        1_280_835_840, "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223", 2300),
    LocalModel(
        "Qwen2.5 1.5B", "Apache-2.0", DEFAULT_MODEL_NAME, DEFAULT_MODEL_URL,
        DEFAULT_MODEL_SIZE_BYTES, DEFAULT_MODEL_SHA256, 2000),
)
LOCAL_CONTEXT = 8192

# One-click remote preset (Advanced > AI). Groq serves an OpenAI-compatible API
# and has a free tier. The model id must be one a free key can call: on 2026-10-26
# GET /models listed openai/gpt-oss-120b, openai/gpt-oss-20b and qwen/qwen3.8-27b
# as chat models, and llama-3.3-70b-versatile (the earlier preset) answered 404
# model_not_found. Re-check with a real key before changing it; the user can edit it.
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = "openai/gpt-oss-120b"


# ---------------------------------------------------------------- availability


class LLMUnavailable(RuntimeError):
    """The local model cannot run now (not installed, too little free memory, it does not
    start). Loops over many calls stop on it."""


def runtime_available() -> bool:
    """True iff llama-cpp-python imports cleanly.

    llama-cpp-python wraps native ggml bindings, a heavy C-extension
    package -- see core/_gc_import_guard.py for why the import runs
    under a shared, process-wide GC-disable guard.
    """
    with gc_disabled_import():
        try:
            import llama_cpp  # type: ignore[import-not-found] # noqa: F401
        except ImportError:
            return False
        else:
            return True


def runtime_availability_reason() -> str:
    if runtime_available():
        return ""
    return (
        "llama-cpp-python not installed — `pip install llama-cpp-python` "
        "to enable AI features."
    )


# ---------------------------------------------------------------- model file


def model_dir() -> Path:
    return cache_root(user_cache_dir()) / "llm"


def default_model_path() -> Path:
    return model_dir() / DEFAULT_MODEL_NAME


def is_model_present(path: Path | None = None) -> bool:
    """Quick size check for loading. Only the app's own model files have a known size."""
    p = path if path is not None else default_model_path()
    if not p.is_file():
        return False
    try:
        size = p.stat().st_size
        if p == default_model_path():
            return size == DEFAULT_MODEL_SIZE_BYTES
        for model in LOCAL_MODELS:
            if p == model.path:
                return size == model.size
        return size > 100_000_000
    except OSError:
        return False


def _total_ram_mb() -> int | None:
    try:
        import psutil  # noqa: PLC0415

        return int(psutil.virtual_memory().total // (1024 * 1024))
    except Exception:  # noqa: BLE001 - unknown memory: the server start checks the free part
        logger.warning("Could not read this computer's memory size", exc_info=True)
        return None


def installed_model() -> LocalModel | None:
    """The app's installed model to use, the better one first."""
    return next((m for m in LOCAL_MODELS if is_model_present(m.path)), None)


@dataclass(frozen=True)
class LocalAIPlan:
    """What "Install AI model" puts on this computer."""

    engine: llama_runtime.RuntimeAsset | None  # None: already there, or none exists for this system
    model: LocalModel
    model_present: bool

    @property
    def size(self) -> int:
        """Bytes still to download."""
        return (self.engine.size if self.engine else 0) + (0 if self.model_present else self.model.size)


class LocalAIUnsupported(RuntimeError):
    """The offline AI cannot run on this computer. ``min_ram_gb`` is set when memory is why."""

    def __init__(self, message: str, *, min_ram_gb: int = 0) -> None:
        super().__init__(message)
        self.min_ram_gb = min_ram_gb


_MIN_RAM_GB = 6  # the model takes 2.3 GB beside the app and the system


def local_ai_plan() -> LocalAIPlan:
    """What the local AI needs on this computer; raises :class:`LocalAIUnsupported`."""
    from . import llama_runtime

    engine, model = None, LOCAL_MODELS[0]
    reason = llama_runtime.unsupported_reason()
    if reason:
        # A source install can still run the small model in-process (LLMRunner).
        if importlib.util.find_spec("llama_cpp") is None:
            raise LocalAIUnsupported(reason)
        model = LOCAL_MODELS[-1]
    elif llama_runtime.installed_server() is None:
        engine = llama_runtime.asset_for()
    ram = _total_ram_mb()
    if ram is not None and ram < _MIN_RAM_GB * 1024 * 0.85:  # part of it can be reserved
        raise LocalAIUnsupported(
            f"The offline AI needs a computer with at least {_MIN_RAM_GB} GB of memory.",
            min_ram_gb=_MIN_RAM_GB)
    return LocalAIPlan(engine, model, is_model_present(model.path))


def install_local_ai(
    plan: LocalAIPlan,
    *,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Download, check and install what ``plan`` names: the engine first, then the model.

    A model that is already there is checked against its SHA-256 and downloaded
    again only when it does not match. ``progress_cb(done_bytes, total_bytes)``
    covers both files. Cancel raises ``verified_download.DownloadCancelled``
    and keeps the partial file: the next call resumes it. Also raises
    ``offline.OfflineModeError`` and RuntimeError with a readable message.
    """
    from . import llama_runtime

    before = 0

    def report(done: int, size: int) -> None:
        if progress_cb is not None:
            progress_cb(before + done, max(plan.size, before + size))

    if plan.engine is not None:
        exe = llama_runtime.install_runtime(progress_cb=report, cancel_event=cancel_event)
        before = plan.engine.size
    else:
        exe = None if llama_runtime.unsupported_reason() else llama_runtime.installed_server()
    if exe is not None:
        try:
            llama_runtime.server_version(exe)  # check before downloading a gigabyte
        except llama_runtime.InvalidProgram:
            exe = llama_runtime.install_runtime(progress_cb=report, cancel_event=cancel_event)
            llama_runtime.server_version(exe)
    verified_download.download_verified(
        plan.model.url, plan.model.path, size=plan.model.size, sha256=plan.model.sha256,
        what="downloading the AI model", progress_cb=report, cancel_event=cancel_event,
    )


# ---------------------------------------------------------------- runner


@dataclass
class LLMConfig:
    model_path: str
    n_ctx: int = 4096
    n_threads: int = 0  # 0 means default = os.cpu_count()
    n_gpu_layers: int = 0  # CPU-only by default; user can boost
    seed: int = 42


# ---------------------------------------------------------------- prompts
#
# Shared between LLMRunner and RemoteLLMRunner so the two providers ask
# the model the same question — only the transport (_chat) differs.


def _summarise_prompt(text: str, max_bullets: int) -> str:
    return (
        f"Summarise the following transcript in at most {max_bullets} "
        "concise bullet points. Keep proper names and technical terms "
        "verbatim. Do not invent details that aren't in the source. "
        "Write plain text only: start each bullet with \"- \" and use no "
        "Markdown formatting such as ** or #.\n\n"
        f"Transcript:\n\"\"\"\n{text}\n\"\"\""
    )


# Bold only as a separate run: a marker glued to a letter, digit or another marker on its outer
# side (2**3, a**b**c, snake__case) is not bold. "__x__" needs a space inside, so dunder names
# such as __init__ stay.
_MD_BOLD_RE = re.compile(
    r"(?<![\w*])\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?![\w*])"
    r"|(?<![\w_])__(?=[^\s_])((?:(?!__)[^\n])*?\s(?:(?!__)[^\n])*?)(?<=[^\s_])__(?![\w_])")
# Bold italic as a separate run: three markers on each side of whole words, same rule
# as bold — a run glued to a letter, digit or another marker (2***3, a***b***c) is not emphasis.
_MD_BOLD_ITALIC_RE = re.compile(r"(?<![\w*])\*\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*\*(?![\w*])")
_MD_HEADING_RE = re.compile(r"^[ \t]*#{1,6}[ \t]+", re.MULTILINE)
_MD_STAR_BULLET_RE = re.compile(r"^([ \t]*)\*[ \t]+", re.MULTILINE)


def plain_summary_text(text: str) -> str:
    """Drop the Markdown markers some models add although the prompt asks for plain text.

    Bold (``**x**``, ``__x__``) loses its markers, heading hashes at a line start go, and a
    ``* `` bullet becomes ``- ``. A lone ``*`` inside a sentence (arithmetic) stays.
    """
    text = _MD_BOLD_ITALIC_RE.sub(r"\1", text)
    text = _MD_BOLD_RE.sub(lambda m: m.group(1) or m.group(2), text)
    text = _MD_HEADING_RE.sub("", text)
    return _MD_STAR_BULLET_RE.sub(r"\1- ", text)


def _action_items_prompt(text: str) -> str:
    return (
        "Extract the actionable to-do items from this transcript. "
        "Respond ONLY with a JSON array of strings. If there are "
        "no actions, respond with []. Do not include any prose.\n\n"
        f"Transcript:\n\"\"\"\n{text}\n\"\"\""
    )


def _ask_prompt(text: str, question: str) -> str:
    return (
        "Answer the question using ONLY information from the transcript "
        "below. If the answer isn't in the transcript, say "
        "\"Not in transcript.\"\n\n"
        f"Transcript:\n\"\"\"\n{text}\n\"\"\"\n\n"
        f"Question: {question}"
    )


def _translate_prompt(text: str, target_language: str) -> str:
    return (
        f"Translate the following text into {target_language}. "
        "Preserve proper names and technical terms verbatim. "
        "Respond with only the translation, no explanations.\n\n"
        f"\"\"\"\n{text}\n\"\"\""
    )


#: Matching quote-mark pairs some models wrap a short translation in
#: despite being told "respond with only the translation" — observed
#: with the local Qwen2.5-1.5B model on single-sentence/segment inputs
#: (2026-08-16 real-hardware test: 2 of 4 segments in a bilingual-subtitle
#: pass came back as e.g. '"D\'accord, on va passer..."'). A full
#: multi-sentence transcript translation was never observed doing this —
#: only short, single-segment ones — which tracks with a small model
#: pattern-matching "short quoted-looking input" to "wrap the output the
#: same way".
_WRAPPING_QUOTE_PAIRS = (('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’"))


def _strip_wrapped_quotes(text: str, source: str = "") -> str:
    """Strip ONE matching layer of leading+trailing quote marks.

    Only strips when the first and last characters form one of
    ``_WRAPPING_QUOTE_PAIRS`` — a translation that legitimately starts
    with a quoted phrase (mismatched or single-sided punctuation) is
    left untouched rather than mangled.
    """
    t = text.strip()
    # A source that opens with a quote mark was quoted by the speaker, not by the model.
    if len(t) < 2 or source.lstrip().startswith(('"', "'", "\u201c", "\u2018", "\u00ab", "\u201e", "\u300c")):
        return t
    for open_q, close_q in _WRAPPING_QUOTE_PAIRS:
        # A second opening mark inside means two quoted phrases; "'" is also an apostrophe.
        if t[0] == open_q and t[-1] == close_q and (open_q == "'" or open_q not in t[1:-1]):
            unwrapped = t[1:-1].strip()
            _check_visible_lines(unwrapped)
            return unwrapped
    return t


# ---------------------------------------------------------------- context fitting
#
# The local model is loaded with a fixed ``n_ctx`` (4096 by default) and
# llama-cpp-python raises ``ValueError`` *before decoding* once the
# rendered prompt reaches that many tokens. The transcript viewer feeds
# whole transcripts to ``summarise`` / ``action_items`` / ``ask`` /
# ``translate``, so anything longer than a few thousand words used to
# fail with a raw "Requested tokens ... exceed context window" error
# instead of a result. Fit the request to the window instead: trim an
# oversized prompt and never let prompt + answer exceed ``n_ctx``.

#: Slice of ``n_ctx`` charged to the chat template + special tokens.
_CONTEXT_OVERHEAD_TOKENS = 64
#: How many tokens each message costs the chat template itself.
_PER_MESSAGE_OVERHEAD_TOKENS = 4
#: Fallback UTF-8-bytes-per-token ratio when no tokenizer is available
#: (remote endpoints, or a local model without ``tokenize``). Counting
#: bytes, not characters, keeps the estimate safe for every script:
#: English (1 byte/char) is counted as before at ~3 chars/token, while a
#: CJK character (3 bytes) counts as one token, as real tokenizers see it.
#: Counting characters let a Chinese transcript through at about a third
#: of its real size, and Groq answered HTTP 413 (checked 2026-10-26).
_BYTES_PER_TOKEN = 3


def _estimate_tokens(text: str) -> int:
    """Conservative token estimate from the UTF-8 length. Never raises."""
    return max(1, len(text.encode("utf-8", "surrogatepass")) // _BYTES_PER_TOKEN)
#: Inserted where an over-long prompt was cut apart.
_TRUNCATION_MARKER = " […truncated to fit the model's context window…] "


def _token_counter(llama: Any) -> Callable[[str], int]:
    """Return an exact token counter for a loaded model, else an estimate.

    Prefers the model's own tokenizer — correct for CJK and other
    scripts where a chars-per-token estimate is badly wrong — and falls
    back to a conservative character ratio if the loaded object does
    not expose a usable ``tokenize``. Never raises.
    """
    tokenize = getattr(llama, "tokenize", None)
    if callable(tokenize):
        def _count(text: str) -> int:
            try:
                tokens: Any = tokenize(text.encode("utf-8"), add_bos=False)
                return len(tokens)
            except Exception:  # noqa: BLE001 — counting must never break a call
                return _estimate_tokens(text)
        return _count
    return _estimate_tokens


def _truncate_middle(text: str, keep_chars: int) -> str:
    """Keep ``keep_chars`` characters from the head and tail of ``text``.

    The middle-ellipsis shape is deliberate: an ``ask`` prompt ends with
    the user's question and the transcript starts the text, so cutting
    only the middle preserves both.
    """
    if keep_chars >= len(text):
        return text
    if keep_chars <= len(_TRUNCATION_MARKER):
        return text[:keep_chars]
    remaining = keep_chars - len(_TRUNCATION_MARKER)
    head = remaining // 2
    return text[:head] + _TRUNCATION_MARKER + text[len(text) - (remaining - head):]


def _shrink_to_tokens(
    text: str, allowed_tokens: int, count_tokens: Callable[[str], int]
) -> str:
    """Trim ``text`` (head + tail) until ``count_tokens`` says it fits."""
    if allowed_tokens <= 0:
        return ""
    if count_tokens(text) <= allowed_tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if count_tokens(_truncate_middle(text, mid)) <= allowed_tokens:
            low = mid
        else:
            high = mid - 1
    return _truncate_middle(text, low)


def _fit_messages_to_context(
    messages: list[dict[str, str]],
    max_tokens: int,
    n_ctx: int,
    count_tokens: Callable[[str], int],
) -> tuple[list[dict[str, str]], int]:
    """Clamp one chat request so prompt + answer fit inside ``n_ctx``.

    Only the longest message (the transcript) is shrunk, and any room
    freed by that shrink is handed to the answer. Returns a new message
    list plus the output-token cap to pass to the model.
    """
    n_ctx = max(1, int(n_ctx))
    budget = max(128, n_ctx - _CONTEXT_OVERHEAD_TOKENS)
    contents = [str(m.get("content") or "") for m in messages]
    overhead = _PER_MESSAGE_OVERHEAD_TOKENS * len(messages)
    counts = [count_tokens(c) for c in contents]
    # Cap the answer to half the window first, so a long transcript still
    # gets the other half instead of the request failing outright.
    output_tokens = max(1, min(int(max_tokens), max(1, budget // 2)))
    prompt_budget = max(1, budget - output_tokens)
    total = sum(counts)
    if total + overhead > prompt_budget:
        longest = max(range(len(contents)), key=lambda i: counts[i])
        allowed = prompt_budget - overhead - (total - counts[longest])
        before = counts[longest]
        contents[longest] = _shrink_to_tokens(
            contents[longest], max(1, allowed), count_tokens
        )
        counts[longest] = count_tokens(contents[longest])
        logger.warning(
            "Prompt exceeds the model's %d-token context window; "
            "truncated the transcript from %d to %d tokens.",
            n_ctx, before, counts[longest],
        )
    output_tokens = max(1, min(int(max_tokens), budget - overhead - sum(counts)))
    fitted = [dict(m, content=c) for m, c in zip(messages, contents)]
    return fitted, output_tokens


class TranslationCutoff(ValueError):
    """The provider returned only a prefix of the requested translation."""

    def __init__(self, partial: str) -> None:
        super().__init__("Translation reached the model's answer limit.")
        self.partial = partial


def _single_choice(data: dict[str, Any]) -> dict[str, Any]:
    choices = data["choices"]
    if (not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict)
            or data.get("error") or choices[0].get("error")
            or choices[0].get("index") not in (None, 0) or choices[0].get("index") is False):
        raise ValueError("The AI provider did not return a completed answer.")
    return choices[0]


def _answer_text(content: object) -> str:
    if not isinstance(content, str):
        raise ValueError("Expected text in the AI response content.")
    return content.strip()


_TOKEN_LIMITS = ("length", "max_tokens")


# Ignore invisible formatting only when checking markers, never in returned text.
_FORMAT_MARKS = re.compile(r"[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_REASONING_TAG = re.compile(r"</?think(?:ing)?(?=[\s/>]|$)|</?th(?:i(?:n(?:k(?:i(?:n)?)?)?)?)?\Z", re.I | re.ASCII)
_OPEN_REASONING = re.compile(r"<(think(?:ing)?)(?:\s[^<>]*)?>", re.I | re.ASCII)
_CLOSE_REASONING = re.compile(r"</(think(?:ing)?)\s*>", re.I | re.ASCII)


def _visible_answer(content: str, source: str) -> str:
    """Consume only leading envelopes. Never put an ambiguous reply into a recoverable error."""
    invalid = "The AI provider did not return a completed answer."
    ambiguous = _REASONING_TAG.match(_FORMAT_MARKS.sub("", source).lstrip())
    pos = 0
    while _REASONING_TAG.match(content, pos):
        opening = _OPEN_REASONING.match(content, pos)
        if not opening or ambiguous:
            raise ValueError(invalid)
        marker = _REASONING_TAG.search(content, opening.end())
        closing = _CLOSE_REASONING.match(content, marker.start()) if marker else None
        if not closing or closing[1].lower() != opening[1].lower():
            raise ValueError(invalid)
        pos = closing.end()
        while pos < len(content) and content[pos].isspace():
            pos += 1
        if pos == len(content):
            raise ValueError(invalid)

    answer = content[pos:]
    _check_visible_lines(answer)
    return answer


def _check_visible_lines(answer: str) -> None:
    fence = ""
    for line in answer.splitlines():
        line = line.lstrip()
        if fence:
            if _FORMAT_MARKS.sub("", line).lstrip().startswith(fence):
                fence = ""
        elif line.startswith(("```", "~~~")):
            fence = line[:3]
        else:
            line = _FORMAT_MARKS.sub("", line).lstrip()
            start = re.sub(r"^(?:[-*#•_\s]|\d+[.)]|\[[ xX]\])+", "", line)
            if _REASONING_TAG.match(start):
                raise ValueError("The AI provider did not return a completed answer.")
            # Leave quoted examples and paired inline tags alone. An orphan closer
            # can follow a draft whose opening marker was never emitted.
            if "</" in line:
                prose = re.sub(r'"[^"]*"|“[^”]*”|«[^»]*»|`[^`]*`|‘[^’]*’|\x27[^\x27]*\x27', "", line)
                stack = []
                for tag in _REASONING_TAG.finditer(prose):
                    if tag[0].startswith("</"):
                        if not stack or stack.pop() != tag[0][2:].lower():
                            raise ValueError("The AI provider did not return a completed answer.")
                    else:
                        stack.append(tag[0][1:].lower())


def _check_finish(reason: object, content: str) -> None:
    if reason in _TOKEN_LIMITS:
        raise TranslationCutoff(content)
    if reason != "stop":
        raise ValueError("The AI provider did not return a completed answer.")


class LLMRunner:
    """Wraps a single llama_cpp.Llama instance.

    Cheap to instantiate (no model load). Call :meth:`load` to
    actually create the underlying Llama; first prompt after load
    pays the JIT cost.
    """

    def __init__(self, cfg: LLMConfig) -> None:
        self.cfg = cfg
        self.last_trimmed = False
        self._llama: Any = None
        self._lock = threading.Lock()
        self.batch_cancelled: Callable[[], bool] | None = None

    def end_batch(self) -> None:
        self.batch_cancelled = None

    def is_loaded(self) -> bool:
        return self._llama is not None

    def load(self) -> None:
        if self._llama is not None:
            return
        if not runtime_available():
            raise LLMUnavailable(runtime_availability_reason())
        if not Path(self.cfg.model_path).exists():
            raise FileNotFoundError(
                f"LLM model file missing: {self.cfg.model_path}. "
                "Download it via the Advanced dialog's 'Install AI model' button."
            )
        from llama_cpp import Llama  # type: ignore[import-not-found]
        kwargs: dict[str, Any] = {
            "model_path": self.cfg.model_path,
            "n_ctx": self.cfg.n_ctx,
            "n_gpu_layers": self.cfg.n_gpu_layers,
            "seed": self.cfg.seed,
            "verbose": False,
        }
        if self.cfg.n_threads > 0:
            kwargs["n_threads"] = self.cfg.n_threads
        self._llama = Llama(**kwargs)

    def unload(self) -> None:
        with self._lock:
            self._llama = None

    def _chat(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int = 512,
        temperature: float = 0.3,
        require_complete: bool = False,
        source: str = "",
    ) -> str:
        """Run one chat completion. Caller holds the lock."""
        with self._lock:
            self.load()
            assert self._llama is not None
            fitted, max_tokens = _fit_messages_to_context(
                messages, max_tokens, self.cfg.n_ctx, _token_counter(self._llama)
            )
            self.last_trimmed = fitted != messages
            if self.batch_cancelled is not None and self.batch_cancelled():
                return ""
            out = self._llama.create_chat_completion(
                messages=fitted,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        try:
            choice = _single_choice(out)
            content = _visible_answer(_answer_text(choice["message"]["content"]), source)
            if require_complete:
                _check_finish(choice.get("finish_reason"), content)
            return content
        except (KeyError, IndexError, TypeError):
            return ""

    # ---------- task-specific entry points -------------------------

    def summarise(self, transcript_text: str, *, max_bullets: int = 8) -> str:
        """Bullet-point summary of the transcript."""
        return plain_summary_text(self._chat(
            [{"role": "user", "content": _summarise_prompt(transcript_text, max_bullets)}], source=transcript_text,
            max_tokens=600,
        ))

    def action_items(self, transcript_text: str) -> list[str]:
        """Pull out action items as a JSON list of strings.

        Only a valid empty array means no actions. Malformed replies raise
        ActionItemsFormatError with the original text so callers can preserve
        it instead of reporting a false empty result.
        """
        raw = self._chat(
            [{"role": "user", "content": _action_items_prompt(transcript_text)}], source=transcript_text,
            max_tokens=400,
        )
        return _parse_action_items(raw)

    def ask(self, transcript_text: str, question: str, *, require_complete: bool = False) -> str:
        return self._chat(
            [{"role": "user", "content": _ask_prompt(transcript_text, question)}], source=transcript_text,
            max_tokens=400, require_complete=require_complete,
        )

    def translate(
        self, text: str, *, target_language: str = "English"
    ) -> str:
        return _strip_wrapped_quotes(self._chat(
            [{"role": "user", "content": _translate_prompt(text, target_language)}], source=text,
            max_tokens=max(256, int(count_words(text) * 1.5)),
            require_complete=True,
        ), text)


# ---------------------------------------------------------------- local server runner

#: A part of a long transcript for one request. Small models follow a few thousand tokens
#: well, and a slow CPU still answers each part within a minute or two.
_PART_TOKENS = 3000


def _split_text(text: str, count_tokens: Callable[[str], int], limit: int) -> list[str]:
    """``text`` cut into parts of at most ``limit`` tokens, at line ends where possible.

    Tokens are counted per part, not per line: each count is a request to the server.
    """
    text = text.strip()
    total = count_tokens(text) if text else 0
    if total <= limit:
        return [text] if text else []
    count = int(total * 1.1) // limit + 1
    size = max(1, len(text) // count)
    parts: list[list[str]] = [[] for _ in range(count)]
    position = 0
    for line in text.split("\n"):
        for piece in [line[i:i + size] for i in range(0, len(line), size)] or [""]:
            # By position, so that all parts are about equal: a tiny last part gives empty points.
            parts[min(count - 1, position * count // len(text))].append(piece)
            position += len(piece)
        position += 1
    # Scripts differ in tokens per character, so a part can still be too large.
    return [small for part in parts for small in _split_text("\n".join(part), count_tokens, limit)]


def _local_summary_prompt(text: str, max_bullets: int) -> str:
    """The summary request for a small local model: the instructions come after the text, ask for
    stated facts only and name the language, or it retells the text or answers in English."""
    return (
        f'Transcript:\n"""\n{text}\n"""\n\n'
        f"List the {max_bullets} most important points of the transcript above, for someone who did "
        "not hear it. Take them from the whole transcript: its beginning, its middle and its end. One "
        "short sentence per line, each line starts with \"- \". Every point must be stated in the "
        "transcript: do not guess, do not combine separate facts, copy names and numbers exactly. Do "
        "not repeat a point. Leave out greetings and thanks, and write about the speaker in the third "
        "person, never as \"I\" or \"we\". No Markdown. Write in the language of the transcript."
    )


def _local_summary_options(max_bullets: int) -> dict[str, Any]:
    """Without a hard limit a small model can repeat one point until its tokens run out: at most
    ``max_bullets`` lines, and no " - " inside a line, which starts the list again there."""
    return {
        "grammar": f'root ::= line{{1,{max_bullets}}}\n'
                   r'line ::= "- " ([^\n-] | "-" [^ \n])+ "\n"',
        "presence_penalty": 1.0,
    }


class LocalServerRunner:
    """Same 4-method surface as :class:`LLMRunner`, over this process's ``llama-server``.

    Long transcripts: a summary and the action items are made part by part and put together;
    a question gets the passages that match it; a translation covers the first part.
    ``last_trimmed`` is True when the model did not see all of the text.
    """

    def __init__(self, options: local_llm_server.ServerOptions,
                 server: local_llm_server.LocalLLMServer | None = None) -> None:
        self.options = options
        self.last_trimmed = False
        self._server = server
        self.batch_cancelled: Callable[[], bool] | None = None
        self._in_batch = False
        self._start_error: LLMUnavailable | None = None

    def _get_server(self) -> local_llm_server.LocalLLMServer:
        if self._server is not None:
            return self._server
        from .local_llm_server import shared_server

        return shared_server(self.options)

    def begin_batch(self) -> None:
        self._in_batch, self._start_error = True, None

    def end_batch(self) -> None:
        """The end of a long loop (chapter titles, a bilingual subtitle): give the memory back."""
        self.batch_cancelled = None
        self._in_batch, self._start_error = False, None
        self._get_server().stop_unless_used(self)

    def is_loaded(self) -> bool:
        return self._get_server().running()

    def load(self) -> None:
        from .local_llm_server import LocalLLMError

        if self._start_error is not None:
            raise self._start_error  # do not wait out the same failed start once per segment
        try:
            self._get_server().ensure_running()
        except LocalLLMError as e:
            error = LLMUnavailable(str(e))
            if self._in_batch:
                self._start_error = error
            raise error from e

    def unload(self) -> None:
        self._get_server().stop()

    def _count(self, text: str) -> int:
        self.load()
        cancelled = self.batch_cancelled
        if cancelled is not None:
            count = self._get_server().count_tokens(text, cancelled=cancelled)
            if cancelled():
                raise InterruptedError
            return count
        return self._get_server().count_tokens(text)

    def _chat(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int = 512,
        temperature: float = 0.3,
        require_complete: bool = False,
        source: str = "",
        options: dict[str, Any] | None = None,
    ) -> str:
        self.load()
        fitted, max_tokens = _fit_messages_to_context(
            messages, max_tokens, self.options.context, self._count)
        self.last_trimmed = self.last_trimmed or fitted != messages
        server = self._get_server()
        with server.used_by(self), server.open_chat(
                fitted, max_tokens=max_tokens, temperature=temperature, options=options) as stream:
            from .local_llm_server import watch_cancel

            with watch_cancel(self.batch_cancelled, lambda: stream.cancel()):
                content = "".join(stream).strip()
        content = _visible_answer(content, source)
        if require_complete:
            _check_finish(stream.finish_reason, content)
        return content

    def summarise(self, transcript_text: str, *, max_bullets: int = 8) -> str:
        self.last_trimmed = False
        parts = _split_text(transcript_text, self._count, _PART_TOKENS)
        bullets = max_bullets if len(parts) < 2 else max(4, -(-max_bullets // len(parts)))
        points: dict[str, None] = {}  # in order, each once
        for part in parts:
            try:
                reply = self._chat(
                    [{"role": "user", "content": _local_summary_prompt(part, bullets)}], source=part,
                    max_tokens=600, temperature=0.2, options=_local_summary_options(bullets),
                    require_complete=True)
            except TranslationCutoff as e:
                whole_lines, _newline, _cut_line = e.partial.rpartition("\n")
                reply = whole_lines or e.partial
            points.update(dict.fromkeys(plain_summary_text(reply).splitlines()))
        return "\n".join(points)

    def action_items(self, transcript_text: str) -> list[str]:
        self.last_trimmed = False
        replies = [
            self._chat([{"role": "user", "content": _action_items_prompt(part)}], source=part, max_tokens=400)
            for part in _split_text(transcript_text, self._count, _PART_TOKENS)]
        try:
            items = [item for raw in replies for item in _parse_action_items(raw)]
        except ActionItemsFormatError as e:
            raise ActionItemsFormatError("\n\n".join(replies)) from e
        return list(dict.fromkeys(items))

    def ask(self, transcript_text: str, question: str, *, require_complete: bool = False) -> str:
        self.last_trimmed = False
        text = transcript_text
        if self._count(text) > _PART_TOKENS:
            segments = [{"text": line} for line in text.split("\n") if line.strip()]
            chosen = transcript_qa.select_context(
                segments, question, count_tokens=self._count, budget_tokens=_PART_TOKENS,
                max_chars=1500, top_k=6)
            if chosen:
                self.last_trimmed = len(chosen) < len(segments)
                text = "\n".join(segments[i]["text"] for i in chosen)
        return self._chat([{"role": "user", "content": _ask_prompt(text, question)}], source=text,
                          max_tokens=400, require_complete=require_complete)

    def translate(self, text: str, *, target_language: str = "English") -> str:
        parts = _split_text(text, self._count, _PART_TOKENS)
        self.last_trimmed = len(parts) > 1
        return _strip_wrapped_quotes(self._chat(
            [{"role": "user", "content": _translate_prompt(parts[0] if parts else text, target_language)}], source=text,
            max_tokens=self.options.context,  # _fit_messages_to_context leaves what the text does not use
            require_complete=True,
        ), text)


class ActionItemsFormatError(ValueError):
    """The provider replied, but the task-list result is not trustworthy."""
    def __init__(self, reply: str) -> None:
        super().__init__("The AI reply was not a valid action-item list")
        self.reply = reply


def _decode_json_list(raw: str) -> list[Any] | None:
    """Decode the first array with legacy fence/prose tolerance; None is invalid."""
    if not raw:
        return None
    text = raw.strip()
    # Strip ```json ... ``` fences if present.
    if text.startswith("```"):
        lines = text.splitlines()
        # Drop the opening fence + optional language tag.
        lines = lines[1:]
        # Drop the closing fence.
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    # Start at the outer container. An array nested in an object can
    # describe an unrelated field, even when it is empty.
    opening = re.search(r"[\[{]", text)
    if opening is None:
        return None
    try:
        data, _end = json.JSONDecoder().raw_decode(text, opening.start())
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, list):
        return None
    return data


def _parse_json_list(raw: str) -> list[str]:
    """Legacy best-effort helper: coerce supported values, return [] on invalid input."""
    data = _decode_json_list(raw)
    if data is None:
        return []
    return [str(item) for item in data if isinstance(item, (str, int, float))]


def _parse_action_items(raw: str) -> list[str]:
    """Require all items to be nonblank strings; never silently drop reply data."""
    data = _decode_json_list(raw)
    for item in data or ():
        if isinstance(item, str):
            _check_visible_lines(item)
    if data is None or any(not isinstance(item, str) or not item.strip() for item in data):
        if _REASONING_TAG.search(raw):
            raise ValueError("The AI provider did not return a completed answer.")
        raise ActionItemsFormatError(raw)
    return data


# ---------------------------------------------------------------- remote runner


class RemoteLLMError(RuntimeError):
    """Raised when a remote OpenAI-compatible endpoint call fails."""


class RemoteLLMAuthError(RemoteLLMError):
    """The provider refused authentication for this batch."""


class _EmptyAnswerLimit(RemoteLLMError):
    """The model exhausted its answer budget before producing visible text."""


class RemoteLLMProviderStop(RemoteLLMError):
    """Stop the current pass only. The next job starts with a fresh attempt."""


class RemoteLLMOutage(RemoteLLMProviderStop):
    """No usable reply after every retry. One long line can cause a timeout of its own."""


def _quota_exhausted(raw: bytes) -> bool:
    if len(raw) > 2000:  # A bounded read may have cut off trailing data.
        return False
    from .config import _reject_nonfinite

    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_nonfinite)
    except (ValueError, RecursionError):
        return False
    error = data.get("error") if isinstance(data, dict) else None
    return isinstance(error, dict) and any(
        error.get(key) in ("insufficient_quota", "seat_budget_exhausted")
        for key in ("code", "type"))


class RemoteLLMRateLimitError(RemoteLLMProviderStop):
    """The provider's rate or daily limit is spent and will not clear within a short wait
    (HTTP 429 with a Retry-After above the retry cap). Loops over many calls stop on it."""


class _RetryableLLMError(RemoteLLMError):
    """A failure worth another try (rate limit, server error, timeout)."""

    def __init__(self, message: str, retry_after: float = 0.0, *, rate_limited: bool = False,
                 outage: bool = False) -> None:
        self.outage = outage
        super().__init__(message)
        self.retry_after = retry_after
        self.rate_limited = rate_limited


# Waits before the 2nd, 3rd and 4th try of one request. A bilingual pass
# makes one request per segment, so a rate limit must slow it down, not
# silently blank the segments it hits.
_RETRY_DELAYS_S = (2.0, 6.0, 15.0)
# A Retry-After up to this is waited out exactly; above it the limit will not clear soon and the
# call fails at once with RemoteLLMRateLimitError. One call never waits longer than the total.
_MAX_RETRY_AFTER_S = 120.0
_MAX_TOTAL_WAIT_S = 180.0
_RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
# A chat reply is a few KB; this only stops a hostile or broken endpoint
# from streaming for ever.
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
#: Groq's free tier caps tokens per minute at a few thousand (8K for the models
#: its rate-limit page lists), so requests to api.groq.com get this budget for
#: prompt PLUS answer unless the user sets one. Other providers are never cut
#: unless the user sets llm_remote_max_input_tokens.
GROQ_REQUEST_TOKEN_BUDGET = 6000
_GROQ_HOST = "api.groq.com"
#: A reasoning model spends part of max_tokens on hidden reasoning. When that leaves no room for
#: the answer (finish_reason "length", empty content) the request is sent once more with this many
#: extra answer tokens (or double, whichever is more), then it fails with a clear error.
_EMPTY_ANSWER_EXTRA_TOKENS = 1024


def _empty_answer_message(limit: int, *, budget_full: bool = False) -> str:
    text = (f"The AI model used its whole answer limit ({limit} tokens) before it wrote an answer, "
            "most likely on its hidden reasoning.")
    if budget_full:
        text += (" The request budget (Groq's default, or llm_remote_max_input_tokens) leaves no more "
                 "room for the answer.")
    return text + " Try a shorter text, or a model that does not reason."


def _host(base_url: str) -> str:
    try:
        return (urllib.parse.urlsplit(base_url.strip()).hostname or "").lower()
    except ValueError:
        return ""


def _reasoning_effort(base_url: str, model: str) -> str | None:
    """The ``reasoning_effort`` to send, or None to send none.

    Groq's gpt-oss models reason before they answer; at their default effort a short Persian
    translation used 179 of its tokens on reasoning, at "low" 5 (measured 2026-10-26). Only Groq
    and only gpt-oss: other providers and models may refuse an unknown parameter.
    """
    if _host(base_url) == _GROQ_HOST and model.strip().lower().startswith("openai/gpt-oss"):
        return "low"
    return None


def effective_token_budget(base_url: str, configured: int) -> int:
    """Token budget (prompt + answer) for one request; 0 means no trimming.

    An explicit non-zero setting wins for every provider. With none, only
    Groq's host gets its small default.
    """
    if configured > 0:
        return configured
    return GROQ_REQUEST_TOKEN_BUDGET if _host(base_url) == _GROQ_HOST else 0


def _retry_after_raw(headers: Any) -> float:
    """The Retry-After header in seconds, unbounded: delta-seconds or an HTTP-date
    (0 when absent, bad or already past)."""
    try:
        text = (headers.get("Retry-After") or "").strip()
    except (AttributeError, TypeError):
        return 0.0
    if not text:
        return 0.0
    try:
        value = float(text)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(text)
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime.timezone.utc)
            value = (when - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
        except (TypeError, ValueError, IndexError, OverflowError):
            return 0.0
    return value if value > 0 and value == value and value != float("inf") else 0.0


@contextlib.contextmanager
def rate_limit_batch(runner: Any) -> Iterator[RemoteLLMRunner | LocalServerRunner | LLMRunner | None]:
    """For a loop of many calls: the runner may wait out ONE explicit Retry-After in total,
    then the next one raises RemoteLLMRateLimitError so the loop can stop."""
    begin = getattr(runner, "begin_batch", None)
    if callable(begin):
        begin()
    try:
        yield runner if isinstance(runner, (RemoteLLMRunner, LocalServerRunner, LLMRunner)) else None
    finally:
        end = getattr(runner, "end_batch", None)
        if callable(end):
            end()


@dataclass
class RemoteLLMConfig:
    """Connection details for a user-supplied OpenAI-compatible endpoint.

    Works with the real OpenAI API, or any self-hosted / third-party
    server that speaks the same ``POST {base_url}/chat/completions``
    shape (Ollama, LM Studio, vLLM, OpenRouter, ...). ``api_key`` may
    be blank for a local server that doesn't require one.
    """
    base_url: str
    model: str
    api_key: str = ""
    timeout: float = 120.0
    #: Token budget (prompt + answer) for one request; a longer transcript is
    #: trimmed to fit. 0 = automatic: off, except for api.groq.com (see
    #: effective_token_budget).
    max_input_tokens: int = 0


class _BatchHandler(urllib.request.HTTPSHandler, urllib.request.HTTPHandler):
    """Keep the socket reachable after http.client hands it to the response."""

    sock: Any = None

    def do_open(self, http_class: Any, req: Any, **kwargs: Any) -> Any:
        def connection(*args: Any, **kw: Any) -> Any:
            conn = http_class(*args, **kw)

            def response(sock: Any, **opts: Any) -> http.client.HTTPResponse:
                self.sock = sock
                return http.client.HTTPResponse(sock, **opts)

            conn.response_class = response
            return conn

        return super().do_open(connection, req, **kwargs)

    def cancel(self) -> None:
        from .local_llm_server import interrupt_socket

        if self.sock is not None:
            interrupt_socket(self.sock)


class RemoteLLMRunner:
    """Same 4-method surface as :class:`LLMRunner`, over HTTP.

    Duck-type compatible with LLMRunner so callers (core.chapters'
    title_chapters_with_llm, the transcript viewer's AI panel) don't
    need to know which provider is active. No local model, no GPU/CPU
    inference cost here — every call is one HTTP request via the
    stdlib ``urllib.request`` (no new third-party dependency, matching
    core/backends/cloud_stt.py's transport style).
    """

    def __init__(self, cfg: RemoteLLMConfig) -> None:
        self.cfg = cfg
        #: True when the last request had to be trimmed to the budget.
        self.last_trimmed = False
        #: Explicit Retry-After waits still allowed in the running batch; None outside one.
        self._batch_waits: int | None = None
        self.batch_cancelled: Callable[[], bool] | None = None

    def begin_batch(self) -> None:
        self._batch_waits = 1

    def end_batch(self) -> None:
        self._batch_waits = None
        self.batch_cancelled = None

    def is_loaded(self) -> bool:
        # Nothing to "load" for an HTTP client — always ready to try.
        return True

    def load(self) -> None:
        return None

    def unload(self) -> None:
        return None

    def _chat(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int = 512,
        temperature: float = 0.3,
        require_complete: bool = False,
        source: str = "",
    ) -> str:
        # Seconds slept on retries; shared by both requests below, so one call never waits longer
        # than _MAX_TOTAL_WAIT_S in all.
        waited = [0.0]
        sent, room = self._fit(messages, max_tokens)
        content, finish = self._chat_once(sent, max_tokens=room, temperature=temperature, waited=waited)
        if not content and finish in _TOKEN_LIMITS:
            # Hidden reasoning used the entire answer budget. Retry once if there is room.
            sent, more = self._fit(messages, max(room * 2, room + _EMPTY_ANSWER_EXTRA_TOKENS))
            if more <= room:
                raise _EmptyAnswerLimit(_empty_answer_message(room, budget_full=True))
            logger.info("remote LLM: empty answer at the %d-token limit; asking again with %d", room, more)
            content, finish = self._chat_once(sent, max_tokens=more, temperature=temperature, waited=waited)
            if not content and finish in _TOKEN_LIMITS:
                raise _EmptyAnswerLimit(_empty_answer_message(more))
        content = _visible_answer(content, source)
        if require_complete:
            # Some compatible servers leave the reason out or use a word of their own for a full answer.
            if finish in _TOKEN_LIMITS or finish in (
                    "error", "cancelled", "canceled", "content_filter", "tool_calls", "function_call"):
                _check_finish(finish, content)
        return content

    def _fit(self, messages: list[dict[str, str]], max_tokens: int) -> tuple[list[dict[str, str]], int]:
        """The messages and answer limit to send: trimmed to the request budget when there is one."""
        self.last_trimmed = False
        base = self.cfg.base_url.strip().rstrip("/")
        budget = effective_token_budget(base, self.cfg.max_input_tokens)
        if budget <= 0:
            return messages, max_tokens
        before = sum(len(str(m.get("content") or "")) for m in messages)
        fitted, max_tokens = _fit_messages_to_context(messages, max_tokens, budget, _token_counter(None))
        after = sum(len(str(m.get("content") or "")) for m in fitted)
        self.last_trimmed = after < before
        if self.last_trimmed:
            logger.warning(
                "remote LLM: input trimmed to the %d-token budget "
                "(setting llm_remote_max_input_tokens).",
                budget,
            )
        return fitted, max_tokens

    def _chat_once(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float,
        waited: list[float],
    ) -> tuple[str, str]:
        """One request as given (with its retries): the answer text and the provider's finish_reason.
        ``waited`` holds the seconds already slept on retries by this call and is updated."""
        base = self.cfg.base_url.strip().rstrip("/")
        # urlopen opens file:// and ftp:// too; the endpoint is a web API.
        try:
            scheme = urllib.parse.urlsplit(base).scheme.lower()
        except ValueError:
            scheme = ""
        if scheme not in ("http", "https"):
            raise RemoteLLMError(
                "the AI provider address must start with http:// or https://"
            )
        url = f"{base}/chat/completions"
        payload = {
            "model": self.cfg.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        effort = _reasoning_effort(base, self.cfg.model)
        if effort:
            payload["reasoning_effort"] = effort
        headers = {
            "Content-Type": "application/json",
            # urllib's default agent is refused by Groq (HTTP 403, error 1010).
            "User-Agent": APP_USER_AGENT,
        }
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        raw = b""
        for attempt in range(len(_RETRY_DELAYS_S) + 1):
            # Recheck before every attempt, including the larger-budget retry.
            if self.batch_cancelled is not None and self.batch_cancelled():
                return "", ""
            if offline.is_offline() and not offline.url_stays_local(self.cfg.base_url):
                raise RemoteLLMError(offline.refused("the remote AI provider")) from (
                    offline.OfflineModeError("the remote AI provider")
                )
            try:
                raw = self._post_once(url, req)
                if self.batch_cancelled is not None and self.batch_cancelled():
                    return "", ""
                break
            except _RetryableLLMError as e:
                if attempt >= len(_RETRY_DELAYS_S):
                    if e.rate_limited:
                        raise RemoteLLMRateLimitError(str(e)) from e  # no progress after the retries
                    if e.outage:
                        raise RemoteLLMOutage(str(e)) from None
                    raise
                delay = e.retry_after or _RETRY_DELAYS_S[attempt]
                # One wait budget for every status: a server-given wait (Retry-After) counts
                # once per batch pass, and no call sleeps more than _MAX_TOTAL_WAIT_S in all.
                over_budget = waited[0] + delay > _MAX_TOTAL_WAIT_S
                if e.retry_after and self._batch_waits is not None:
                    over_budget = over_budget or self._batch_waits <= 0
                    self._batch_waits -= 1
                if over_budget:
                    if e.rate_limited:
                        raise RemoteLLMRateLimitError(str(e)) from e
                    if e.outage:
                        raise RemoteLLMOutage(str(e)) from None
                    raise
                waited[0] += delay
                logger.info("remote LLM: %s; retrying in %.0f s", e, delay)
                if self.batch_cancelled is None:
                    time.sleep(delay)
                else:
                    # The transcription worker has a flag, not a waitable event.
                    while delay > 0:
                        if self.batch_cancelled():
                            return "", ""
                        step = min(0.2, delay)
                        time.sleep(step)
                        delay -= step
        try:
            data = json.loads(raw.decode("utf-8"))
            choice = _single_choice(data)
            reason = choice.get("finish_reason")
            if reason is not None and not isinstance(reason, str):
                raise ValueError("The AI provider did not return a completed answer.")
            content = _answer_text(choice["message"]["content"])
            finish = (reason or "").strip().lower()
        except (ValueError, KeyError, IndexError, TypeError,
                AttributeError, UnicodeDecodeError) as e:
            raise RemoteLLMError(
                f"{url} returned an unexpected response shape: {e}"
            ) from e
        return content, finish

    def _post_once(self, url: str, req: urllib.request.Request) -> bytes:
        """One HTTP attempt: the body, or a (maybe retryable) RemoteLLMError."""
        from .local_llm_server import watch_cancel

        handler = _BatchHandler() if self.batch_cancelled is not None else None

        def watch():
            return watch_cancel(self.batch_cancelled, handler.cancel) if handler else contextlib.nullcontext()

        try:
            with watch(), offline.open_url(req, self.cfg.timeout, handler=handler) as resp:
                raw = resp.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as e:
            try:
                if e.code == 401:
                    raise RemoteLLMAuthError("AI provider refused the API key (HTTP 401).") from e
                body = ""
                raw_error = b""
                try:
                    with watch():
                        raw_error = e.read(2001)
                        body = raw_error.decode("utf-8", errors="replace")[:500]
                except Exception:  # noqa: BLE001
                    pass
                if e.code == 402 or (e.code in (400, 403, 429) and _quota_exhausted(raw_error)):
                    raise RemoteLLMProviderStop(f"AI provider unavailable (HTTP {e.code}).") from None
                message = f"{url} returned HTTP {e.code}: {body or e.reason}"
                if e.code == 429:
                    message = (
                        "The AI provider's rate limit was reached (HTTP 429). "
                        f"{body or e.reason}"
                    )
                elif e.code == 413:
                    if self.cfg.max_input_tokens > 0:
                        hint = "Lower llm_remote_max_input_tokens."
                    else:
                        hint = (
                            "Set llm_remote_max_input_tokens to a positive number "
                            "below the provider's limit (it includes the "
                            "answer's tokens)."
                        )
                    message = (
                        "The request is too large for this AI provider "
                        f"(HTTP 413). {hint} {body}"
                    )
                wait = _retry_after_raw(e.headers)
                if e.code == 429 and wait > _MAX_RETRY_AFTER_S:
                    # Too long to wait for a click, and per item it would stall a whole run:
                    # fail at once so callers can skip the optional AI step.
                    raise RemoteLLMRateLimitError(message) from e
                if e.code in _RETRYABLE_STATUS:
                    raise _RetryableLLMError(
                        f"AI provider unavailable (HTTP {e.code})." if e.code >= 500 else message,
                        min(wait, _MAX_RETRY_AFTER_S), outage=e.code >= 500,
                        rate_limited=e.code == 429) from e
                raise RemoteLLMError(message) from e
            finally:
                e.close()
        except urllib.error.URLError as e:
            message = f"Could not reach {url}: {e.reason}"
            if isinstance(e.reason, (TimeoutError, ConnectionResetError,
                                     ConnectionAbortedError)):
                raise _RetryableLLMError("AI provider unavailable.", outage=True) from e
            raise RemoteLLMError(message) from e
        except (TimeoutError, ConnectionError, http.client.HTTPException) as e:
            # Raised while reading the body: a stalled or cut-short reply.
            raise _RetryableLLMError(
                f"AI provider did not finish its reply ({type(e).__name__})", outage=True) from e
        except OSError as e:
            raise RemoteLLMError(f"Could not reach {url}: {e}") from e
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise RemoteLLMError(f"{url} sent a reply larger than expected")
        return raw

    def summarise(self, transcript_text: str, *, max_bullets: int = 8) -> str:
        return plain_summary_text(self._chat(
            [{"role": "user", "content": _summarise_prompt(transcript_text, max_bullets)}], source=transcript_text,
            max_tokens=600,
        ))

    def action_items(self, transcript_text: str) -> list[str]:
        raw = self._chat(
            [{"role": "user", "content": _action_items_prompt(transcript_text)}], source=transcript_text,
            max_tokens=400,
        )
        return _parse_action_items(raw)

    def ask(self, transcript_text: str, question: str, *, require_complete: bool = False) -> str:
        return self._chat(
            [{"role": "user", "content": _ask_prompt(transcript_text, question)}], source=transcript_text,
            max_tokens=400, require_complete=require_complete,
        )

    def translate(self, text: str, *, target_language: str = "English") -> str:
        # Persian, Arabic, Hindi or CJK output takes several tokens per source word; 1.5 per word
        # (the local model's figure) cut such translations short.
        return _strip_wrapped_quotes(self._chat(
            [{"role": "user", "content": _translate_prompt(text, target_language)}], source=text,
            max_tokens=max(512, int(count_words(text) * 4)),
            require_complete=True,
        ), text)


# ---------------------------------------------------------------- factory


def _budget_from_config(config: dict[str, Any]) -> int:
    """``llm_remote_max_input_tokens`` as an int; bad values mean 0 (automatic)."""
    try:
        value = int(config.get("llm_remote_max_input_tokens", 0))
    except (TypeError, ValueError):
        return 0
    return max(0, value)


def _local_server_runner(model_path: str) -> LocalServerRunner | None:
    """The runner over the installed engine, or None when engine or model is missing.

    ``model_path`` is the user's own GGUF file (``ai_model_path``), "" for the app's model.
    """
    from . import llama_runtime, local_llm_server

    if llama_runtime.unsupported_reason() or llama_runtime.installed_server() is None:
        return None
    if model_path:
        path = Path(model_path)
        if not is_model_present(path):
            return None
        # Weights plus context and buffers, as measured on LOCAL_MODELS.
        peak = int(path.stat().st_size / (1024 * 1024) * 1.2) + 700
    else:
        model = installed_model()
        if model is None:
            return None
        path, peak = model.path, model.peak_ram_mb
    return LocalServerRunner(local_llm_server.ServerOptions(
        model=path, peak_ram_mb=peak, context=LOCAL_CONTEXT, cache_ram_mb=0))


def build_runner_from_config(
    config: dict[str, Any],
) -> "LLMRunner | LocalServerRunner | RemoteLLMRunner | None":
    """Construct the configured LLM runner, or ``None`` when unavailable.

    Reads ``ai_enabled`` (master on/off) and ``llm_provider``
    ("local"/"remote") plus that provider's own settings. Never
    raises: every failure mode (dep missing, model file missing,
    remote endpoint not yet configured) returns ``None`` so callers
    can treat "no runner" as "skip this optional step" uniformly,
    whether it's the auto-chapter titler in core.transcriber or the
    transcript viewer's AI panel. The local engine is not started here: too
    little memory or a failed start raises :class:`LLMUnavailable` with the
    reason on the first call.
    """
    if not config.get("ai_enabled", False):
        return None
    provider = str(config.get("llm_provider") or "local").strip().lower()
    if provider == "remote":
        base_url = (config.get("llm_remote_base_url") or "").strip()
        model = (config.get("llm_remote_model") or "").strip()
        if not base_url or not model:
            return None
        return RemoteLLMRunner(RemoteLLMConfig(
            base_url=base_url,
            model=model,
            api_key=(config.get("llm_remote_api_key") or "").strip(),
            max_input_tokens=_budget_from_config(config),
        ))
    try:
        model_path = (config.get("ai_model_path") or "").strip()
        served = _local_server_runner(model_path)
        if served is not None:
            return served
        if not runtime_available():
            return None
        if not model_path:
            model_path = str(default_model_path())
        if not is_model_present(Path(model_path)):
            return None
        runner = LLMRunner(LLMConfig(model_path=model_path))
        runner.load()
        return runner
    except Exception:  # noqa: BLE001
        logger.warning("The local AI model could not be loaded", exc_info=True)
        return None


def translate_segments(
    runner: Any,
    segments: list[dict[str, Any]],
    *,
    target_language: str = "English",
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
    failed: list[int] | None = None,
) -> list[str]:
    """Translate each segment (see ``_translate_segments``); the whole pass may wait out one
    Retry-After, and stops calling the provider at the first limit that will not clear."""
    with rate_limit_batch(runner) as remote:
        if remote is not None and cancel_event is not None:
            remote.batch_cancelled = cancel_event.is_set
        return _translate_segments(
            runner, segments, target_language=target_language, progress_cb=progress_cb,
            cancel_event=cancel_event, failed=failed)


class _CueTranslations(list[str]):
    """Preserve the cause of gaps across later calls and file delivery."""

    shortened_count = 0
    offline_count = 0
    key_refused = False


def _translate_segments(
    runner: Any,
    segments: list[dict[str, Any]],
    *,
    target_language: str = "English",
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
    failed: list[int] | None = None,
) -> list[str]:
    """Translate each segment's text independently — one call per segment.

    A single whole-transcript :meth:`translate` call is faster but
    doesn't guarantee a 1:1 line count with the source segments — an
    LLM can merge or reword across boundaries, especially a small
    local model. The bilingual-subtitle writer needs an EXACT
    per-cue pairing, so this trades speed for that guarantee.

    Returns a list the same length as ``segments``. An empty source
    segment or a translation failure yields ``""`` at that index
    rather than raising, so one bad segment doesn't discard an
    otherwise-good pass. Work offline and a local model that cannot run
    raise only if nothing has been translated yet. ``progress_cb(done, total)`` (if given) is
    called after every segment, and ``cancel_event`` (if set)
    short-circuits the remaining segments to ``""``. When ``failed`` is a
    list, the index of every segment that had text but got no translation
    (a provider error after its retries, or an empty reply) is appended, so
    a gap can be told from a segment that was empty to begin with.
    """
    out = _CueTranslations()
    total = len(segments)
    stopped = outage = False
    for i, seg in enumerate(segments):
        if cancel_event is not None and cancel_event.is_set():
            out.append("")
        else:
            text = (seg.get("text") or "").strip()
            if not text:
                out.append("")
            elif stopped:
                out.append("")  # No more calls this pass.
                if out.offline_count:
                    out.offline_count += 1
                if failed is not None:
                    failed.append(i)
            else:
                try:
                    translated = runner.translate(text, target_language=target_language)
                    # A local inference can finish while cancellation is in flight.
                    if (isinstance(runner, (LLMRunner, LocalServerRunner))
                            and cancel_event is not None and cancel_event.is_set()):
                        translated = ""
                    elif getattr(runner, "last_trimmed", False) is True:
                        # A fluent reply to a partial source can reverse its meaning.
                        out.shortened_count += 1
                        translated = ""
                    out.append(translated)
                    outage = False
                except (TranslationCutoff, _EmptyAnswerLimit):
                    outage = False
                    out.shortened_count += 1
                    out.append("")
                except Exception as e:  # noqa: BLE001
                    refused = isinstance(e.__cause__, offline.OfflineModeError)
                    unavailable = isinstance(e, LLMUnavailable)
                    if (refused or unavailable) and not any(out):
                        raise
                    if refused:
                        out.offline_count = 1
                    out.key_refused = isinstance(e, RemoteLLMAuthError)
                    # Give up on an outage only when the next line meets it too.
                    first_outage = isinstance(e, RemoteLLMOutage) and not outage
                    outage = isinstance(e, RemoteLLMOutage)
                    if (refused or unavailable or out.key_refused
                            or isinstance(e, RemoteLLMProviderStop) and not first_outage):
                        stopped = True
                        logger.warning(
                            "translate_segments: stopping at segment %d: %s", i, e)
                    else:
                        logger.warning("translate_segments: segment %d failed: %s", i, e)
                    out.append("")
                if not out[-1] and failed is not None:
                    failed.append(i)
        if progress_cb is not None:
            try:
                progress_cb(i + 1, total)
            except Exception:  # noqa: BLE001
                pass
    return out


@dataclass(frozen=True)
class SavedAIResult:
    """Completed response and its profile-local, independently owned text copy."""
    text: str
    action: str
    source_json: str
    language: str | None = None
    saved_path: str = ""
    save_error: str = ""


def _ai_result_payload(result: SavedAIResult) -> bytes:
    header = (f"AI action: {result.action}\n"
              f"Source transcript: {json.dumps(result.source_json, ensure_ascii=True)}\n"
              f"Result language: {result.language or ''}\n\n")
    return (header + result.text).encode("utf-8", errors="backslashreplace")


def ai_result_is_saved(result: SavedAIResult) -> bool:
    """An edited/deleted recovery copy is not proof that this response is saved."""
    if not result.saved_path:
        return False
    try:
        return Path(result.saved_path).read_bytes() == _ai_result_payload(result)
    except (OSError, ValueError):
        return False


def retry_save_ai_result(result: SavedAIResult) -> SavedAIResult:
    """Save text only; this function never builds or calls an AI provider."""
    from .config import user_data_dir
    from ._checkpoint import _strict_sync
    from .convert import _publish_new_output

    try:
        payload = _ai_result_payload(result)
        if ai_result_is_saved(result):
            with open(result.saved_path, "r+b") as stream:
                if stream.read() == payload:
                    _strict_sync(stream)
                    return replace(result, save_error="")
        folder = user_data_dir() / "ai-results"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        label = {"Summarise": "summary", "Action items": "action-items",
                 "Ask": "answer", "Translate": "translation"}.get(result.action, "result")
        path = _publish_new_output(str(folder / f"{label}-{uuid.uuid4().hex}.txt"), payload)
        # Retain the new artifact even if verification or sync fails. Never
        # remove an edited copy, and never advertise a failed durability check.
        with open(path, "r+b") as stream:
            if stream.read() != payload:
                raise OSError("Completed AI response copy could not be verified")
            _strict_sync(stream)
        return replace(result, saved_path=path, save_error="")
    except Exception as error:  # Keep completed text available for a file-only retry.
        return replace(result, saved_path="", save_error=str(error) or type(error).__name__)


def save_ai_result(text: str, *, action: str, source_json: str,
                   language: str | None = None) -> SavedAIResult:
    """Persist a successful full response before posting it to the viewer."""
    return retry_save_ai_result(SavedAIResult(text, action, source_json, language))
