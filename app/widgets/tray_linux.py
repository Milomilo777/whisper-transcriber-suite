"""The tray icon on Linux desktops: a StatusNotifierItem with its menu, over D-Bus.

pystray's only backend without GTK is the X11 one. It has no menu, its icon stays one pixel wide
in KDE Plasma, and GNOME's own tray support never shows a menu for it. Plasma, Ubuntu's GNOME (with
its AppIndicator extension), Cinnamon, MATE, Xfce and LXQt all show a StatusNotifierItem, under X11
and Wayland alike. ``jeepney`` (pure Python) carries the messages.

:class:`StatusIcon` has the few members of ``pystray.Icon`` that ``app.widgets.tray`` uses. All
D-Bus work happens in the thread that calls :meth:`StatusIcon.run`; other threads only wake it.

Specifications: https://www.freedesktop.org/wiki/Specifications/StatusNotifierItem/ and
https://github.com/AyatanaIndicators/libdbusmenu (``dbus-menu.xml``).
"""
from __future__ import annotations

import logging
import selectors
import socket
from collections import deque
from typing import Any, Callable

logger = logging.getLogger(__name__)

WATCHER = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
#: A panel that shows the icons owns such a name, followed by its process number.
HOST = "org.kde.StatusNotifierHost-"
SCREEN_LOCK = "org.gnome.ScreenSaver"
ITEM = "org.kde.StatusNotifierItem"
ITEM_PATH = "/StatusNotifierItem"
MENU = "com.canonical.dbusmenu"
MENU_PATH = "/MenuBar"
PROPERTIES = "org.freedesktop.DBus.Properties"
ICON_SIZES = (22, 32, 64)


def argb_pixmap(image: Any, size: int) -> tuple[int, int, bytes]:
    """``image`` as the icon format of the specification: 32-bit ARGB, most significant byte first."""
    from PIL import Image  # type: ignore[import-not-found]

    red, green, blue, alpha = image.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS).split()
    return size, size, Image.merge("RGBA", (alpha, red, green, blue)).tobytes()


def has_watcher() -> bool:
    """True where the desktop has a service for status icons. Any failure is a no."""
    try:
        from jeepney import message_bus  # type: ignore[import-not-found]
        from jeepney.io.blocking import Proxy, open_dbus_connection  # type: ignore[import-not-found]

        with open_dbus_connection(bus="SESSION") as connection:
            return bool(Proxy(message_bus, connection, timeout=1.0).NameHasOwner(WATCHER)[0])
    except Exception as e:  # noqa: BLE001 - no bus, no library, no answer: no such tray
        logger.info("No status icon service: %s: %s", type(e).__name__, e)
        return False


