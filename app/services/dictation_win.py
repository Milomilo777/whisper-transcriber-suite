"""Metadata-only Windows focus checks and single-batch Unicode delivery."""
from __future__ import annotations

import ctypes as c
import ctypes.wintypes as w
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

# These ctypes names exist only on Windows, while the module is imported and type-checked everywhere.
native: Any = c
P = c.c_void_p
ref = c.byref


class _Variant(c.Structure):
    _fields_ = [("vt", c.c_ushort), ("reserved", c.c_ushort * 3), ("data", P * 2)]


def _call(obj: P, slot: int, *args: Any) -> None:
    # IUnknown-derived vtables from UIAutomationClient.h. All inputs here are
    # pointers or 32-bit integers. HRESULT raises OSError on a provider failure.
    if not obj:
        raise OSError("Missing UI Automation interface")
    method = c.cast(obj, c.POINTER(c.POINTER(P)))[0][slot]
    types = [c.c_int if isinstance(arg, int) else P for arg in args]
    native.WINFUNCTYPE(native.HRESULT, P, *types)(method)(obj, *args)


@contextmanager
def _interface() -> Iterator[P]:
    obj = P()
    try:
        yield obj
    finally:
        if obj:
            _call(obj, 2)  # IUnknown::Release


def _property(element: P, number: int) -> int | bool | None:
    value = _Variant()
    try:
        _call(element, 11, number, 1, ref(value))  # GetCurrentPropertyValueEx, no defaults
        if value.vt == 11:
            return bool(c.c_short.from_buffer(value, 8).value)
        if value.vt == 3:
            return c.c_int.from_buffer(value, 8).value
        return None
    finally:
        native.windll.oleaut32.VariantClear(ref(value))


def _runtime(element: P) -> tuple[int, ...]:
    array = P()
    ole = native.OleDLL("oleaut32")
    _call(element, 4, ref(array))  # GetRuntimeId
    if not array:
        raise OSError("Unknown field")
    try:
        lo, hi = c.c_long(), c.c_long()
        ole.SafeArrayGetLBound(array, 1, ref(lo))
        ole.SafeArrayGetUBound(array, 1, ref(hi))
        result = []
        for index in range(lo.value, hi.value + 1):
            item = c.c_int()
            ole.SafeArrayGetElement(array, ref(c.c_long(index)), ref(item))
            result.append(item.value)
        return tuple(result)
    finally:
        ole.SafeArrayDestroy(array)


@contextmanager
def automation() -> Iterator[P]:
    ole = native.OleDLL("ole32")
    ole.CoInitializeEx(None, 0)
    try:
        with _interface() as client:
            ole.CoCreateInstance(UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le, None, 1,
                                 UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le, ref(client))
            yield client
    finally:
        ole.CoUninitialize()


KEYS = {"F9": 0x78, "F8": 0x77, "Scroll Lock": 0x91, "F13": 0x7C, "F14": 0x7D}


def restriction(password: Any, enabled: Any, readonly: Any) -> str:
    if password is True:
        return "password"
    if enabled is False:
        return "disabled"
    return "readonly" if readonly is True else ""


def _integrity(pid: int) -> int | None:
    """TokenIntegrityLevel is a mandatory label whose SID ends in the integrity RID."""
    kernel = native.WinDLL("kernel32")
    kernel.OpenProcess.restype = P
    process = P(kernel.OpenProcess(0x1000, False, pid))
    if not process:
        return None
    token, size = P(), w.DWORD()
    try:
        security = native.WinDLL("advapi32")
        # TOKEN_MANDATORY_LABEL plus its SID (SECURITY_MAX_SID_SIZE is 68).
        label = c.create_string_buffer(128)
        if not (security.OpenProcessToken(process, 8, ref(token))
                and security.GetTokenInformation(token, 25, label, len(label), ref(size))):
            return None
        sid = P.from_buffer(label)
        security.GetSidSubAuthorityCount.restype = c.POINTER(c.c_ubyte)
        security.GetSidSubAuthority.restype = c.POINTER(w.DWORD)
        count = security.GetSidSubAuthorityCount(sid)[0]
        return security.GetSidSubAuthority(sid, count - 1)[0] if count else None
    finally:
        if token:
            kernel.CloseHandle(token)
        kernel.CloseHandle(process)


