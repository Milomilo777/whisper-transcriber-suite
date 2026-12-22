"""LLM panel — local Qwen2.5-1.5B-Instruct, or a remote OpenAI-compatible
endpoint the user points at themselves.

The AI Layer (v0.8 Phase 2) provides post-processing of a finished
transcript, from either provider:

  * **Summarise**  — bullet-point digest of the conversation.
  * **Action items** — extracted as a JSON list (best-effort parse of
    the model's response).
  * **Ask question** — single-turn Q&A scoped to the transcript.
  * **Translate**  — language-pair translation through the LLM, so
    we don't need a separate NLLB model.

Two providers, chosen via ``config["llm_provider"]`` ("local" is the
default):

  * :class:`LLMRunner` — Qwen2.5-1.5B-Instruct via llama-cpp-python,
    **download-on-first-use**, NOT bundled. Qwen2.5-1.5B Q4_K_M is
    ~1 GB; bundling pushes Portable from 450 MB → 1.45 GB. Instead
    a one-click "Enable AI features" button downloads the model
    into ``user_cache_dir()/llm/``. The wizard reports
    :func:`is_model_present` so the UI can show "Install AI model"
    vs "Ready" states. **Lazy import** of llama-cpp-python so the
    module is safe to import even when the optional dep isn't
    installed. **Singleton model** — keeps one llama_cpp.Llama
    instance to avoid the multi-second reload cost on every call.
  * :class:`RemoteLLMRunner` — any OpenAI-compatible
    ``/chat/completions`` endpoint the user configures with their own
    base URL, model name, and API key (the real OpenAI API, or a
    self-hosted server such as Ollama/LM Studio/vLLM, or a third-party
    proxy like OpenRouter). No local model, no extra dependency —
    every call is one ``urllib.request`` HTTP round trip.

:func:`build_runner_from_config` picks the configured provider so
callers (the auto-chapter titler, the transcript viewer's AI panel)
don't need to know which one is active — both expose the same 4-method
surface.

When neither provider is available/configured, every public function
either returns ``None`` / raises :class:`LLMUnavailable` /
:class:`RemoteLLMError` so the UI can swap to a "feature off"
placeholder. No silent partial work.
"""
from __future__ import annotations

import contextlib
import datetime
import email.utils
import glob
import http.client
import hashlib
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
from typing import Any, Callable, Iterator

from . import APP_USER_AGENT, offline
from .keep_awake import keep_awake
from ._gc_import_guard import gc_disabled_import
from .config import user_cache_dir
from .storage import cache_root, ensure_directory
from .text_metrics import count_words

logger = logging.getLogger(__name__)


DEFAULT_MODEL_NAME = "qwen2.5-1.5b-instruct-q4_k_m.gguf"
DEFAULT_MODEL_URL = (
    "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/"
    "resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf"
)
DEFAULT_MODEL_SIZE_BYTES = 1_117_320_736
DEFAULT_MODEL_SHA256 = "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"

# One-click remote preset (Advanced > AI). Groq serves an OpenAI-compatible API
# and has a free tier. The model id must be one a free key can call: on 2026-10-26
# GET /models listed openai/gpt-oss-120b, openai/gpt-oss-20b and qwen/qwen3.8-27b
# as chat models, and llama-3.3-70b-versatile (the earlier preset) answered 404
# model_not_found. Re-check with a real key before changing it; the user can edit it.
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = "openai/gpt-oss-120b"


# ---------------------------------------------------------------- availability


class LLMUnavailable(RuntimeError):
    """Raised when llama-cpp-python isn't installed."""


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
    """Quick size check for loading. Only the managed default has a known size."""
    p = path if path is not None else default_model_path()
    if not p.is_file():
        return False
    try:
        size = p.stat().st_size
        return size == DEFAULT_MODEL_SIZE_BYTES if p == default_model_path() else size > 100_000_000
    except OSError:
        return False


# Minimum cleanup age. A producer can still be alive after this interval.
_STALE_PART_AGE_S = 6 * 60 * 60.0