class StatusIcon:
    """One icon with a menu. An entry is (label, action), or None for a separator line; the first
    one is also what a plain click does (KDE; GNOME opens the menu, and a double click does it)."""

    HAS_NOTIFICATION = False  # app.desktop_alert asks the desktop itself

    def __init__(self, name: str, image: Any, title: str, entries: "list[Any]") -> None:
        self.name, self.title, self.entries = name, title, list(entries)
        self._pixmaps = [argb_pixmap(image, size) for size in ICON_SIZES]
        #: True only while the desktop has taken the icon AND something displays it.
        self.visible = False
        #: True while GNOME's lock screen is up: it switches the icon service off until it ends.
        self.locked = False
        self._registered = self._wanted = False
        self._hosts: set[str] = set()
        self._host_seen = False
        self._replies: dict[int, Callable[[Any], None]] = {}
        self._work: deque[Callable[[], None] | None] = deque()
        self._wake_read, self._wake_write = socket.socketpair()
        self._wake_read.setblocking(False)
        self._wake_write.setblocking(False)
        self._connection: Any = None

    # -- called from any thread ------------------------------------------

    @property
    def icon(self) -> Any:
        return self._pixmaps

    @icon.setter
    def icon(self, image: Any) -> None:
        self._pixmaps = [argb_pixmap(image, size) for size in ICON_SIZES]
        self._later(lambda: self._signal(ITEM_PATH, ITEM, "NewIcon"))

    def stop(self) -> None:
        self._later(None)

    def _later(self, work: "Callable[[], None] | None") -> None:
        self._work.append(work)
        try:
            self._wake_write.send(b"x")
        except OSError:  # full: the loop is about to wake anyway; closed: it has ended
            pass

    # -- the loop ----------------------------------------------------------

    def run(self) -> None:
        """Serve the icon until :meth:`stop`; raises when the session bus goes away."""
        from jeepney.io.blocking import open_dbus_connection  # type: ignore[import-not-found]

        try:
            with open_dbus_connection(bus="SESSION") as connection, selectors.DefaultSelector() as selector:
                self._connection = connection
                selector.register(connection.sock, selectors.EVENT_READ)
                selector.register(self._wake_read, selectors.EVENT_READ)
                self._watch()
                while self._run_work():
                    self._read(connection)
                    if not self._work:
                        selector.select()
        finally:
            self.visible = False
            self._connection = None
            self._wake_read.close()
            self._wake_write.close()

    def _run_work(self) -> bool:
        try:
            self._wake_read.recv(4096)
        except BlockingIOError:
            pass
        while self._work:
            work = self._work.popleft()
            if work is None:
                return False
            work()
        return True

    def _read(self, connection: Any) -> None:
        while True:
            try:
                message = connection.receive(timeout=0)
            except TimeoutError:
                return
            self._handle(message)

    # -- the desktop's list of icons ----------------------------------------

    def _watch(self) -> None:
        from jeepney import MatchRule, message_bus  # type: ignore[import-not-found]

        owner = MatchRule(type="signal", interface="org.freedesktop.DBus", member="NameOwnerChanged")
        owner.add_arg_condition(0, "org.kde", kind="namespace")
        lock = MatchRule(type="signal", interface=SCREEN_LOCK, member="ActiveChanged")
        for rule in (owner, lock, MatchRule(type="signal", interface=WATCHER)):
            self._send(message_bus.AddMatch(rule))
        self._send(message_bus.ListNames(), self._names_known)
        self._ask_host()

    def _names_known(self, body: Any) -> None:
        for name in body[0] if body else ():
            if name.startswith(HOST):
                self._hosts.add(name)
        self._update()

    def _update(self) -> None:
        # Plasma's service still reports a panel after its last one ended, so a panel that has
        # shown its own name must still be there. GNOME's extension has no such name.
        self._host_seen = self._host_seen or bool(self._hosts)
        self.visible = self._registered and self._wanted and (bool(self._hosts) or not self._host_seen)

    def _ask_host(self) -> None:
        """Whether anything displays the icons: a panel can end while the service lives on."""
        self._call(WATCHER, WATCHER_PATH, PROPERTIES, "Get", "ss",
                   (WATCHER, "IsStatusNotifierHostRegistered"), self._host_known)

    def _host_known(self, body: Any) -> None:
        self._wanted = body is not None and bool(body[0][1])
        if self._wanted and not self._registered:
            self._call(WATCHER, WATCHER_PATH, WATCHER, "RegisterStatusNotifierItem", "s",
                       (self._connection.unique_name,), self._registration_done)
            return
        self._update()

    def _registration_done(self, body: Any) -> None:
        self._registered = body is not None
        self._update()

    # -- messages ------------------------------------------------------------

    def _send(self, message: Any, answer: "Callable[[Any], None] | None" = None) -> None:
        serial = next(self._connection.outgoing_serial)
        if answer is not None:
            self._replies[serial] = answer
        self._connection.send(message, serial=serial)

    def _call(self, name: str, path: str, interface: str, method: str, signature: str, body: tuple,
              answer: "Callable[[Any], None]") -> None:
        """Ask another program; ``answer`` gets the reply's values, or None for an error."""
        from jeepney import DBusAddress, new_method_call  # type: ignore[import-not-found]

        self._send(new_method_call(DBusAddress(path, name, interface), method, signature, body), answer)

    def _signal(self, path: str, interface: str, member: str, signature: "str | None" = None,
                body: tuple = ()) -> None:
        from jeepney import DBusAddress, new_signal  # type: ignore[import-not-found]

        self._send(new_signal(DBusAddress(path, interface=interface), member, signature, body))

    def _handle(self, message: Any) -> None:
        from jeepney import HeaderFields, MessageType  # type: ignore[import-not-found]

        kind, fields = message.header.message_type, message.header.fields
        if kind in (MessageType.method_return, MessageType.error):
            answer = self._replies.pop(fields.get(HeaderFields.reply_serial, -1), None)
            if answer is not None:
                answer(message.body if kind is MessageType.method_return else None)
        elif kind is MessageType.signal:
            member = fields.get(HeaderFields.member)
            if member == "NameOwnerChanged" and message.body[0].startswith(HOST):
                (self._hosts.add if message.body[2] else self._hosts.discard)(message.body[0])
                self._update()
            elif member == "NameOwnerChanged" and message.body[0] == WATCHER:
                self._registered = False  # a new service knows nothing of this icon
                self._update()
                if message.body[2]:
                    self._ask_host()
            elif member == "ActiveChanged":
                self.locked = bool(message.body[0])
            elif member in ("StatusNotifierHostRegistered", "StatusNotifierHostUnregistered"):
                self._ask_host()
        elif kind is MessageType.method_call:
            self._serve(message)

    def _serve(self, message: Any) -> None:
        from jeepney import HeaderFields, MessageFlag, new_error, new_method_return  # type: ignore[import-not-found]

        fields = message.header.fields
        try:
            result = self._answer(fields.get(HeaderFields.path), fields.get(HeaderFields.interface),
                                  fields.get(HeaderFields.member), message.body)
        except Exception as e:  # noqa: BLE001 - a strange request must not end the icon
            logger.info("Status icon request failed: %s: %s", type(e).__name__, e)
            result = None
        if message.header.flags & MessageFlag.no_reply_expected:
            return
        self._send(new_error(message, "org.freedesktop.DBus.Error.UnknownMethod") if result is None
                   else new_method_return(message, *result))

    def _answer(self, path: Any, interface: Any, member: Any, body: Any) -> "tuple[Any, ...] | None":
        """(signature, values) of the reply, or None for something this icon does not have."""
        if interface == PROPERTIES:
            owned = self._item_properties() if path == ITEM_PATH else MENU_PROPERTIES
            if member == "GetAll":
                return "a{sv}", (owned,)
            if member == "Get" and body[1] in owned:
                return "v", (owned[body[1]],)
            return None
        if path == ITEM_PATH and member in ("Activate", "SecondaryActivate"):
            self._press(1)
            return None, ()
        if path == ITEM_PATH and member in ("ContextMenu", "Scroll", "ProvideXdgActivationToken"):
            return None, ()  # the desktop opens the menu itself
        if path != MENU_PATH:
            return None
        if member == "GetLayout":
            return "u(ia{sv}av)", (1, self._layout(body[0], body[1]))
        if member == "GetGroupProperties":
            known = range(len(self.entries) + 1)
            return "a(ia{sv})", ([(i, self._row(i)) for i in (body[0] or known) if i in known],)
        if member == "GetProperty":
            return "v", (self._row(body[0])[body[1]],)
        if member == "Event":
            self._event(body[0], body[1])
            return None, ()
        if member == "EventGroup":
            for event in body[0]:
                self._event(event[0], event[1])
            return "ai", ([],)
        if member == "AboutToShow":
            return "b", (False,)
        if member == "AboutToShowGroup":
            return "aiai", ([], [])
        return None

    # -- what the icon is ------------------------------------------------------

    def _item_properties(self) -> "dict[str, tuple[str, Any]]":
        return {
            "Category": ("s", "ApplicationStatus"), "Id": ("s", self.name), "Title": ("s", self.title),
            "Status": ("s", "Active"), "WindowId": ("i", 0), "IconName": ("s", ""),
            "IconThemePath": ("s", ""), "IconPixmap": ("a(iiay)", self._pixmaps),
            "OverlayIconName": ("s", ""), "OverlayIconPixmap": ("a(iiay)", []),
            "AttentionIconName": ("s", ""), "AttentionIconPixmap": ("a(iiay)", []),
            "AttentionMovieName": ("s", ""), "ToolTip": ("(sa(iiay)ss)", ("", [], self.title, "")),
            "ItemIsMenu": ("b", False), "Menu": ("o", MENU_PATH),
        }

    def _row(self, number: int) -> "dict[str, tuple[str, Any]]":
        """The properties of menu row ``number``: 0 is the menu itself, 1 the first entry."""
        if number == 0:
            return {"children-display": ("s", "submenu")}
        entry = self.entries[number - 1]
        if entry is None:
            return {"type": ("s", "separator"), "visible": ("b", True)}
        return {"label": ("s", entry[0].replace("_", "__")),  # a single "_" would mark an access key
                "enabled": ("b", True), "visible": ("b", True)}

    def _layout(self, parent: int, depth: int) -> tuple:
        rows = [] if parent or depth == 0 else [
            ("(ia{sv}av)", (i, self._row(i), [])) for i in range(1, len(self.entries) + 1)]
        return parent, self._row(parent), rows

    def _event(self, number: int, kind: str) -> None:
        if kind == "clicked":
            self._press(number)

    def _press(self, number: int) -> None:
        entry = self.entries[number - 1] if 0 < number <= len(self.entries) else None
        if entry is not None:
            entry[1]()


