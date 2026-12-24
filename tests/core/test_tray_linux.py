"""The Linux status icon against a stand-in for the desktop's side of the D-Bus connection."""
from __future__ import annotations

import threading
import types

import pytest

from tests.timing import HANG_TIMEOUT

jeepney = pytest.importorskip("jeepney")
Image = pytest.importorskip("PIL.Image")

from app.widgets import tray_linux  # noqa: E402

F = jeepney.HeaderFields
PANEL = jeepney.DBusAddress(tray_linux.ITEM_PATH, ":1.5", tray_linux.ITEM)


class _Desktop:
    """Records what the icon sends; every message goes through the real wire format."""

    unique_name = ":1.9"

    def __init__(self) -> None:
        import itertools

        self.outgoing_serial = itertools.count(1)
        self.sent: list = []

    def send(self, message, serial=None) -> None:
        self.sent.append(self.wire(message, serial))

    @staticmethod
    def wire(message, serial):
        parser = jeepney.Parser()
        parser.add_data(message.serialise(serial=serial))
        return parser.get_next_message()

    def calls(self, member):
        return [m for m in self.sent if m.header.fields.get(F.member) == member]


@pytest.fixture
def desk():
    pressed: list[str] = []
    icon = tray_linux.StatusIcon("Id", Image.new("RGBA", (64, 64), (1, 2, 3, 255)), "Title", [
        ("Show", lambda: pressed.append("show")), ("Hide_it", lambda: pressed.append("hide")),
        None, ("Exit", lambda: pressed.append("exit"))])
    icon._connection = desktop = _Desktop()
    icon._watch()
    yield types.SimpleNamespace(icon=icon, desktop=desktop, pressed=pressed)
    icon._wake_read.close()
    icon._wake_write.close()


def _reply(desk, call, signature, body, error=False):
    answer = (jeepney.new_error(call, "org.example.No") if error
              else jeepney.new_method_return(call, signature, body))
    desk.icon._handle(desk.desktop.wire(answer, 77))


def _ask(desk, path, interface, member, signature=None, body=()):
    call = jeepney.new_method_call(jeepney.DBusAddress(path, ":1.9", interface), member, signature, body)
    desk.icon._handle(desk.desktop.wire(call, 500))
    return desk.desktop.sent[-1]


def _signal(desk, interface, member, signature=None, body=()):
    message = jeepney.new_signal(jeepney.DBusAddress("/x", interface=interface), member, signature, body)
    desk.icon._handle(desk.desktop.wire(message, 78))


def _shown(desk):
    _reply(desk, desk.desktop.calls("Get")[-1], "v", (("b", True),))
    _reply(desk, desk.desktop.calls("RegisterStatusNotifierItem")[-1], None, ())


def test_the_icon_counts_as_visible_only_after_the_desktop_took_it(desk):
    assert not desk.icon.visible
    _reply(desk, desk.desktop.calls("Get")[-1], "v", (("b", True),))
    register = desk.desktop.calls("RegisterStatusNotifierItem")
    assert [m.body for m in register] == [(":1.9",)] and not desk.icon.visible
    _reply(desk, register[-1], None, ())
    assert desk.icon.visible


@pytest.mark.parametrize("error", [True, False], ids=["no service", "no panel"])
def test_a_service_that_shows_nothing_does_not_count(desk, error):
    _reply(desk, desk.desktop.calls("Get")[-1], "v", (("b", False),), error=error)
    assert not desk.icon.visible and desk.desktop.calls("RegisterStatusNotifierItem") == []


def test_a_refused_icon_does_not_count(desk):
    _reply(desk, desk.desktop.calls("Get")[-1], "v", (("b", True),))
    _reply(desk, desk.desktop.calls("RegisterStatusNotifierItem")[-1], None, (), error=True)
    assert not desk.icon.visible


def test_the_icon_follows_the_panel(desk):
    _shown(desk)
    _signal(desk, tray_linux.WATCHER, "StatusNotifierHostUnregistered")
    _reply(desk, desk.desktop.calls("Get")[-1], "v", (("b", False),))
    assert not desk.icon.visible
    _signal(desk, tray_linux.WATCHER, "StatusNotifierHostRegistered")
    _reply(desk, desk.desktop.calls("Get")[-1], "v", (("b", True),))
    assert desk.icon.visible and len(desk.desktop.calls("RegisterStatusNotifierItem")) == 1


def test_a_panel_that_ends_is_noticed_although_the_service_denies_it(desk):
    """Plasma's service answers "a panel is there" for ever; only the panel's own name goes."""
    changed = ("org.freedesktop.DBus", "NameOwnerChanged", "sss")
    panel, other = tray_linux.HOST + "11", tray_linux.HOST + "12"
    _reply(desk, desk.desktop.calls("ListNames")[-1], "as", ([":1.1", panel],))
    _shown(desk)
    assert desk.icon.visible
    _signal(desk, *changed, ("org.kde.klipper", ":1.4", ""))
    assert desk.icon.visible
    _signal(desk, *changed, (panel, ":1.4", ""))
    assert not desk.icon.visible
    _signal(desk, *changed, (other, "", ":1.7"))
    assert desk.icon.visible