def _ordinary(pid: int) -> bool:
    own, other = _integrity(os.getpid()), _integrity(pid)
    return own is not None and other is not None and other <= own


def native_reason(name: str, style: int) -> str:
    kind = name.lower()
    edit = kind == "edit" or kind.startswith(("richedit", "windowsforms10.edit.", "windowsforms10.richedit"))
    return restriction(edit and bool(style & 0x20), not style & 0x08000000,
                       edit and bool(style & 0x800))


def _class_name(handle: P) -> str:
    name = c.create_unicode_buffer(256)
    native.windll.user32.GetClassNameW(handle, name, len(name))
    return name.value


def reorders_text(name: str, text: str) -> bool:
    # Qt 6 QLineEdit moved a surrogate pair ahead of preceding text.
    # A lone emoji, BMP text and both console hosts round-tripped correctly.
    return (bool(re.fullmatch(r"Qt[0-9]+QWindowIcon", name)) and len(text) > 1
            and not text.isascii() and any(ord(ch) > 0xffff for ch in text))


def _native(focus: int, pid: int) -> str:
    user = native.windll.user32
    handle, owner = P(focus), w.DWORD()
    if not user.GetWindowThreadProcessId(handle, ref(owner)):
        return "focus"
    if owner.value == os.getpid():
        return "own"
    if owner.value != pid and not _ordinary(owner.value):
        return "rights"
    return native_reason(_class_name(handle), user.GetWindowLongW(handle, -16))


def field(window: Window) -> tuple[tuple[int, ...] | None, str]:
    """None means refused. An empty tuple means the provider has no runtime ID."""
    _, focus, pid = window
    # Our masked Tk entries can report IsPassword=False. Neither the active
    # window nor a separately owned focus control may belong to this app.
    if pid == os.getpid():
        return None, "own"
    if not _ordinary(pid):
        return None, "rights"
    reason = _native(focus, pid)
    if reason:
        return None, reason
    # Console and browser providers can have another PID. Never ask for
    # content, the selection or even the control type.
    try:
        with automation() as client, _interface() as element:
            _call(client, 8, ref(element))
            values = []
            for number in (30019, 30010, 30046):
                try:
                    values.append(_property(element, number))
                except OSError:
                    values.append(None)
            reason = restriction(*values)
            if reason:
                return None, reason
            return _runtime(element), ""
    except OSError:
        return (), ""


class _Gui(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", P), ("focus", P),
                ("other", P * 4), ("caret", w.RECT)]


Window = tuple[int, int, int]


def foreground() -> Window | None:
    info, pid = _Gui(), w.DWORD()
    info.size = c.sizeof(info)
    user = native.windll.user32
    if (user.GetGUIThreadInfo(0, ref(info)) and info.active and info.focus
            and not info.flags & 0x1e and user.GetWindowThreadProcessId(P(info.active), ref(pid))):
        return info.active, info.focus, pid.value
    return None


class _Key(c.Structure):
    _fields_ = [("vk", c.c_uint16), ("scan", c.c_uint16), ("flags", c.c_uint32),
                ("time", c.c_uint32), ("extra", P)]


class _Input(c.Structure):
    # INPUT's union also has to fit MOUSEINPUT.
    _fields_ = [("kind", c.c_uint32), ("key", _Key), ("padding", c.c_byte * 8)]