MENU_PROPERTIES: "dict[str, tuple[str, Any]]" = {
    "Version": ("u", 3), "Status": ("s", "normal"), "TextDirection": ("s", "ltr"),
    "IconThemePath": ("as", []),
}


# ------------------------------------------------------------------------- X11

def x11_accept_clicks(icon: Any) -> None:
    """pystray's X11 icon handles clicks but never asks X for them; only GNOME sends them anyway."""
    import Xlib.X  # type: ignore[import-not-found]

    icon._window.change_attributes(
        event_mask=Xlib.X.ExposureMask | Xlib.X.StructureNotifyMask | Xlib.X.ButtonPressMask)
    icon._display.flush()


def x11_icon_shown(icon: Any) -> bool:
    """Whether a tray really displays pystray's X11 icon. KDE accepts it and leaves it 1x1, and a
    tray that ends hands it back to the desktop, where it is an ordinary little window."""
    try:
        import Xlib.X  # type: ignore[import-not-found]
        import Xlib.display  # type: ignore[import-not-found]

        display = Xlib.display.Display()
        try:
            window = display.create_resource_object("window", icon._window.id)
            size = window.get_geometry()
            tray = display.intern_atom(f"_NET_SYSTEM_TRAY_S{display.get_default_screen()}")
            return (min(size.width, size.height) >= 8
                    and display.get_selection_owner(tray) != Xlib.X.NONE
                    and window.get_attributes().map_state == Xlib.X.IsViewable)
        finally:
            display.close()
    except Exception as e:  # noqa: BLE001 - an icon nobody can vouch for must not hide the window
        logger.info("Could not look at the tray icon: %s: %s", type(e).__name__, e)
        return False