def _remove_stale_parts(dest: Path) -> None:
    """Delete old owned partials only after their local producer is confirmed gone."""
    from core._proc import pid_may_be_alive

    cutoff = time.time() - _STALE_PART_AGE_S
    pattern = re.compile(re.escape(dest.name) + r"\.([1-9][0-9]*)-[0-9a-f]{8}\.part")
    for part in dest.parent.glob(dest.name + "*.part"):
        owner = pattern.fullmatch(part.name)
        if owner is None:
            continue  # Older/foreign names do not prove that their writer stopped.
        try:
            if part.stat().st_mtime < cutoff and not pid_may_be_alive(int(owner[1])):
                part.unlink()
        except OSError:
            pass


def download_default_model(
    *,
    log: Callable[[str], None] | None = None,
    url: str = DEFAULT_MODEL_URL,
    dest: Path | None = None,
    chunk_size: int = 1 << 20,
    cancel_event: threading.Event | None = None,
) -> str:
    """Download the LLM model to ``model_dir()`` atomically.

    Writes to ``<dest>.part`` and ``os.replace``s on success so a
    partial download (network drop, user-cancel) never leaves the
    user with a half-broken model file. Returns the absolute path.

    Verify the managed default before reusing it, including after a
    concurrent install. Other destinations can hold custom models.
    """
    dest = dest if dest is not None else default_model_path()
    ensure_directory(dest.parent)

    def already_installed(path: Path) -> bool:
        if url == DEFAULT_MODEL_URL and path == default_model_path():
            from .verified_download import is_verified, raise_if_cancelled
            return is_verified(
                path, DEFAULT_MODEL_SIZE_BYTES, DEFAULT_MODEL_SHA256,
                check_cancel=lambda: raise_if_cancelled(cancel_event, "model verification"),
            )
        return is_model_present(path)

    if already_installed(dest):
        if log:
            log(f"LLM model already present at {dest}")
        return str(dest)
    from .verified_download import adopt_verified_part, raise_if_cancelled, replace_with_retry

    def check_cancel() -> None:
        raise_if_cancelled(cancel_event, "the AI Layer model download")

    if url == DEFAULT_MODEL_URL and adopt_verified_part(
            sorted(dest.parent.glob(glob.escape(dest.name) + ".*.part")), dest,
            size=DEFAULT_MODEL_SIZE_BYTES, sha256=DEFAULT_MODEL_SHA256, check_cancel=check_cancel):
        if log:
            log(f"LLM model ready at {dest}")
        return str(dest)
    offline.require_online("downloading the AI Layer model")
    # A name of its own per attempt: two downloads started at once (two
    # windows) must not truncate each other's partial file.
    part = dest.with_suffix(
        dest.suffix + f".{os.getpid()}-{uuid.uuid4().hex[:8]}.part")
    _remove_stale_parts(dest)
    if log:
        log(f"Downloading LLM model from {url} → {dest} (~1 GB)…")
    req = urllib.request.Request(url, headers={"User-Agent": "WhisperTranscriberSuite/0.8"})
    started = time.time()
    bytes_done = 0
    cancelled = False
    digest = hashlib.sha256() if url == DEFAULT_MODEL_URL else None
    try:
        with keep_awake(), urllib.request.urlopen(req, timeout=60) as r:
            total = int(r.headers.get("content-length") or 0)
            from core import _checkpoint
            with open(part, "wb") as f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    chunk = r.read(chunk_size)
                    if not chunk:
                        break
                    if digest is not None and bytes_done + len(chunk) > DEFAULT_MODEL_SIZE_BYTES:
                        raise RuntimeError("AI Layer model exceeds its pinned size; it was not installed.")
                    f.write(chunk)
                    bytes_done += len(chunk)
                    if digest is not None:
                        digest.update(chunk)
                    if log and total:
                        pct = int(bytes_done / total * 100)
                        if pct % 5 == 0:
                            log(f"  …{pct}% ({bytes_done/1e9:.2f} / {total/1e9:.2f} GB)")
                if not bytes_done and not total and not cancelled:
                    raise RuntimeError("AI Layer model download is empty. Check your connection and try again.")
                _checkpoint._flush_to_disk(f)
    except Exception:
        # File handle now closed by `with`; safe to unlink the
        # partial download before re-raising. Windows in particular
        # refuses os.unlink on a handle that's still open, so we
        # MUST exit the with-block first.
        try:
            os.unlink(part)
        except OSError:
            pass
        raise
    if cancelled:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise RuntimeError("LLM download cancelled")
    # A server that closes the stream early ends read() with b"" as if
    # the file were complete. Reject a short response even for custom models.
    if total and bytes_done != total:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise RuntimeError(
            f"AI Layer model download truncated: got {bytes_done} of {total} "
            "bytes. Check your connection and try again."
        )
    from .verified_download import exclusive_lock

    verified = False
    try:
        with exclusive_lock(dest.with_name(dest.name + ".lock"),
                            "The model is being published by another download. Try again shortly.",
                            strict=True):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("LLM download cancelled")
            if already_installed(dest):
                try:
                    os.unlink(part)
                except OSError:
                    pass
                if log:
                    log(f"LLM model already present at {dest}")
                return str(dest)
            if digest is not None and (
                bytes_done != DEFAULT_MODEL_SIZE_BYTES or digest.hexdigest() != DEFAULT_MODEL_SHA256
            ):
                raise RuntimeError("AI Layer model does not match its pinned size/checksum; it was not installed.")
            verified = digest is not None
            replace_with_retry(part, dest, check_cancel=check_cancel)
    except BaseException as e:
        if verified and isinstance(e, OSError):
            raise  # another program holds the file: the next try installs it
        try:
            os.unlink(part)
        except OSError:
            pass
        raise
    if log:
        elapsed = time.time() - started
        log(f"LLM model ready at {dest} (in {elapsed:.1f}s)")
    return str(dest)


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