def single_line(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+", " ", text).strip()


def packets(text: str) -> Any:
    raw = text.encode("utf-16-le")
    events = (_Input * len(raw))()
    for index, unit in enumerate(memoryview(raw).cast("H")):
        events[2 * index] = _Input(1, _Key(0, unit, 4))
        events[2 * index + 1] = _Input(1, _Key(0, unit, 6))
    return events


def _send(events: Any) -> int:
    return native.windll.user32.SendInput(len(events), events, c.sizeof(_Input))


@dataclass
class Target:
    window: Window | None
    generation: int
    field: tuple[int, ...] | None = None
    spent: bool = False
    reason: str = "focus"

    def deliver(self, text: str, generation: Callable[[], int], deadline: float) -> bool:
        if self.spent:
            return False
        self.spent = True  # Even an ambiguous partial write must never be replayed.
        try:
            line = single_line(text)
            if not line or not self.window or self.field is None or self.window != foreground():
                return False
            line = (" " if text.startswith(" ") else "") + line
            focus = P(self.window[1])
            name = _class_name(focus)
            if reorders_text(name, line):
                self.reason = "unsupported"
                return False
            notepad = name == "RichEditD2DPT" and _class_name(P(self.window[0])) == "Notepad"
            events = None if notepad else packets(line)
            # UI Automation may have stalled while focus changed. Splitting
            # a long utterance across calls can strand a prefix in a slow app.
            if (self.window != foreground() or self.generation != generation()
                    or time.monotonic() > deadline):
                return False
            self.reason = "incomplete"
            if events is None:
                # Modern Notepad can repeat a single character even when
                # SendInput accepts every packet. Make one undoable edit
                # on the verified control. A timeout must never trigger a retry.
                result = c.c_size_t()
                return bool(native.windll.user32.SendMessageTimeoutW(
                    focus, 0x00C2, 1, c.c_wchar_p(line),  # EM_REPLACESEL
                    0x23, 1000, ref(result),  # BLOCK | ABORTIFHUNG | ERRORONEXIT
                ))
            return _send(events) == len(events)
        except (ValueError, OSError):
            return False


def action(held: bool, elapsed: float, gap: float, active: bool) -> str:
    if not active or gap > 1:
        return "interrupt"
    if elapsed >= 60:
        return "limit"
    return "listen" if held else "finish"


@contextmanager
def hotkey(user: Any, vk: int) -> Iterator[int]:
    for candidate in dict.fromkeys([vk, *KEYS.values()]):
        if user.RegisterHotKey(None, 1, 0x4000, candidate):  # MOD_NOREPEAT
            break
    else:
        raise OSError("Key unavailable")
    try:
        yield candidate
    finally:
        user.UnregisterHotKey(None, 1)


def unlocked() -> bool:
    kernel = native.windll.kernel32
    user = native.WinDLL("user32")
    user.GetThreadDesktop.restype = P
    desktop = user.GetThreadDesktop(kernel.GetCurrentThreadId())
    active = w.BOOL()
    return bool(desktop and user.GetUserObjectInformationW(
        P(desktop), 6, ref(active), 4, None) and active.value)  # UOI_IO


def input_tick() -> int | None:
    # LASTINPUTINFO has just two DWORDs. No keys or mouse positions.
    info = (w.DWORD * 2)(8, 0)
    return info[1] if native.windll.user32.GetLastInputInfo(ref(info)) else None


class Desktop:
    """One registered key. Observe focus changes (including away and back), never keystrokes."""

    def __init__(self, vk: int):
        self.vk = vk
        self.user = native.WinDLL("user32")
        self.generation = 0
        self.wake = True  # The window in front has not been asked for its field yet.
        self.unanswered = False  # It was asked before it had one. Ask again when it has.
        self._focus_tick: int | None = None
        self.note: Any = None
        self.note_ticket: object | None = None
        self._down_ticket: object | None = None
        self.activity = 0
        self._input_tick: int | None = None
        self._hooks: list[Any] = []
        self._changed = native.WINFUNCTYPE(None, P, w.DWORD, P, w.LONG, w.LONG, w.DWORD, w.DWORD)(
            self._invalidate)
        self._registration = hotkey(self.user, vk)

    def _invalidate(self, *_args: Any) -> None:
        if _args[1] == 0x8005 and _args[2]:
            # The hook sees every program. Focus moving inside a background
            # window does not change where keys go. Unknown windows still count.
            root = self.user.GetAncestor(P(_args[2]), 2)
            front = self.user.GetForegroundWindow()
            if root and front and root != front:
                owners = self._process(root), self._process(front)
                if all(owners) and owners[0] != owners[1]:
                    return  # A popup of the program in front can take its keys.
            self.wake = self.wake or self.unanswered
        elif _args[1] == 3:
            self.wake = True
        self.generation += 1
        self._focus_tick = _args[-1]

    def _process(self, window: int) -> int:
        owner = w.DWORD()
        self.user.GetWindowThreadProcessId(P(window), ref(owner))
        return owner.value

    def target(self, key_tick: int) -> Target:
        # WM_HOTKEY goes to the front of the queue. Focus events may already
        # have run by the time we see it. Compare their wrapping DWORD clocks.
        changed = self._focus_tick
        ambiguous = changed is not None and (changed - key_tick) % (1 << 32) < 1 << 31
        return Target(foreground(), -1 if ambiguous else self.generation)

    def __enter__(self) -> Desktop:
        self.vk = self._registration.__enter__()
        try:
            self.user.SetWinEventHook.restype = P
            self.user.GetAncestor.restype = self.user.GetForegroundWindow.restype = P
            for event in (3, 0x8005):  # foreground, object focus
                hook = self.user.SetWinEventHook(event, event, None, self._changed, 0, 0, 0)
                if not hook:
                    raise OSError("Focus monitoring unavailable")
                self._hooks.append(P(hook))
            return self
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for hook in self._hooks:
            self.user.UnhookWinEvent(hook)
        if self.note:
            self.user.DestroyWindow(self.note)
        self._registration.__exit__(None, None, None)

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def show(self, message: str) -> None:
        user = self.user
        if not message:
            if self.note:
                user.ShowWindow(self.note, 0)
            return
        if not self.note:
            # STATIC with SS_NOTIFY, SS_CENTER and SS_CENTERIMAGE. The popup
            # belongs to this message thread even when the main window is iconic.
            area = w.RECT()
            user.SystemParametersInfoW(48, 0, ref(area), 0)
            user.CreateWindowExW.restype = P
            self.note = P(user.CreateWindowExW(
                0x08000088, "STATIC", "", 0x80800301,
                area.right - 320, area.bottom - 68, 304, 48, None, None, None, None))
            if not self.note:
                raise OSError("Cannot show microphone indicator")
        user.SetWindowTextW(self.note, message)
        user.ShowWindow(self.note, 4)  # SW_SHOWNOACTIVATE

    _counted: int | None = None

    def typed(self) -> None:
        # While the next hold is on, its release is not editing. held() starts the comparison then.
        self._input_tick = None if self.user.GetAsyncKeyState(self.vk) & 0x8000 else input_tick()

    def pump(self) -> tuple[Target | None, bool]:
        baseline = self._input_tick
        tick = input_tick() if baseline is not None else None
        msg = w.MSG()
        pressed = key_tick = None
        clicked = False
        while self.user.PeekMessageW(ref(msg), None, 0, 0, 1):
            if msg.message == 0x312 and msg.wParam == 1:
                key_tick = msg.time
                pressed = self.target(key_tick)
            elif msg.message == 0x201 and self.note and msg.hWnd == self.note.value:
                self._down_ticket = self.note_ticket
            elif msg.message == 0x202 and self.note and msg.hWnd == self.note.value:
                clicked = self.note_ticket is not None and self.note_ticket is self._down_ticket
                self._down_ticket = None
            else:
                self.user.DispatchMessageW(ref(msg))
        # The hotkey itself counts as input. Stop comparing at the next hold.
        if pressed:
            self._input_tick = None
            # The key itself can reach the input clock one pass before its message.
            self.activity -= self._counted == key_tick
            self._counted = None
        elif tick != baseline and baseline == self._input_tick:
            self.activity += 1
            self._counted = tick
            self._input_tick = None
        return pressed, clicked

    def held(self) -> bool:
        if self.user.GetAsyncKeyState(self.vk) & 0x8000:
            return True
        # Notice editing after release while the decoder is still running.
        self._input_tick = input_tick()
        return False