def activate_window(widget_id: int) -> None:
    """Ask the window manager to show the window of ``widget_id`` and bring it to the front.

    GNOME keeps a minimised window mapped, so Tk's ``deiconify`` changes nothing there. This is the
    request a task bar sends (``_NET_ACTIVE_WINDOW``, source 2).
    """
    try:
        import Xlib.X  # type: ignore[import-not-found]
        import Xlib.display  # type: ignore[import-not-found]
        from Xlib.protocol import event  # type: ignore[import-not-found]

        display = Xlib.display.Display()
        try:
            root = display.screen().root
            state = display.intern_atom("WM_STATE")
            window = display.create_resource_object("window", widget_id)
            # Tk wraps its window in another one, and only that one is known to the window manager.
            while window.id != root.id and window.get_full_property(state, Xlib.X.AnyPropertyType) is None:
                window = window.query_tree().parent
                if window == Xlib.X.NONE:
                    return
            if window.id == root.id:
                return
            root.send_event(event.ClientMessage(
                window=window, client_type=display.intern_atom("_NET_ACTIVE_WINDOW"),
                data=(32, [2, Xlib.X.CurrentTime, 0, 0, 0])),
                event_mask=Xlib.X.SubstructureRedirectMask | Xlib.X.SubstructureNotifyMask)
            display.sync()
        finally:
            display.close()
    except Exception as e:  # noqa: BLE001 - Tk's own request has been made already
        logger.info("Could not ask for the window: %s: %s", type(e).__name__, e)