def _strip_wrapped_quotes(text: str) -> str:
    """Strip ONE matching layer of leading+trailing quote marks.

    Only strips when the first and last characters form one of
    ``_WRAPPING_QUOTE_PAIRS`` — a translation that legitimately starts
    with a quoted phrase (mismatched or single-sided punctuation) is
    left untouched rather than mangled.
    """
    t = text.strip()
    if len(t) < 2:
        return t
    for open_q, close_q in _WRAPPING_QUOTE_PAIRS:
        if t[0] == open_q and t[-1] == close_q:
            return t[1:-1].strip()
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
    ) -> str:
        """Run one chat completion. Caller holds the lock."""
        with self._lock:
            self.load()
            assert self._llama is not None
            fitted, max_tokens = _fit_messages_to_context(
                messages, max_tokens, self.cfg.n_ctx, _token_counter(self._llama)
            )
            self.last_trimmed = fitted != messages
            out = self._llama.create_chat_completion(
                messages=fitted,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        try:
            choice = out["choices"][0]
            content = str(choice["message"]["content"] or "").strip()
            if require_complete and choice.get("finish_reason") == "length":
                raise TranslationCutoff(content)
            return content
        except (KeyError, IndexError, TypeError):
            return ""

    # ---------- task-specific entry points -------------------------

    def summarise(self, transcript_text: str, *, max_bullets: int = 8) -> str:
        """Bullet-point summary of the transcript."""
        return plain_summary_text(self._chat(
            [{"role": "user", "content": _summarise_prompt(transcript_text, max_bullets)}],
            max_tokens=600,
        ))

    def action_items(self, transcript_text: str) -> list[str]:
        """Pull out action items as a JSON list of strings.

        Only a valid empty array means no actions. Malformed replies raise
        ActionItemsFormatError with the original text so callers can preserve
        it instead of reporting a false empty result.
        """
        raw = self._chat(
            [{"role": "user", "content": _action_items_prompt(transcript_text)}],
            max_tokens=400,
        )
        return _parse_action_items(raw)

    def ask(self, transcript_text: str, question: str) -> str:
        return self._chat(
            [{"role": "user", "content": _ask_prompt(transcript_text, question)}],
            max_tokens=400,
        )

    def translate(
        self, text: str, *, target_language: str = "English"
    ) -> str:
        return _strip_wrapped_quotes(self._chat(
            [{"role": "user", "content": _translate_prompt(text, target_language)}],
            max_tokens=max(256, int(count_words(text) * 1.5)),
            require_complete=True,
        ))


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
    if data is None or any(not isinstance(item, str) or not item.strip() for item in data):
        raise ActionItemsFormatError(raw)
    return data


# ---------------------------------------------------------------- remote runner


class RemoteLLMError(RuntimeError):
    """Raised when a remote OpenAI-compatible endpoint call fails."""


class _EmptyAnswerLimit(RemoteLLMError):
    """The model exhausted its answer budget before producing visible text."""


class RemoteLLMRateLimitError(RemoteLLMError):
    """The provider's rate or daily limit is spent and will not clear within a short wait
    (HTTP 429 with a Retry-After above the retry cap). Loops over many calls stop on it."""


class _RetryableLLMError(RemoteLLMError):
    """A failure worth another try (rate limit, server error, timeout)."""

    def __init__(self, message: str, retry_after: float = 0.0, *, rate_limited: bool = False) -> None:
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
def rate_limit_batch(runner: Any) -> Iterator[RemoteLLMRunner | None]:
    """For a loop of many calls: the runner may wait out ONE explicit Retry-After in total,
    then the next one raises RemoteLLMRateLimitError so the loop can stop."""
    begin = getattr(runner, "begin_batch", None)
    if callable(begin):
        begin()
    try:
        yield runner if isinstance(runner, RemoteLLMRunner) else None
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
    ) -> str:
        # Seconds slept on retries; shared by both requests below, so one call never waits longer
        # than _MAX_TOTAL_WAIT_S in all.
        waited = [0.0]
        sent, room = self._fit(messages, max_tokens)
        content, finish = self._chat_once(sent, max_tokens=room, temperature=temperature, waited=waited)
        if not content and finish == "length":
            # Hidden reasoning used the entire answer budget. Retry once if there is room.
            sent, more = self._fit(messages, max(room * 2, room + _EMPTY_ANSWER_EXTRA_TOKENS))
            if more <= room:
                raise _EmptyAnswerLimit(_empty_answer_message(room, budget_full=True))
            logger.info("remote LLM: empty answer at the %d-token limit; asking again with %d", room, more)
            content, finish = self._chat_once(sent, max_tokens=more, temperature=temperature, waited=waited)
            if not content and finish == "length":
                raise _EmptyAnswerLimit(_empty_answer_message(more))
        if require_complete and finish == "length":
            raise TranslationCutoff(content)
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
                break
            except _RetryableLLMError as e:
                if attempt >= len(_RETRY_DELAYS_S):
                    if e.rate_limited:
                        raise RemoteLLMRateLimitError(str(e)) from e  # no progress after the retries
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
            choice = data["choices"][0]
            content = str(choice["message"]["content"] or "").strip()
            finish = str(choice.get("finish_reason") or "")
        except (json.JSONDecodeError, KeyError, IndexError, TypeError,
                AttributeError, UnicodeDecodeError) as e:
            raise RemoteLLMError(
                f"{url} returned an unexpected response shape: {e}"
            ) from e
        return content, finish

    def _post_once(self, url: str, req: urllib.request.Request) -> bytes:
        """One HTTP attempt: the body, or a (maybe retryable) RemoteLLMError."""
        try:
            with offline.open_url(req, self.cfg.timeout) as resp:
                raw = resp.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as e:
            try:
                body = ""
                try:
                    body = e.read().decode("utf-8", errors="replace")[:500]
                except Exception:  # noqa: BLE001
                    pass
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
                        message, min(wait, _MAX_RETRY_AFTER_S),
                        rate_limited=e.code == 429) from e
                raise RemoteLLMError(message) from e
            finally:
                e.close()
        except urllib.error.URLError as e:
            message = f"Could not reach {url}: {e.reason}"
            if isinstance(e.reason, (TimeoutError, ConnectionResetError,
                                     ConnectionAbortedError)):
                raise _RetryableLLMError(message) from e
            raise RemoteLLMError(message) from e
        except (TimeoutError, ConnectionError, http.client.HTTPException) as e:
            # Raised while reading the body: a stalled or cut-short reply.
            raise _RetryableLLMError(
                f"{url} did not finish its reply ({type(e).__name__})") from e
        except OSError as e:
            raise RemoteLLMError(f"Could not reach {url}: {e}") from e
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise RemoteLLMError(f"{url} sent a reply larger than expected")
        return raw

    def summarise(self, transcript_text: str, *, max_bullets: int = 8) -> str:
        return plain_summary_text(self._chat(
            [{"role": "user", "content": _summarise_prompt(transcript_text, max_bullets)}],
            max_tokens=600,
        ))

    def action_items(self, transcript_text: str) -> list[str]:
        raw = self._chat(
            [{"role": "user", "content": _action_items_prompt(transcript_text)}],
            max_tokens=400,
        )
        return _parse_action_items(raw)

    def ask(self, transcript_text: str, question: str) -> str:
        return self._chat(
            [{"role": "user", "content": _ask_prompt(transcript_text, question)}],
            max_tokens=400,
        )

    def translate(self, text: str, *, target_language: str = "English") -> str:
        # Persian, Arabic, Hindi or CJK output takes several tokens per source word; 1.5 per word
        # (the local model's figure) cut such translations short.
        return _strip_wrapped_quotes(self._chat(
            [{"role": "user", "content": _translate_prompt(text, target_language)}],
            max_tokens=max(512, int(count_words(text) * 4)),
            require_complete=True,
        ))


