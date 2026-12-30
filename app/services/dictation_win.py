"""Metadata-only Windows focus checks and single-batch Unicode delivery."""
from __future__ import annotations

import ctypes as c
import ctypes.wintypes as w
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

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
    c.WINFUNCTYPE(c.HRESULT, P, *types)(method)(obj, *args)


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
        c.windll.oleaut32.VariantClear(ref(value))


def _runtime(element: P) -> tuple[int, ...]:
    array = P()
    ole = c.OleDLL("oleaut32")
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
    ole = c.OleDLL("ole32")
    ole.CoInitializeEx(None, 0)
    try:
        with _interface() as client:
            ole.CoCreateInstance(UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le, None, 1,
                                 UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le, ref(client))
            yield client
    finally:
        ole.CoUninitialize()


def editable(kind: Any, password: Any, enabled: Any, focused: Any, readonly: Any) -> bool:
    return (kind in (50004, 50030) and password is False and enabled is True
            and focused is True and readonly is False)


def _ordinary(pid: int) -> bool:
    """Only inspect TokenElevation on the recipient. Unknown fails closed."""
    kernel = c.WinDLL("kernel32")
    kernel.OpenProcess.restype = P
    process = P(kernel.OpenProcess(0x1000, False, pid))
    if not process:
        return False
    token, elevation, size = P(), w.DWORD(), w.DWORD()
    try:
        security = c.windll.advapi32
        return bool(security.OpenProcessToken(process, 8, ref(token))
                    and security.GetTokenInformation(token, 20, ref(elevation), 4, ref(size))
                    and size.value == 4 and not elevation.value)
    finally:
        if token:
            kernel.CloseHandle(token)
        kernel.CloseHandle(process)


def empty_selection(element: P) -> bool:
    """Compare TextPattern endpoints without fetching the selected characters."""
    with _interface() as text, _interface() as ranges, _interface() as selection:
        iid = UUID("32eba289-3583-42c9-9c59-3b6d9a1e9b6a").bytes_le
        _call(element, 14, 10014, iid, ref(text))  # GetCurrentPatternAs
        _call(text, 5, ref(ranges))  # GetSelection
        count = c.c_int()
        _call(ranges, 3, ref(count))
        if count.value != 1:
            return False
        _call(ranges, 4, 0, ref(selection))
        distance = c.c_int()
        _call(selection, 5, 0, selection, 1, ref(distance))  # CompareEndpoints
        return distance.value == 0


def field(client: Any, pid: int) -> tuple[int, ...] | None:
    """Read metadata only, never Name, Value, selection text or document content."""
    if not _ordinary(pid):
        return None
    with _interface() as element:
        _call(client, 8, ref(element))  # IUIAutomation::GetFocusedElement
        if _property(element, 30002) != pid:
            return None
        if not editable(*[_property(element, n) for n in (30003, 30019, 30010, 30008, 30046)]):
            return None
        # Classic editors have an independent native password/read-only flag.
        handle = _property(element, 30020)
        native = False
        if handle:
            user = c.windll.user32
            name = c.create_unicode_buffer(256)
            if not user.GetClassNameW(P(handle), name, 256):
                return None
            if name.value == "Edit":
                current = foreground()
                if not current or not native_edit(name.value, user.GetWindowLongW(P(handle), -16),
                                                  handle, current[1]):
                    return None
                start, end = w.DWORD(), w.DWORD()
                if not user.SendMessageTimeoutW(P(handle), 0xb0, ref(start), ref(end), 2, 150, None):
                    return None
                if start.value != end.value:
                    return None
                native = True
        if not native and not empty_selection(element):
            return None
        return _runtime(element) or None


class _Gui(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", P), ("focus", P),
                ("other", P * 4), ("caret", w.RECT)]


Window = tuple[int, int, int]


def foreground() -> Window | None:
    info, pid = _Gui(), w.DWORD()
    info.size = c.sizeof(info)
    user = c.windll.user32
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
    return c.windll.user32.SendInput(len(events), events, c.sizeof(_Input))


@dataclass
class Target:
    window: Window | None
    generation: int
    field: tuple[int, ...] | None = None
    spent: bool = False

    def deliver(self, text: str, generation: Callable[[], int], deadline: float) -> bool:
        if self.spent:
            return False
        self.spent = True  # Even an ambiguous partial write must never be replayed.
        try:
            line = single_line(text)
            if not line or not self.window or not self.field or self.window != foreground():
                return False
            events = packets(line)
            # UI Automation may have stalled while focus changed. Splitting
            # a long utterance across calls can strand a prefix in a slow app.
            if (self.window != foreground() or self.generation != generation()
                    or time.monotonic() > deadline):
                return False
            return _send(events) == len(events)
        except (ValueError, OSError):
            return False


def native_edit(name: str, style: int, handle: int, focus: int) -> bool:
    return name == "Edit" and handle == focus and not style & (0x20 | 0x800)


def action(held: bool, elapsed: float, gap: float, active: bool) -> str:
    if not active or gap > 1:
        return "interrupt"
    if elapsed >= 60:
        return "limit"
    return "listen" if held else "finish"


@contextmanager
def hotkey(user: Any, vk: int) -> Iterator[None]:
    if not user.RegisterHotKey(None, 1, 0x4000, vk):  # MOD_NOREPEAT
        raise OSError("Key unavailable")
    try:
        yield
    finally:
        user.UnregisterHotKey(None, 1)


def unlocked() -> bool:
    kernel = c.windll.kernel32
    user = c.WinDLL("user32")
    user.GetThreadDesktop.restype = P
    desktop = user.GetThreadDesktop(kernel.GetCurrentThreadId())
    active = w.BOOL()
    return bool(desktop and user.GetUserObjectInformationW(
        P(desktop), 6, ref(active), 4, None) and active.value)  # UOI_IO


class Desktop:
    """One registered key. Observe focus changes (including away and back), never keystrokes."""

    def __init__(self, vk: int):
        self.vk = vk
        self.user = c.WinDLL("user32")
        self.generation = 0
        self._focus_tick: int | None = None
        self.note: Any = None
        self._hooks: list[Any] = []
        self._changed = c.WINFUNCTYPE(None, P, w.DWORD, P, w.LONG, w.LONG, w.DWORD, w.DWORD)(
            self._invalidate)
        self._registration = hotkey(self.user, vk)

    def _invalidate(self, *_args: Any) -> None:
        self.generation += 1
        self._focus_tick = _args[-1]

    def target(self, key_tick: int) -> Target:
        # WM_HOTKEY goes to the front of the queue. Focus events may already
        # have run by the time we see it. Compare their wrapping DWORD clocks.
        changed = self._focus_tick
        ambiguous = changed is not None and (changed - key_tick) % (1 << 32) < 1 << 31
        return Target(foreground(), -1 if ambiguous else self.generation)

    def __enter__(self) -> Desktop:
        self._registration.__enter__()
        try:
            self.user.SetWinEventHook.restype = P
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

    def pump(self) -> tuple[Target | None, bool]:
        msg = w.MSG()
        pressed = None
        clicked = False
        while self.user.PeekMessageW(ref(msg), None, 0, 0, 1):
            if msg.message == 0x312 and msg.wParam == 1:
                pressed = self.target(msg.time)
            elif msg.message == 0x202 and self.note and msg.hWnd == self.note.value:
                clicked = True
            else:
                self.user.DispatchMessageW(ref(msg))
        return pressed, clicked

    def held(self) -> bool:
        return bool(self.user.GetAsyncKeyState(self.vk) & 0x8000)