def test_the_lock_screen_is_known(desk):
    for state in (True, False):
        _signal(desk, tray_linux.SCREEN_LOCK, "ActiveChanged", "b", (state,))
        assert desk.icon.locked is state


def test_a_new_service_gets_the_icon_again(desk):
    _shown(desk)
    changed = ("org.freedesktop.DBus", "NameOwnerChanged", "sss")
    _signal(desk, *changed, (tray_linux.WATCHER, ":1.2", ""))
    asked = len(desk.desktop.calls("Get"))
    assert not desk.icon.visible
    _signal(desk, *changed, (tray_linux.WATCHER, "", ":1.3"))
    assert len(desk.desktop.calls("Get")) == asked + 1
    _shown(desk)
    assert desk.icon.visible and len(desk.desktop.calls("RegisterStatusNotifierItem")) == 2


def test_the_menu_has_the_entries_and_a_click_runs_its_action(desk):
    layout = _ask(desk, tray_linux.MENU_PATH, tray_linux.MENU, "GetLayout", "iias", (0, -1, [])).body
    rows = [value for _signature, value in layout[1][2]]
    assert [row[0] for row in rows] == [1, 2, 3, 4]
    assert [row[1].get("label", ("s", "-"))[1] for row in rows] == ["Show", "Hide__it", "-", "Exit"]
    for number in (4, 3, 99, 0, -1):
        _ask(desk, tray_linux.MENU_PATH, tray_linux.MENU, "Event", "isvu", (number, "clicked", ("i", 0), 0))
    _ask(desk, tray_linux.MENU_PATH, tray_linux.MENU, "Event", "isvu", (2, "hovered", ("i", 0), 0))
    _ask(desk, tray_linux.MENU_PATH, tray_linux.MENU, "EventGroup", "a(isvu)", ([(2, "clicked", ("i", 0), 0)],))
    assert desk.pressed == ["exit", "hide"]


def test_a_click_on_the_icon_shows_the_window(desk):
    _ask(desk, tray_linux.ITEM_PATH, tray_linux.ITEM, "Activate", "ii", (3, 4))
    assert desk.pressed == ["show"]


def test_the_properties_carry_the_picture_and_the_menu(desk):
    owned = _ask(desk, tray_linux.ITEM_PATH, tray_linux.PROPERTIES, "GetAll", "s", (tray_linux.ITEM,)).body[0]
    assert owned["Menu"] == ("o", tray_linux.MENU_PATH) and owned["Status"] == ("s", "Active")
    width, height, pixels = owned["IconPixmap"][1][0]
    assert (width, height, bytes(pixels[:4])) == (22, 22, b"\xff\x01\x02\x03")


def test_a_strange_request_is_refused_and_the_icon_lives_on(desk):
    for path, interface, member in (("/x", "a.b", "Nothing"), (tray_linux.MENU_PATH, tray_linux.MENU, "GetLayout")):
        assert _ask(desk, path, interface, member).header.message_type is jeepney.MessageType.error
    test_a_click_on_the_icon_shows_the_window(desk)


@pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX"), reason="needs Unix sockets")
def test_the_loop_wakes_for_a_new_picture_and_ends_on_stop(monkeypatch):
    import contextlib
    import socket

    import jeepney.io.blocking as blocking

    ours, theirs = socket.socketpair()
    monkeypatch.setattr(blocking.DBusConnection, "__init__",
                        lambda self, sock: blocking.DBusConnectionBase.__init__(self, sock))
    monkeypatch.setattr(blocking, "open_dbus_connection", lambda bus: blocking.DBusConnection(ours))
    icon = tray_linux.StatusIcon("Id", Image.new("RGBA", (64, 64)), "Title", [("Show", lambda: None)])
    thread = threading.Thread(target=icon.run, daemon=True)
    thread.start()
    icon.icon = Image.new("RGBA", (64, 64))
    parser, members = jeepney.Parser(), []
    theirs.settimeout(HANG_TIMEOUT)
    with contextlib.closing(theirs):
        while "NewIcon" not in members:
            parser.add_data(theirs.recv(4096))
            while (message := parser.get_next_message()) is not None:
                members.append(message.header.fields.get(F.member))
        icon.stop()
        thread.join(HANG_TIMEOUT)
    assert not thread.is_alive() and not icon.visible
    icon.stop()  # after the end: nothing happens


@pytest.mark.parametrize("answer, there", [((True,), True), ((False,), False), (OSError("no bus"), False)])
def test_the_desktop_is_asked_for_its_icon_service(monkeypatch, answer, there):
    import contextlib

    import jeepney.io.blocking as blocking

    asked: list = []

    class _Connection:
        def send_and_get_reply(self, message, *, timeout=None, unwrap=None):
            asked.append(message.body)
            if isinstance(answer, Exception):
                raise answer
            header = types.SimpleNamespace(message_type=jeepney.MessageType.method_return)
            return types.SimpleNamespace(header=header, body=answer)

    monkeypatch.setattr(blocking, "open_dbus_connection", lambda bus: contextlib.nullcontext(_Connection()))
    assert tray_linux.has_watcher() is there
    assert asked == [(tray_linux.WATCHER,)]