# ---------------------------------------------------------------- factory


def _budget_from_config(config: dict[str, Any]) -> int:
    """``llm_remote_max_input_tokens`` as an int; bad values mean 0 (automatic)."""
    try:
        value = int(config.get("llm_remote_max_input_tokens", 0))
    except (TypeError, ValueError):
        return 0
    return max(0, value)


def build_runner_from_config(
    config: dict[str, Any],
) -> "LLMRunner | RemoteLLMRunner | None":
    """Construct the configured LLM runner, or ``None`` when unavailable.

    Reads ``ai_enabled`` (master on/off) and ``llm_provider``
    ("local"/"remote") plus that provider's own settings. Never
    raises: every failure mode (dep missing, model file missing,
    remote endpoint not yet configured) returns ``None`` so callers
    can treat "no runner" as "skip this optional step" uniformly,
    whether it's the auto-chapter titler in core.transcriber or the
    transcript viewer's AI panel.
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
        if not runtime_available():
            return None
        model_path = (config.get("ai_model_path") or "").strip()
        if not model_path:
            model_path = str(default_model_path())
        if not is_model_present(Path(model_path)):
            return None
        runner = LLMRunner(LLMConfig(model_path=model_path))
        runner.load()
        return runner
    except Exception:  # noqa: BLE001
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
    otherwise-good pass. Work offline raises only if nothing has been
    translated yet. ``progress_cb(done, total)`` (if given) is
    called after every segment, and ``cancel_event`` (if set)
    short-circuits the remaining segments to ``""``. When ``failed`` is a
    list, the index of every segment that had text but got no translation
    (a provider error after its retries, or an empty reply) is appended, so
    a gap can be told from a segment that was empty to begin with.
    """
    out = _CueTranslations()
    total = len(segments)
    stopped = False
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
                    if getattr(runner, "last_trimmed", False) is True:
                        # A fluent reply to a partial source can reverse its meaning.
                        out.shortened_count += 1
                        translated = ""
                    out.append(translated)
                except (TranslationCutoff, _EmptyAnswerLimit):
                    out.shortened_count += 1
                    out.append("")
                except Exception as e:  # noqa: BLE001
                    refused = isinstance(e.__cause__, offline.OfflineModeError)
                    if refused and not any(out):
                        raise
                    if refused:
                        out.offline_count = 1
                    if refused or isinstance(e, RemoteLLMRateLimitError):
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
