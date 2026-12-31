"""Read-only controller shortcuts for Windows.

Steam Controller (2026): back buttons come straight from its HID input reports.
Nothing is ever written to the device - SDL and similar libraries switch off the
built-in mouse/keyboard ("lizard") mode, which would break the desktop cursor for
as long as a tray app is running. Report layout follows SDL_hidapi_steam_triton.c.

Xbox-compatible pads: View + right stick click through XInput.
"""
import ctypes
import threading
import time

VALVE = 0x28DE
STEAM_CONTROLLERS = {0x1302, 0x1303, 0x1304, 0x1305}  # wired, Bluetooth, two dongles
STATE_REPORTS = {0x42, 0x45, 0x47}
BUTTONS = {"L4": 0x00020000, "L5": 0x00040000, "R4": 0x00000080, "R5": 0x00000100}
STEAM_PRESS_MASK = 0x0CCFFFFF  # Buttons and clicks, excluding touch and grip sensing.
STEAM_TRIGGER_CLICKS = (0x08000000, 0x00800000)
XINPUT_CHORD = 0x0020 | 0x0080  # View + right stick click
XINPUT_PRESS_MASK = 0xF3FF
HOLD_S = 0.45
RESCAN_S = 5


def steam_buttons(report):
    """Button mask of a state report, or None for battery/wireless/other reports."""
    if len(report) < 6 or report[0] not in STATE_REPORTS:
        return None
    return int.from_bytes(bytes(report[2:6]), "little")


def _steam_presses(report, buttons):
    pressed = buttons & STEAM_PRESS_MASK
    if len(report) >= 10:
        for offset, flag in zip((6, 8), STEAM_TRIGGER_CLICKS):
            if int.from_bytes(bytes(report[offset:offset+2]), "little", signed=True) > 4096:
                pressed |= flag
    return pressed


class Gesture:
    """Tap -> "screen" on release; hold -> "area" as soon as the hold time passes."""

    def __init__(self):
        self._since = None
        self._fired = False

    def feed(self, down, now):
        if down:
            if self._since is None:
                self._since, self._fired = now, False
            elif not self._fired and now - self._since >= HOLD_S:
                self._fired = True
                return "area"
        elif self._since is not None:
            tapped = not self._fired
            self._since = None
            if tapped:
                return "screen"
        return None


class _XInputState(ctypes.Structure):
    _fields_ = [("packet", ctypes.c_uint32), ("buttons", ctypes.c_uint16),
                ("triggers", ctypes.c_uint8 * 2), ("sticks", ctypes.c_int16 * 4)]


def _xinput_buttons(state):
    return ((state.buttons & XINPUT_PRESS_MASK)
            | ((state.triggers[0] > 30) << 16) | ((state.triggers[1] > 30) << 17))


def _xinput_events(gesture, previous, buttons, now):
    if buttons & ~previous:
        yield "xinput_press"
    action = gesture.feed(buttons & XINPUT_CHORD == XINPUT_CHORD, now)
    if action:
        yield f"xinput_{action}"
    if previous and not buttons:
        yield "xinput_end"


class Listener:
    """button() returns the selected back button name, or None when switched off."""

    def __init__(self, button, log, select):
        self._button, self._log = button, log
        self._select = select
        self._open = set()
        self._lock = threading.Lock()

    def start(self):
        for target in (self._scan_steam, self._poll_xinput):
            threading.Thread(target=target, daemon=True).start()

    def _scan_steam(self):
        try:
            import hid
        except ImportError as exc:
            self._log(f"[pad] Steam Controller support unavailable: {exc}")
            return
        self._log("[pad] listening for Steam Controller")
        while True:
            try:
                for info in hid.enumerate(VALVE, 0):
                    if info["product_id"] not in STEAM_CONTROLLERS:
                        continue
                    # Windows owns the mouse and keyboard collections exclusively.
                    if info["usage_page"] == 1 and info["usage"] in (2, 6):
                        continue
                    with self._lock:
                        if info["path"] in self._open:
                            continue
                        self._open.add(info["path"])
                    threading.Thread(target=self._read_steam, args=(hid, info["path"]),
                                     daemon=True).start()
            except Exception as exc:
                self._log(f"[pad] scan failed: {exc}")
            time.sleep(RESCAN_S)

    def _read_steam(self, hid, path):
        device = hid.device()
        active, previous, seen = 0, 0, False
        try:
            device.open_path(path)
            while True:
                report = device.read(64, 100)
                buttons = steam_buttons(report)
                wanted = BUTTONS.get(self._button(), 0)
                if active and active != wanted:
                    self._select("cancel", path)
                    active = 0
                if buttons is not None:
                    if not seen:
                        seen = True
                        self._log("[pad] Steam Controller reports received")
                    presses = _steam_presses(report, buttons)
                    down = presses & wanted
                    if down and not active:
                        self._select("press", path)
                    else:
                        if wanted and presses & ~previous & ~wanted:
                            self._select("dismiss", path)
                        if active and not down:
                            self._select("release", path)
                    active = down
                    previous = presses
        except (OSError, ValueError) as exc:
            if seen:
                self._log(f"[pad] Steam Controller disconnected: {exc}")
        finally:
            if active:
                self._select("cancel", path)
            device.close()
            with self._lock:
                self._open.discard(path)

    def _poll_xinput(self):
        try:
            get_state = ctypes.WinDLL("xinput1_4").XInputGetState
        except (AttributeError, OSError) as exc:
            self._log(f"[pad] XInput unavailable: {exc}")
            return
        gestures = [Gesture() for _ in range(4)]
        previous = [0] * 4
        retry = [0.0] * 4  # querying an empty slot is slow, so back off
        state = _XInputState()
        while True:
            now = time.monotonic()
            for slot in range(4):
                if now < retry[slot]:
                    continue
                disconnected = bool(get_state(slot, ctypes.byref(state)))
                if disconnected or self._button() is None:
                    if previous[slot]:
                        self._select("xinput_end", slot)
                        gestures[slot] = Gesture()
                    previous[slot] = 0
                    if disconnected:
                        retry[slot] = now + RESCAN_S
                    continue
                buttons = _xinput_buttons(state)
                for event in _xinput_events(gestures[slot], previous[slot], buttons, now):
                    self._select(event, slot)
                previous[slot] = buttons
            time.sleep(0.03)
