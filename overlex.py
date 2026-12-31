#!/usr/bin/env python3
"""
OverLex - Screen Translation Overlay
Ctrl + Middle Click (Win) / Option + Click (mac) -> instant EN->RU word translation.
Same gesture, but drag before releasing -> select a region, OCR the whole thing,
translate it as one block of text.
Steam Controller back button -> point and translate. Ctrl+Alt+Home -> whole screen.
Windows: PowerShell / Windows.Media.Ocr
macOS:   Swift / Vision.framework
"""
import os, sys, re, time, threading, signal, io, math, platform, tempfile
from pathlib import Path
from collections import OrderedDict, deque
from concurrent.futures import Future
import urllib.request, urllib.parse, json as _json

import controllers
import typography
import updates
import mss
from PIL import Image, ImageChops, ImageEnhance, ImageStat
from pynput import mouse as pmouse, keyboard as pkeyboard

_IS_WIN = platform.system() == "Windows"
_IS_MAC = platform.system() == "Darwin"

_exe_dir = Path(sys.executable if getattr(sys,"frozen",False) else __file__).parent

def _writable_data_dir() -> Path:
    """Log file and the generated Windows OCR helper script need a location the
    process can always write to - a Program Files install only grants that to a
    per-user data dir, not to the install directory itself."""
    if not getattr(sys, "frozen", False):
        return _exe_dir
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) if _IS_WIN \
        else Path.home() / "Library" / "Application Support"
    d = base / "OverLex"
    d.mkdir(parents=True, exist_ok=True)
    return d

_data_dir = _writable_data_dir()
_LOG = open(_data_dir / "overlex.log", "w", buffering=1, encoding="utf-8")
def _log(*a):
    message = " ".join(map(str, a))
    for stream in (_LOG, sys.stdout):
        if stream is None:
            continue
        try:
            print(message, file=stream)
        except (OSError, UnicodeError, ValueError):
            # A closed pipe or legacy Windows code page must not abort rendering.
            continue

_log(f"[OverLex] start | {platform.system()} {platform.release()}")

CAPTURE_W, CAPTURE_H = 900, 180
OCR_SCALE  = 2
OCR_UPSCALE_MAX_SIDE = 500  # skip the 2x upscale/enhance pass above this size - already legible, and it's pure wasted CPU on big sentence-mode regions
HIDE_MS    = 5000
SRC, DST   = "en", "ru"
HIT_PAD    = 4
CACHE_MAX  = 500
APP_NAME   = "OverLex"
_TR_URL    = "https://translate.googleapis.com/translate_a/single"
_TR_URL_FALLBACK = "https://api.mymemory.translated.net/get"

# == Settings =================================================================

_SETTINGS_FILE = _data_dir / "settings.json"

def _load_settings():
    settings = {"pad_button": "L5"}
    try:
        stored = _json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
        if stored.get("pad_button") in (None, *controllers.BUTTONS):
            settings.update(stored)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError) as exc:
        _log(f"[settings] {exc}")
    return settings

_settings = _load_settings()

def _set_pad_button(name):
    _settings["pad_button"] = name
    try:
        _SETTINGS_FILE.write_text(_json.dumps(_settings), encoding="utf-8")
    except OSError as exc:
        _log(f"[settings] {exc}")

# == OCR ======================================================================

_PS_BODY = r"""
param([string]$imgPath)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing
$null=[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Storage.Streams.IBuffer,Windows.Foundation,ContentType=WindowsRuntime]

# PowerShell's own dispatch never gives .NET reflection metadata for a WinRT
# instance-method result (always plain System.__ComObject, zero interfaces) - only
# plain IDispatch-style property/method access works, not generic interface members
# like IAsyncOperation<T>.GetResults(). And Add-Type -TypeDefinition can't reference
# raw .winmd files (its legacy CodeDom compiler doesn't understand metadata-only
# assemblies). So compile with the real Roslyn csc.exe directly - which does support
# .winmd references, same as any classic desktop project calling WinRT APIs - and
# load the resulting DLL, which carries proper static typing throughout.
function Resolve-RefAssembly($simpleName) {
    $loaded = [AppDomain]::CurrentDomain.GetAssemblies() | Where-Object { $_.GetName().Name -eq $simpleName } | Select-Object -First 1
    if ($loaded) { return $loaded.Location }
    return ([System.Reflection.Assembly]::Load($simpleName)).Location
}
$winmdDir = "$env:WINDIR\System32\WinMetadata"
$mscorlibDll = ([object].Assembly.Location)
$systemRuntimeDll = Resolve-RefAssembly "System.Runtime"
$csc = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe" }

$dllPath = Join-Path $env:TEMP "OverLexOcrHelper_v2.dll"
if (-not (Test-Path $dllPath)) {
    # Poll Status/GetResults directly instead of using AsTask<T>: AsTask comes from
    # System.Runtime.WindowsRuntime.dll, which carries its own embedded definition of
    # Windows.Foundation.IAsyncOperation<T> that doesn't type-match the one resolved
    # from our own explicit Windows.Foundation.winmd reference (needed transitively by
    # Windows.Media.winmd/Windows.Graphics.winmd) - "no extension method found" despite
    # the interface itself resolving fine. Avoiding AsTask avoids that whole conflict.
    $csSource = @'
using Windows.Foundation;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;
public static class OcrHelper {
    public static string Recognize(SoftwareBitmap bitmap) {
        var engine = OcrEngine.TryCreateFromUserProfileLanguages();
        if (engine == null) throw new System.Exception("No OCR engine available for the current user profile languages");
        var op = engine.RecognizeAsync(bitmap);
        while (op.Status == AsyncStatus.Started) { System.Threading.Thread.Sleep(5); }
        if (op.Status == AsyncStatus.Error) { throw new System.Exception("OCR failed: " + op.ErrorCode); }
        var output = new System.Text.StringBuilder();
        var result = op.GetResults();
        foreach (var line in result.Lines) {
            foreach (var word in line.Words) {
                var r = word.BoundingRect;
                output.AppendFormat(System.Globalization.CultureInfo.InvariantCulture,
                    "{0}|{1}|{2}|{3}|{4}\n", r.X, r.Y, r.Width, r.Height, word.Text);
            }
        }
        return output.ToString();
    }
}
'@
    $csPath = Join-Path $env:TEMP "OverLexOcrHelper_v2.cs"
    Set-Content -Path $csPath -Value $csSource -Encoding UTF8
    $winRuntimeDll = Resolve-RefAssembly "System.Runtime.WindowsRuntime"
    $refs = @($mscorlibDll, $systemRuntimeDll, $winRuntimeDll, "$winmdDir\Windows.Foundation.winmd", "$winmdDir\Windows.Media.winmd", "$winmdDir\Windows.Graphics.winmd") -join ";"
    $cscOut = & $csc /nologo /target:library "/out:$dllPath" "/reference:$refs" $csPath 2>&1
    if ($LASTEXITCODE -ne 0) { throw "csc.exe failed: $cscOut" }
}
Add-Type -Path $dllPath

$src = [System.Drawing.Bitmap]::FromFile($imgPath)
$w = $src.Width
$h = $src.Height
$rect = New-Object System.Drawing.Rectangle(0, 0, $w, $h)
$bmpData = $src.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::ReadOnly, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
$bytes = New-Object byte[] ($bmpData.Stride * $h)
[System.Runtime.InteropServices.Marshal]::Copy($bmpData.Scan0, $bytes, 0, $bytes.Length)
$src.UnlockBits($bmpData)
$src.Dispose()

$buffer = [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer($bytes)
$bitmap = [Windows.Graphics.Imaging.SoftwareBitmap]::CreateCopyFromBuffer(
    $buffer, [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [uint32]$w, [uint32]$h)

[Console]::Write([OcrHelper]::Recognize($bitmap))
"""

if _IS_WIN:
    import subprocess
    _ocr_ready = threading.Event()
    _PS_SCRIPT = _data_dir / "_ocr_helper.ps1"
    _PS_SCRIPT.write_text(_PS_BODY, encoding="utf-8")

    def _ocr(img: Image.Image):
        with tempfile.NamedTemporaryFile(suffix=".bmp", delete=False) as f:
            img.save(f.name, "BMP"); tmp = f.name
        try:
            # StorageFile requires absolute path
            abs_tmp = str(Path(tmp).resolve())
            r = subprocess.run(
                ["powershell", "-NonInteractive", "-NoProfile",
                 "-ExecutionPolicy", "Bypass", "-File", str(_PS_SCRIPT), abs_tmp],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=12 if _ocr_ready.is_set() else 45,
                creationflags=subprocess.CREATE_NO_WINDOW)
            if r.returncode or r.stderr.strip():
                raise RuntimeError(f"OCR helper failed ({r.returncode}): {r.stderr[:500]}")
            _ocr_ready.set()
            items = []
            for line in r.stdout.strip().splitlines():
                p = line.strip().split("|")
                if len(p) != 5: continue
                try:
                    x,y,w,h = float(p[0]),float(p[1]),float(p[2]),float(p[3])
                    items.append(([[x,y],[x+w,y],[x+w,y+h],[x,y+h]], p[4], 1.0))
                except: pass
            return items
        finally:
            try: os.unlink(tmp)
            except: pass

elif _IS_MAC:
    import subprocess
    if getattr(sys, "frozen", False):
        # PyInstaller's onedir macOS layout puts bundled binaries under Contents/Frameworks
        # (sys._MEIPASS), not next to the executable in Contents/MacOS (sys.executable).
        # build_mac.sh bundles a precompiled _ocr_helper_bin there so end users never need Xcode.
        _SWIFT_BIN = Path(sys._MEIPASS) / "_ocr_helper_bin"
    else:
        _SWIFT_BIN = _exe_dir / "_ocr_helper_bin"
        if not _SWIFT_BIN.exists():
            _SWIFT_SRC = Path(__file__).resolve().parent / "macos_ocr_helper.swift"
            _log("[ocr] compiling swift helper...")
            subprocess.run(["swiftc", str(_SWIFT_SRC), "-O", "-o", str(_SWIFT_BIN)], check=True)

    def _ocr(img: Image.Image):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            img.save(f.name); tmp = f.name
        try:
            r = subprocess.run([str(_SWIFT_BIN), tmp],
                               capture_output=True, text=True, timeout=45)  # first run loads the Vision model
            items = []
            for line in r.stdout.strip().splitlines():
                p = line.strip().split("|")
                if len(p) != 5: continue
                try:
                    x,y,w,h = float(p[0]),float(p[1]),float(p[2]),float(p[3])
                    items.append(([[x,y],[x+w,y],[x+w,y+h],[x,y+h]], p[4], 1.0))
                except: pass
            return items
        finally:
            try: os.unlink(tmp)
            except: pass
else:
    raise RuntimeError(f"Unsupported platform: {platform.system()}")

_log("[OverLex] OCR ready")

# == Qt =======================================================================

from PySide6.QtWidgets import (QApplication, QWidget,
                             QSystemTrayIcon, QMenu, QStyle)
from PySide6.QtCore   import Qt, QTimer, Signal, QObject, QPoint, QPointF, QRect, QRectF, QUrl
from PySide6.QtGui    import (QFont, QColor, QPainter, QPainterPath, QPen,
                             QFontMetrics, QFontMetricsF, QIcon, QImage, QPixmap,
                             QAction, QDesktopServices, QRadialGradient)

class _Bus(QObject):
    show       = Signal(int, int, int, str, object)
    hide_now   = Signal()
    show_block = Signal(int, int, int, str, object)
    sel_start  = Signal(int, int)
    sel_move   = Signal(int, int)
    freeze = Signal(int, int, int)
    word = Signal(int, int, int)
    sel_end = Signal(int, int, int)
    sel_cancel = Signal()
    pad = Signal(str)
    pad_select = Signal(str, object)
    pad_preview = Signal(int, object)
    mouse_hold = Signal(str, int, int, int)
    show_screen = Signal(int, object)
    scan_done = Signal(int, str)
bus = _Bus()

# == Translation ==============================================================

_cache: OrderedDict = OrderedDict()

def _get_json(url, params):
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{url}?{q}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=4) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        return _json.loads(resp.read())

def _tr_google(text):
    data = _get_json(_TR_URL, {"client":"gtx","sl":SRC,"tl":DST,"dt":"t","q":text})
    return "".join(s[0] for s in data[0] if s[0]) if data[0] else text

def _tr_fallback(text):
    # Independent provider/quota from Google's endpoint above - covers the case
    # where that endpoint is rate-limited (observed directly during development:
    # repeated testing got it to return 429) rather than genuinely down.
    data = _get_json(_TR_URL_FALLBACK, {"q": text, "langpair": f"{SRC}|{DST}"})
    if data.get("responseStatus") != 200 or data.get("quotaFinished"):
        raise RuntimeError(f"fallback provider exhausted: {data.get('responseDetails')}")
    out = (data.get("responseData") or {}).get("translatedText")
    if not out: raise RuntimeError("fallback provider returned no translation")
    return out

def _tr(text):
    k = text.strip()
    with _cache_lock:
        if k in _cache:
            _cache.move_to_end(k)
            return _cache[k]
    result = text
    for name, fn in (("google", _tr_google), ("google-retry", _tr_google), ("fallback", _tr_fallback)):
        try:
            result = fn(text)
            break
        except Exception as e:
            _log(f"[tr] {name} failed: {e}")
            if name == "google": time.sleep(0.4)
    else:
        return text
    with _cache_lock:
        _cache[k] = result
        if len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)
    return result

# == Input hooks ==============================================================

def _keys(*names):
    return {getattr(pkeyboard.Key, name) for name in names if hasattr(pkeyboard.Key, name)}

_CTRL_KEYS = _keys("ctrl", "ctrl_l", "ctrl_r")
_ALT_KEYS = _keys("alt", "alt_l", "alt_r", "alt_gr")

DRAG_PX = 6  # move further than this before release -> sentence mode; otherwise -> word mode
WM_MBUTTONDOWN = 0x0207; WM_MBUTTONUP = 0x0208

_ctrl = False; _alt = False; _last_xy = (0, 0)
_armed = False; _drag_button = None; _press_xy = (0, 0); _dragging = False
_mouse_ctl = pmouse.Controller()
_ms_listener = None

# A generation counter, not a busy-flag: translation now retries and can fall back to
# a second provider, so a single call can take a few seconds. A boolean "busy" gate
# would silently drop a new selection made while an old one was still resolving,
# leaving its stale result sitting on screen looking "stuck". Instead every gesture
# always starts immediately, and a result only gets displayed if it's still the most
# recent request by the time it completes - an outdated one is just discarded.
_cache_lock = threading.Lock()
_gen_lock = threading.Lock()
_gen = 0
def _next_gen():
    global _gen
    with _gen_lock:
        _gen += 1
        return _gen

# Defense in depth against re-capturing our own still-visible popup: if the
# excluded-from-capture window handle ever fails to actually protect a popup
# (older Windows build, odd DWM/driver state, a handle recreated after the
# affinity was applied - see _exclude_from_capture), OCR reads back the
# popup's OWN rendered translation instead of real screen content. That
# looks exactly like "the result never updates" because "translating" an
# already-translated string back to itself is close to a no-op. Detecting it
# doesn't depend on any capture API working correctly: newly-OCR'd SOURCE
# text matching the LAST shown RESULT text is a strong, cheap signal of self-
# capture (real source text coincidentally matching a prior translation is
# vanishingly unlikely), so treat a match as a bad frame and drop it instead
# of displaying a misleadingly "successful" stale result.
_last_result_text = None

def _looks_like_self_capture(source_text: str) -> bool:
    previous_text = _last_result_text
    if not previous_text:
        return False
    def tokens(text):
        return re.findall(r"\w+", text.casefold())
    source = tokens(source_text)
    previous = tokens(previous_text)
    if not source:
        return False
    if source == previous:
        return True
    # An adjacent line may intersect only a fragment of a Russian popup.
    # Never suppress a shared English word (e.g. a product name).
    if not re.search("[а-яё]", source_text.casefold()):
        return False
    return any(previous[i:i+len(source)] == source for i in range(len(previous)))

def _start_at(x, y):
    gen = _next_gen()
    threading.Thread(target=_run, args=(x, y, gen), daemon=True).start()

def _current_xy():
    try:
        x, y = _mouse_ctl.position
        return int(x), int(y)
    except Exception:
        return _last_xy

def _cancel_selection():
    global _armed, _dragging
    _armed = _dragging = False
    _next_gen()
    bus.hide_now.emit()
    bus.sel_cancel.emit()


# Steam Input can bind any controller button to these key combinations.
_HOTKEYS = {pkeyboard.Key.home: "screen", pkeyboard.Key.end: "area"} \
    if hasattr(pkeyboard.Key, "home") else {}
_hot_down = set()
_SELECT_KEY = pkeyboard.Key.f8

def _kp(k):
    global _ctrl, _alt
    if k == _SELECT_KEY:
        if _ctrl and _alt and k not in _hot_down:
            _hot_down.add(k)
            bus.pad_select.emit("press", "keyboard")
        return
    if k in _HOTKEYS:
        # A held button auto-repeats; only the first press may toggle.
        if _ctrl and _alt and k not in _hot_down:
            _hot_down.add(k)
            bus.pad.emit(_HOTKEYS[k])
        return
    if k in _CTRL_KEYS: _ctrl = True
    elif k in _ALT_KEYS: _alt = True
    elif k == pkeyboard.Key.esc:
        _cancel_selection()
    elif _IS_MAC and k == pkeyboard.Key.space and _ctrl and _alt:
        _log("[input] Ctrl+Option+Space")
        _start_at(*_current_xy())

def _kr(k):
    global _ctrl, _alt
    if k == _SELECT_KEY and k in _hot_down:
        bus.pad_select.emit("release", "keyboard")
    _hot_down.discard(k)
    if k in _CTRL_KEYS: _ctrl = False
    elif k in _ALT_KEYS: _alt = False

def _mm(x, y):
    global _last_xy, _dragging
    _last_xy = (x, y)
    if not _armed: return
    if not _dragging:
        dx, dy = x-_press_xy[0], y-_press_xy[1]
        if dx*dx + dy*dy >= DRAG_PX*DRAG_PX:
            _dragging = True
            bus.mouse_hold.emit("cancel", _gen, int(x), int(y))
            bus.sel_start.emit(int(_press_xy[0]), int(_press_xy[1]))
    if _dragging:
        bus.sel_move.emit(int(x), int(y))

def _mc(x, y, b, pressed):
    global _armed, _drag_button, _press_xy, _dragging, _press_time
    if _armed:
        if not pressed and b == _drag_button:
            _armed = False
            if _dragging:
                _dragging = False
                bus.sel_end.emit(_gen, int(x), int(y))
            elif time.monotonic()-_press_time >= controllers.HOLD_S:
                bus.sel_cancel.emit()
                bus.mouse_hold.emit("release", _gen, *_press_xy)
            else:
                bus.mouse_hold.emit("cancel", _gen, *_press_xy)
                if _IS_WIN:
                    bus.word.emit(_gen, *_press_xy)
                else:
                    _start_at(*_press_xy)
        return
    if not pressed: return
    trigger = ((_IS_MAC and b == pmouse.Button.left and _alt) or
               (_IS_WIN and b == pmouse.Button.middle and _middle_owned))
    if trigger:
        _log(f"[input] {'Option' if _IS_MAC else 'Ctrl'}+Click at {int(x)},{int(y)}, hiding any visible popup")
        # Clear whatever's currently on screen the instant a new gesture starts,
        # so a slow/failed new request can never look like "stuck on the old
        # answer" - the old one is gone immediately regardless of what happens next.
        gen = _next_gen()
        bus.hide_now.emit()
        if _IS_WIN:
            bus.freeze.emit(gen, int(x), int(y))
        _armed = True; _drag_button = b; _press_xy = (int(x), int(y)); _dragging = False
        _press_time = time.monotonic()
        bus.mouse_hold.emit("press", gen, *_press_xy)
    elif (_IS_MAC and b != pmouse.Button.left) or (_IS_WIN and b != pmouse.Button.middle):
        _next_gen()
        bus.hide_now.emit()

_middle_owned = False
_wheel_until = 0.0
_press_time = 0.0

def _win_event_filter(msg, data):
    # Swallow the Ctrl+MiddleClick gesture at the OS level so Windows' native
    # middle-click autoscroll (page panning) never engages in the foreground app
    # (e.g. a browser) while the user is triggering an OverLex selection.
    #
    # suppress_event() raises immediately to abort this hook call, so on_click
    # would never fire for a suppressed event - it has to be driven by hand here,
    # from the raw MSLLHOOKSTRUCT coordinates, before calling it.
    global _middle_owned, _wheel_until
    if msg in (0x020A, 0x020E):
        if _tray_ref and _tray_ref.enabled:
            if _armed or time.monotonic() < _wheel_until:
                _ms_listener.suppress_event()
                return False
            # A real scroll changes the content under any pending translation.
            _next_gen()
            bus.hide_now.emit()
        return True
    if msg == WM_MBUTTONDOWN and _tray_ref and _tray_ref.enabled:
        import ctypes
        if ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000:
            _middle_owned = True
            _mc(data.pt.x, data.pt.y, pmouse.Button.middle, True)
            _ms_listener.suppress_event()
    elif _middle_owned:
        if msg == WM_MBUTTONUP:
            _middle_owned = False
            if _armed:
                _wheel_until = time.monotonic() + 0.25
                _mm(data.pt.x, data.pt.y)
            _mc(data.pt.x, data.pt.y, pmouse.Button.middle, False)
            _ms_listener.suppress_event()
        elif _armed and msg == 0x0200:
            _mm(data.pt.x, data.pt.y)
            return False
    if msg in (WM_MBUTTONDOWN, WM_MBUTTONUP):
        return False  # don't process the same gesture via on_click
    return True

# == OCR helpers ==============================================================

def _rect(bbox):
    xs,ys = [float(p[0]) for p in bbox],[float(p[1]) for p in bbox]
    bx,by = min(xs),min(ys); return bx,by,max(xs)-bx,max(ys)-by

def _hit_word(rows, rx, ry):
    # Prefer containment over OCR reading order, with a small margin for gaps.
    best = None
    for bbox, text, _ in rows:
        if not text.strip():
            continue
        x, y, w, h = _rect(bbox)
        dx = max(x-rx, rx-x-w, 0)
        dy = max(y-ry, ry-y-h, 0)
        distance = dx*dx + dy*dy
        if distance > (HIT_PAD * OCR_SCALE)**2:
            continue
        score = (distance, (rx-x-w/2)**2 + (ry-y-h/2)**2)
        if best is None or score < best[0]:
            best = score, _word_at(text, x, w, rx)
    return best[1] if best else None


def _word_at(text, bx, bw, rx):
    words = text.split()
    if not words: return text
    if len(words) == 1: return words[0]
    total = sum(len(w) for w in words) or 1
    cx = bx
    for w in words:
        ww = bw*len(w)/total
        if cx <= rx <= cx+ww: return w
        cx += ww
    cx,best,bd = bx,words[0],float("inf")
    for w in words:
        ww = bw*len(w)/total
        d = abs(rx-(cx+ww/2))
        if d < bd: best,bd = w,d
        cx += ww
    return best

def _group_text(rows):
    """Reflow OCR boxes (word-level on Windows, line-level on macOS) into
    reading-order text: cluster by vertical overlap into lines, sort each
    line left-to-right, sort lines top-to-bottom."""
    items = []
    for bbox, text, _ in rows:
        t = text.strip()
        if not t: continue
        bx, by, bw, bh = _rect(bbox)
        items.append((by, by+bh, bx, t))
    if not items: return ""
    items.sort(key=lambda it: (it[0], it[2]))
    lines, cur, cur_bottom = [], [items[0]], items[0][1]
    for it in items[1:]:
        if it[0] >= cur_bottom:
            lines.append(cur); cur = [it]; cur_bottom = it[1]
        else:
            cur.append(it); cur_bottom = max(cur_bottom, it[1])
    lines.append(cur)
    return "\n".join(
        " ".join(w[3] for w in sorted(ln, key=lambda w: w[2]))
        for ln in lines)

def _ends_sentence(text):
    return text.rstrip('”’"\'»)]} ').endswith((".", "!", "?", "…"))


def _wrapped_continuation(lines, left, top, height, text):
    pl, pt, _, pb, previous = lines[-1]
    # A lowercase continuation with a shared margin can have a smaller OCR
    # box (especially a short final line). Check the spacing of the text rows.
    reference = max(height, pb-pt)
    if (_ends_sentence(previous) or not text[0].islower() or abs(left-pl) > .55*reference):
        return False
    if top-pb > 1.15*reference:
        return False
    if len(lines) == 1:
        return True
    _, above_top, _, above_bottom, _ = lines[-2]
    previous_step = (pt+pb-above_top-above_bottom)/2
    current_step = top+height/2-(pt+pb)/2
    return .7*previous_step <= current_step <= 1.28*previous_step


def _group_blocks(rows, selection=False):
    """Cluster OCR boxes from a whole screen into paragraphs.
    Keep the source line rectangles inside each paragraph."""
    boxes = []
    for bbox, text, _ in rows:
        if text.strip():
            x, y, w, h = _rect(bbox)
            boxes.append((x, y, x+w, y+h, text.strip()))
    lines = []
    for l, t, r, b, text in sorted(boxes):
        for line in lines:
            overlap = min(b, line[3]) - max(t, line[1])
            height = max(b-t, line[3]-line[1])
            if overlap >= .4*min(b-t, line[3]-line[1]) and l-line[2] <= 1.2*height:
                line[1], line[2], line[3] = min(t, line[1]), max(r, line[2]), max(b, line[3])
                line[4] += " " + text
                break
        else:
            lines.append([l, t, r, b, text])
    blocks = []
    for l, t, r, b, text in sorted(lines, key=lambda line: (line[1], line[0])):
        height = b-t
        for block in blocks:
            pl, pt, pr, pb, previous = block[6][-1]
            aligned = min(abs(l-pl), abs(r-pr), abs(l+r-pl-pr)/2) <= height
            words = previous.split()
            name_heading = (len(block[6]) == 1 and 2 <= len(words) <= 5
                            and all(word[0].isupper() and word[-1].isalpha() for word in words)
                            and len(text.split()) >= 5 and text[0].isupper() and not text.isupper())
            heading_break = selection and not text.isupper() and (
                (previous.isupper() and (pr-pl < .8*(r-l) or len(block[6]) == 1)) or name_heading or
                (len(previous.split()) <= 4 and len(text.split()) >= 5 and pr-pl < .65*(r-l)
                 and not previous.endswith((".", "!", "?", "…"))
                 and (pb-pt > 1.12*height or l-pl > .55*height)))
            # Text at a sentence ending followed by wider vertical spacing often starts a new paragraph.
            gap = (.6 if _ends_sentence(previous) else .78) if selection else 1.1
            standard = t-pb <= gap*height and .7*(pb-pt) <= height <= 1.5*(pb-pt)
            continuation = (.55*(pb-pt) <= height <= 1.6*(pb-pt)
                            and _wrapped_continuation(block[6], l, t, height, text))
            if (aligned and not heading_break and -.2*height <= t-pb and (standard or continuation)
                    and min(r, pr) > max(l, pl)):
                block[0], block[2], block[3] = min(l, block[0]), max(r, block[2]), max(b, block[3])
                block[4] += " " + text
                block[6].append((l, t, r, b, text))
                break
        else:
            blocks.append([l, t, r, b, text, height, [(l, t, r, b, text)]])
    return [tuple(block) for block in blocks]


def _point_block(blocks, x, y):
    def distance(line):
        l, t, r, b, _ = line
        return max(l-x, x-r, 0)**2 + max(t-y, y-b, 0)**2

    if blocks:
        nearest = min(blocks, key=lambda block: min(map(distance, block[6])))
        # Allow the space between lines, while leaving distant text unselected.
        if min(map(distance, nearest[6])) <= max(6, nearest[5]/2)**2:
            return [nearest]
    return []


def _paragraph_chain(blocks, x, y):
    chain = _point_block(blocks, x, y)
    if not chain:
        return chain
    # Follow nearby, similarly sized text in the same column. Stop at a section break.
    for block in blocks:
        l, t, r, b, text, h, _ = chain[-1]
        nl, nt, nr, _, _, nh, _ = block
        gap = nt-b
        overlap = min(r, nr)-max(l, nl)
        alignment = min(abs(l-nl), abs(r-nr), abs(l+r-nl-nr)/2)
        limit = 2.1*h
        if _ends_sentence(text):
            lines = chain[-1][6]
            limit = 1.9*h
            if len(lines) > 1:
                leading = max(after[1]-before[3] for before, after in zip(lines, lines[1:]))
                limit = min(limit, max(.55*h, 1.65*leading))
        if (nt > t and -.15*h <= gap <= limit and .7*h <= nh <= 1.45*h
                and alignment <= 1.4*h and overlap >= .55*min(r-l, nr-nl)):
            chain.append(block)
    return chain


def _line_space(bounds, boxes, width, height, *, search_panel=False):
    """Leave half of the gap to neighboring OCR text for each side of the line."""
    l, t, r, b = bounds
    pad_x = max(5*(b-t), (r-l)*.85)
    pad_y = max(2, (b-t)*.27)
    left, right = (0, width) if search_panel else (max(0, l-pad_x), min(width, r+pad_x))
    top, bottom = max(0, t-pad_y), min(height, b+pad_y)
    for x1, y1, x2, y2 in boxes:
        if y1 < b and y2 > t:
            if x2 <= l:
                left = max(left, (x2+l)/2)
            elif x1 >= r:
                right = min(right, (r+x1)/2)
    for x1, y1, x2, y2 in boxes:
        if x1 < right and x2 > left:
            if y2 <= t:
                top = max(top, (y2+t)/2)
            elif y1 >= b:
                bottom = min(bottom, (b+y1)/2)
        # Diagonal neighbors can fall inside both expanded rectangles.
        if y1 < bottom and y2 > top:
            if x2 <= l:
                left = max(left, (x2+l)/2)
            elif x1 >= r:
                right = min(right, (r+x1)/2)
    return left/width, top/height, right/width, bottom/height


def _panel_line_space(img, bounds, space, background):
    """Extend across clear panel pixels, leaving room before a border or artwork."""
    l, t, r, b = bounds
    x0, y0, x1, y1 = space
    lo, hi = math.ceil(x0*img.width), math.floor(x1*img.width)
    # Several samples down each column distinguish a thin vertical divider from a speck.
    ys = [min(b-1, t+(2*i+1)*(b-t)//18) for i in range(9)]
    rgb = img.load()
    base = _sample_colors(background)[0]
    gutter = max(4, round((b-t)*.17))

    def clear_width(start, stop, step):
        recent = deque([base]*4, maxlen=4)
        for distance, x in enumerate(range(start, stop, step)):
            column = [rgb[x, y] for y in ys]
            color = tuple(sorted(channel)[4] for channel in zip(*column))
            if (max(abs(a-b) for a, b in zip(color, recent[0])) >= 13
                    or max(abs(a-b) for a, b in zip(color, base)) >= 27):
                return max(0, distance-gutter)
            recent.append(color)
        return abs(stop-start)

    return ((l-clear_width(l-1, lo-1, -1))/img.width, y0,
            (r+clear_width(r, hi, 1))/img.width, y1)


def _paragraph_space(lines, boxes, width, height):
    if len(lines) < 2:
        return None
    _, top, _, bottom, _ = lines[-1]
    step = top-lines[-2][1]
    l, r = max(0, min(line[0] for line in lines)), min(width, max(line[2] for line in lines))
    # Use at most one extra row and keep it inside the paragraph's own column.
    pad = min(max(0, step-(bottom-top))/2, (bottom-top)*.2)
    top, bottom = top+step-pad, bottom+step+pad
    if r <= l or bottom > height or any(x1 < r and x2 > l and y1 < bottom and y2 > top
                                       for x1, y1, x2, y2 in boxes):
        return None
    return l/width, top/height, r/width, bottom/height


def _line_patch(img, bounds):
    """Interpolate the background from the strips bordering a source line."""
    l, t, r, b = bounds
    # OCR boxes can end inside the antialiased edges of a glyph.
    margin = min(4, max(1, (b-t)//8))
    l, t, r, b = max(0, l-margin), max(0, t-margin), min(img.width, r+margin), min(img.height, b+margin)
    area = l, t, r, b
    edges = Image.new("RGB", (r-l, 2))
    for row, y in enumerate((max(0, t-1), min(img.height-1, b))):
        edges.paste(img.crop((l, y, r, y+1)), (0, row))
    patch = edges.resize((r-l, b-t), Image.Resampling.BILINEAR, box=(0, .5, r-l, 1.5))
    source = img.crop(area)
    red, green, blue = ImageChops.difference(source, patch).split()
    difference = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    histogram = difference.histogram()
    pixels = 0
    for contrast in range(255, 23, -1):
        pixels += histogram[contrast]
        if pixels >= max(1, (r-l)*(b-t)//12):
            break
    mask = difference.point([255 if value >= contrast else 0 for value in range(256)])
    if not mask.getbbox():
        return area, patch, _sample_colors(source)[1], None
    floor = max(8, contrast//6)
    ink = difference.point([min(255, max(0, (value-floor)*255//(contrast-floor)))
                            for value in range(256)])
    return area, patch, tuple(ImageStat.Stat(source, mask).median), ink

def _worth_translating(text):
    # Skips FPS counters, ammo, button glyphs and text that is already Russian.
    if re.search("[А-Яа-яЁё]", text): return False
    words = re.findall("[A-Za-z]{2,}", text)
    if re.search(r"\d", text) and len(words) < 2:
        return any(len(word) > 3 for word in words)
    return any(len(word) > 2 for word in words)

TR_BATCH_CHARS = 1500

def _tr_many(texts):
    """One request per batch of lines keeps a busy screen below the rate limit."""
    batches, size = [], 0
    for text in texts:
        if not batches or size + len(text) > TR_BATCH_CHARS:
            batches.append([]); size = 0
        batches[-1].append(text); size += len(text) + 1
    result = []
    for batch in batches:
        lines = [line.strip() for line in _tr("\n".join(batch)).split("\n")]
        if len(lines) != len(batch):
            lines = [_tr(text) for text in batch]
        result += lines
    return result

# == Pipeline =================================================================

MAX_BLOCKS = 40
_last_region = None
_hold_slots = threading.BoundedSemaphore(3)


def _prefetch_hold(gen, source):
    future = Future()

    def work():
        with _hold_slots:
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(_tr(source) if gen == _gen else None)
                except Exception as exc:
                    future.set_exception(exc)

    threading.Thread(target=work, daemon=True).start()
    return future

def _active_monitor(point=None):
    """Monitor of the foreground window (a game may hide or lock the cursor)."""
    x, y = point if point is not None else _current_xy()
    if point is None and _IS_WIN:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.windll.user32
        u32.GetForegroundWindow.restype = wintypes.HWND
        rect = wintypes.RECT()
        if u32.GetWindowRect(wintypes.HWND(u32.GetForegroundWindow()), ctypes.byref(rect)):
            x, y = (rect.left+rect.right)//2, (rect.top+rect.bottom)//2
    with mss.MSS() as sct:
        monitors = sct.monitors[1:]
    return next((m for m in monitors if m["left"] <= x < m["left"]+m["width"]
                 and m["top"] <= y < m["top"]+m["height"]), monitors[0])

def _capture_monitor(monitor):
    with mss.MSS() as sct:
        raw = sct.grab(monitor)
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


def _recognize_screen(img):
    if max(img.size) <= 4096:
        return _ocr(img)
    scan = img.copy()
    scan.thumbnail((4096, 4096))
    sx, sy = img.width/scan.width, img.height/scan.height
    return [([(x*sx, y*sy) for x, y in box], text, score) for box, text, score in _ocr(scan)]


def _screen_boxes(rows):
    boxes = []
    for box, text, _ in rows:
        if text.strip():
            x, y, w, h = _rect(box)
            boxes.append((x, y, x+w, y+h))
    return boxes


def _capture_point(monitor, img, point):
    x, y = point
    return ((x-monitor["left"])*img.width/monitor["width"],
            (y-monitor["top"])*img.height/monitor["height"])


def _scan_pad_hold(monitor, point, gen):
    preview = None
    try:
        if gen != _gen: return
        img = _capture_monitor(monitor)
        rows = _recognize_screen(img)
        if gen != _gen: return
        blocks = [b for b in _group_blocks(rows, selection=True) if _worth_translating(b[4])]
        chain = _paragraph_chain(blocks, *_capture_point(monitor, img, point))
        preview = (img, _screen_boxes(rows), chain)
    except Exception as exc:
        _log(f"[pad preview] gen={gen} {exc}")
    if gen == _gen:
        bus.pad_preview.emit(gen, preview)


def _run_screen(monitor, gen, point=None, selection=None, word=False, preview=None, count=1, prefetched=()):
    message = "Текст не найден"
    try:
        if gen != _gen: return
        if preview is not None:
            img, all_boxes, chain = preview
            blocks = chain[:count]
        else:
            time.sleep(0.08)  # let a dismissed popup leave the screen
            if gen != _gen: return
            img = _capture_monitor(monitor)
            ox, oy = monitor["left"], monitor["top"]
            if word:
                x, y = point
                l, t = x-CAPTURE_W//2, y-CAPTURE_H//2
                crop = img.crop((l-ox, t-oy, l-ox+CAPTURE_W, t-oy+CAPTURE_H))
                _run(x, y, gen, (crop, l, t))
                return
            rows = _recognize_screen(img)
            all_boxes = _screen_boxes(rows)
            if selection is not None:
                l, t, r, b = selection
                l, t = _capture_point(monitor, img, (l, t))
                r, b = _capture_point(monitor, img, (r, b))
                selected = []
                for row in rows:
                    x, y, w, h = _rect(row[0])
                    if l <= x+w/2 <= r and t <= y+h/2 <= b:
                        selected.append(row)
                rows = selected
            blocks = [b for b in _group_blocks(rows, selection=point is not None) if _worth_translating(b[4])]
            if point is not None:
                blocks = _point_block(blocks, *_capture_point(monitor, img, point))
            blocks = sorted(blocks, key=lambda b: (b[2]-b[0])*(b[3]-b[1]), reverse=True)[:MAX_BLOCKS]
            blocks.sort(key=lambda b: (b[1], b[0]))
        _log(f"[screen] gen={gen} blocks={len(blocks)}")
        if gen != _gen or not blocks: return
        focused = preview is not None or point is not None
        if prefetched:
            translated = []
            for i, block in enumerate(blocks):
                if gen != _gen: return
                text = prefetched[i].result() if i < len(prefetched) else _tr(block[4])
                translated.append(text)
        elif focused:
            # Keep translations associated with their own paragraph, even if a provider joins lines.
            translated = [_tr(b[4]) for b in blocks if gen == _gen]
        else:
            translated = _tr_many([b[4] for b in blocks])
        if gen != _gen: return
        cards = []
        for (_, _, _, _, source, _, lines), text in zip(blocks, translated):
            if gen != _gen: return
            if not text or text == source:
                continue
            patches = []
            samples = []
            for l, t, r, b, original in lines:
                bounds = (max(0, math.floor(l)), max(0, math.floor(t)),
                          min(img.width, math.ceil(r)), min(img.height, math.ceil(b)))
                left, top, right, bottom = bounds
                if left < right and top < bottom:
                    (pl, pt, pr, pb), patch, fg, ink = _line_patch(img, bounds)
                    space = _line_space(bounds, all_boxes, img.width, img.height, search_panel=focused)
                    if focused:
                        space = _panel_line_space(img, bounds, space, patch)
                    patches.append(((left/img.width, top/img.height, right/img.width, bottom/img.height),
                                    (pl/img.width, pt/img.height, pr/img.width, pb/img.height), patch, fg, space))
                    samples.append((original, ink, bottom-top))
            if patches:
                original, ink, line_height = max(samples, key=lambda sample: len(sample[0]))
                match = typography.match_font(original, ink) if ink is not None else None
                if match:
                    face, pixels = match
                else:
                    face = typography.Face("Segoe UI" if _IS_WIN else "SF Pro Display")
                    pixels = typography.estimate_size(original, line_height, face)
                if source.isupper():
                    text = text.upper()
                overflow = None if focused else _paragraph_space(lines, all_boxes, img.width, img.height)
                cards.append((text, patches, face, pixels/img.height, overflow))
        if cards:
            bus.show_screen.emit(gen, cards)
        else:
            message = "Перевод недоступен"
    except Exception as e:
        message = "Ошибка перевода"
        _log(f"[screen] gen={gen} {e}"); import traceback; _log(traceback.format_exc())
    finally:
        if not word:
            bus.scan_done.emit(gen, message)

def _run_last_area(region, gen):
    _run_region(*region, gen)
    bus.scan_done.emit(gen, "Текст не найден")

def _run(x, y, gen, frame=None):
    try:
        if gen != _gen: return
        if frame is not None:
            img, lft, top = frame
        else:
            lft,top = max(0,x-CAPTURE_W//2), max(0,y-CAPTURE_H//2)
            with mss.MSS() as sct:
                raw = sct.grab({"left":lft,"top":top,"width":CAPTURE_W,"height":CAPTURE_H})
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        cx, cy = x-lft, y-top
        colors = _sample_colors(img.crop((cx-38, cy-18, cx+38, cy+18)))
        img = img.resize((img.width*OCR_SCALE, img.height*OCR_SCALE), Image.LANCZOS)
        img = ImageEnhance.Contrast(img).enhance(2.0)
        img = ImageEnhance.Sharpness(img).enhance(1.5)

        rows = _ocr(img)
        rx,ry = (x-lft)*OCR_SCALE, (y-top)*OCR_SCALE
        found = _hit_word(rows, rx, ry)
        if gen != _gen or not found: return
        clean = re.sub(r"[^\w'\-]","",found).strip()
        if not clean or len(clean) < 2: return
        if _looks_like_self_capture(clean):
            _log(f"[run] {clean!r} matches last shown result - likely re-captured our own popup, dropping")
            return

        result = _tr(clean)
        if gen != _gen: return  # superseded while translating
        _log(f"[run] {clean!r} -> {result!r}")
        bus.show.emit(gen, x, y, result, colors)
    except Exception as e:
        _log(f"[run] {e}"); import traceback; _log(traceback.format_exc())


def _run_region(l, t, w, h, gen, img=None):
    try:
        _log(f"[region] gen={gen} capture rect=({l},{t},{w},{h})")
        if gen != _gen: return
        if img is None:
            time.sleep(0.08)
            with mss.MSS() as sct:
                raw = sct.grab({"left": l, "top": t, "width": w, "height": h})
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        colors = _sample_colors(img)
        if max(img.width, img.height) <= OCR_UPSCALE_MAX_SIDE:
            img = img.resize((img.width*OCR_SCALE, img.height*OCR_SCALE), Image.LANCZOS)
            img = ImageEnhance.Contrast(img).enhance(2.0)
            img = ImageEnhance.Sharpness(img).enhance(1.5)

        rows = _ocr(img)
        if _IS_WIN and not rows and gen == _gen:
            # Retry the very same selection at a smaller scale with a margin.
            from PIL import ImageOps
            retry = img.copy()
            retry.thumbnail((min(1200, max(1, img.width*2//3)), min(800, max(1, img.height*2//3))))
            rows = _ocr(ImageOps.expand(retry, border=20, fill=retry.getpixel((0, 0))))
        text = _group_text(rows)
        _log(f"[region] gen={gen} ocr rows={len(rows)} grouped={text!r}")
        if gen != _gen:
            _log(f"[region] gen={gen} superseded by gen={_gen} after OCR"); return
        if not text.strip():
            return

        flat = re.sub(r"\s*\n\s*", " ", text).strip()
        if _looks_like_self_capture(flat):
            _log(f"[region] gen={gen} {flat!r} matches last shown result - "
                 f"likely re-captured our own popup, dropping")
            return

        result = _tr(flat)
        if gen != _gen:
            _log(f"[region] gen={gen} superseded by gen={_gen} after translate"); return
        _log(f"[region] gen={gen} {flat!r} -> {result!r}")
        bus.show_block.emit(gen, l + w//2, t + h, result, colors)
    except Exception as e:
        _log(f"[region] gen={gen} {e}"); import traceback; _log(traceback.format_exc())


# == Focus ====================================================================

def _grab_focus(hwnd):
    if _IS_WIN:
        import ctypes
        u32 = ctypes.windll.user32
        u32.SetForegroundWindow(hwnd); u32.BringWindowToTop(hwnd)
    elif _IS_MAC:
        import subprocess
        subprocess.Popen(["osascript", "-e",
            'tell app "System Events" to set frontmost of first process whose frontmost is true to false'])

def _mac_accessibility_trusted():
    # pynput's global mouse/keyboard hooks need Accessibility permission on
    # macOS. Without it they silently receive nothing - no error, no crash,
    # just a tray icon that does nothing when clicked/dragged on. Every
    # unsigned/ad-hoc-signed rebuild of this app is a *different* app as far
    # as macOS's permission database is concerned, so a grant made for an
    # older build doesn't carry over to a new one - this is expected to
    # happen again on every future update until the app is properly signed.
    try:
        import ctypes
        lib = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception as e:
        _log(f"[permissions] AXIsProcessTrusted check failed: {e}")
        return True  # fail open - don't nag if we can't even check

# == Icon =====================================================================

def _make_icon(size=64):
    from tools.gen_icon import render_tray as _render_icon
    icon = QIcon()
    for pixels in (16, 20, 24, 32, 48, size):
        buf = io.BytesIO()
        _render_icon(pixels).save(buf, "PNG")
        px = QPixmap()
        px.loadFromData(buf.getvalue())
        icon.addPixmap(px)
    return icon


# == Overlay ==================================================================

OW=320; PAD_H=24; PAD_V=14; ABAR=3; R=12
BW=440; MAX_BH=360  # block (sentence-mode) overlay: wider, taller, word-wrapped
SCREEN_GUTTER = 16  # Logical pixels, including on high-DPI screens.
C_BG = QColor(17, 37, 39, 245)
C_ACCENT = QColor("#77F2C1")
C_TR = QColor("#F6FCFA")

def _sample_colors(img):
    # Median channels resist thin strokes, shadows and isolated highlights.
    from PIL import ImageStat
    sample = img.resize((32, 24), Image.Resampling.NEAREST)
    bg = tuple(ImageStat.Stat(sample).median[:3])

    def linear(channel):
        v = channel / 255
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055)**2.4

    r, g, b = map(linear, bg)
    luminance = .2126*r + .7152*g + .0722*b
    fg = (0, 0, 0) if luminance > .179 else (255, 255, 255)
    accent = tuple(round(.45*a + .55*b) for a, b in zip(bg, fg))
    return bg, fg, accent


def _glow_color(img, bounds):
    # The median favors the surrounding panel even when glyphs are bright.
    l, t, r, b = bounds
    bg, fg, _ = _sample_colors(img.crop((math.floor(l), math.floor(t), math.ceil(r), math.ceil(b))))
    color = QColor(*bg)
    hue = max(0, color.hslHueF())
    saturation = min(.74, color.hslSaturationF()*.88)
    return QColor.fromHslF(hue, saturation, .22 if fg[0] == 0 else .76)


def _with_alpha(color, alpha):
    result = QColor(color)
    result.setAlpha(alpha)
    return result


def _card_colors(colors):
    if colors is None:
        return C_BG, C_TR, C_ACCENT
    return tuple(QColor(*rgb) for rgb in colors)


def _paint_card(painter, w, h, colors):
    background, _, accent = colors
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.TextAntialiasing)
    clip=QPainterPath(); clip.addRoundedRect(0,0,w,h,R,R)
    painter.setClipPath(clip); painter.fillRect(0,0,w,h,background)
    bar=QPainterPath(); bar.addRoundedRect(0,0,ABAR,h,1,1)
    painter.fillPath(bar, accent)
    painter.setClipping(False)

def _inset_screen(bounds):
    x = min(SCREEN_GUTTER, max(0, (bounds.width()-1)//2))
    y = min(SCREEN_GUTTER, max(0, (bounds.height()-1)//2))
    return bounds.adjusted(x, y, -x, -y)


def _fit_screen_rect(rect, area):
    w, h = min(rect.width(), area.width()), min(rect.height(), area.height())
    x = min(max(rect.left(), area.left()), area.right()+1-w)
    y = min(max(rect.top(), area.top()), area.bottom()+1-h)
    return QRect(x, y, w, h)


def _popup_area(sx, sy):
    screen = QApplication.screenAt(QPoint(round(sx), round(sy))) or QApplication.primaryScreen()
    return _inset_screen(screen.availableGeometry())


def _place_near(widget, sx, sy, area):
    w, h = widget.width(), widget.height()
    x, y = round(sx)+22, round(sy)-h-14
    if x+w > area.right()+1:
        x = round(sx)-w-22
    if y < area.top():
        y = round(sy)+20
    widget.move(_fit_screen_rect(QRect(x, y, w, h), area).topLeft())

def _phys_to_logical(px, py):
    """pynput/mss report raw physical pixels on Windows; Qt's HiDPI-scaled
    widget positioning speaks logical pixels. Without this conversion the
    popup lands off by the monitor's scale factor on any non-100% display."""
    if not _IS_WIN:
        return px, py
    for scr in QApplication.screens():
        dpr = scr.devicePixelRatio()
        g = scr.geometry()
        left, top = g.left(), g.top()
        right, bottom = left+g.width()*dpr, top+g.height()*dpr
        if left <= px < right and top <= py < bottom:
            return g.left()+(px-left)/dpr, g.top()+(py-top)/dpr
    scr = QApplication.primaryScreen()
    dpr = scr.devicePixelRatio() if scr else 1.0
    return px/dpr, py/dpr

class Overlay(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|
                            Qt.Tool|Qt.NoDropShadowWindowHint)
        if _IS_WIN:
            self.setWindowFlag(Qt.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.mousePressEvent = lambda _: self.hide()
        self._colors = _card_colors(None)
        self._timer = QTimer(self); self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self._text = ""; self._font = QFont("Segoe UI",20,QFont.Bold)
        self._content = QRect()
        self._excluded = False

    def present(self, gen, sx, sy, word, colors=None):
        if gen != _gen: return
        self._colors = _card_colors(colors)
        _log(f"[overlay] present() applying word={word!r}")
        sx, sy = _phys_to_logical(sx, sy)
        self._text = word
        fname = "Segoe UI" if _IS_WIN else "SF Pro Display"
        area = _popup_area(sx, sy)
        max_w = min(OW, area.width())
        pad_h = min(PAD_H, max(0, (max_w-ABAR-7)//2))
        pad_v = min(PAD_V, max(0, (area.height()-1)//3))
        max_tw = max(1, max_w-pad_h*2-ABAR-6)
        for sz in range(23,10,-1):
            f = QFont(fname, sz, QFont.DemiBold)
            fm = QFontMetrics(f)
            if sz == 11 or (fm.horizontalAdvance(word) <= max_tw and fm.height()+2*pad_v <= area.height()):
                self._font = f; break
        w = min(fm.horizontalAdvance(word)+pad_h*2+ABAR+6, max_w)
        h = min(fm.height()+pad_v*2, area.height())
        self._content = QRect(ABAR+pad_h, 0, max(1, w-ABAR-2*pad_h), h)
        self.setFixedSize(w, h)
        _place_near(self, sx, sy, area)
        if gen != _gen: return
        self.show()
        if _IS_MAC: self.raise_()
        # Applied post-show, on the same, now-final native window handle a
        # RegionSelector protects itself with - applying it pre-show risks
        # Qt swapping in a different underlying HWND on first show(), which
        # would silently drop the affinity set on the earlier, throwaway one.
        if not self._excluded:
            _exclude_from_capture(self); self._excluded = True
        if _IS_MAC:
            try: _grab_focus(int(self.winId()))
            except Exception as exc: _log(f"[focus] {exc}")
        self.update(); self._timer.start(HIDE_MS)

    def paintEvent(self,_):
        p=QPainter(self)
        W,H=self.width(),self.height()
        _paint_card(p,W,H,self._colors)
        p.setFont(self._font); p.setPen(self._colors[1])
        shown = QFontMetrics(self._font).elidedText(self._text, Qt.ElideRight, self._content.width())
        p.drawText(self._content, Qt.AlignLeft|Qt.AlignVCenter|Qt.TextSingleLine, shown)

# == Block overlay (sentence / region-translate mode) ========================

class BlockOverlay(Overlay):
    """Draw directly on the same surface as the card, including wrapped text."""
    _flags = Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap

    def present(self, gen, sx, sy, text, colors=None):
        if gen != _gen: return
        self._colors = _card_colors(colors)
        self._text = text
        sx, sy = _phys_to_logical(sx, sy)
        area = _popup_area(sx, sy)
        w, max_h = min(BW, area.width()), min(MAX_BH, area.height())
        pad_h = min(PAD_H, max(0, (w-ABAR-7)//2))
        pad_v = min(PAD_V, max(0, (max_h-1)//3))
        width = max(1, w-2*pad_h-ABAR-6)
        fname = "Segoe UI" if _IS_WIN else "SF Pro Display"
        for size in range(15, 8, -1):
            font = QFont(fname, size, QFont.Medium)
            bounds = QFontMetrics(font).boundingRect(QRect(0, 0, width, 100000), int(self._flags), text)
            if bounds.height()+2*pad_v <= max_h or size == 9:
                break
        self._font = font
        self.setFixedSize(w, min(max_h, bounds.height()+2*pad_v))
        self._content = QRect(ABAR+pad_h, pad_v, width, self.height()-2*pad_v)
        _place_near(self, sx, sy, area)
        if gen != _gen: return
        self.show()
        if _IS_MAC: self.raise_()
        _exclude_from_capture(self)
        self.update()
        self._timer.start(HIDE_MS)

    def paintEvent(self, _):
        painter = QPainter(self)
        _paint_card(painter, self.width(), self.height(), self._colors)
        painter.setFont(self._font)
        painter.setPen(self._colors[1])
        painter.drawText(self._content, int(self._flags), self._text)


class ResultPresenter(QObject):
    """Own at most one single-use popup. All slots run on the GUI thread."""
    def __init__(self, signals):
        super().__init__()
        self.popup = None
        signals.hide_now.connect(self.clear)
        signals.show.connect(self.word)
        signals.show_block.connect(self.block)

    def clear(self):
        if self.popup is not None:
            previous, self.popup = self.popup, None
            previous.hide()
            previous.deleteLater()

    def word(self, gen, x, y, text, colors):
        self._show(Overlay, gen, x, y, text, colors)

    def block(self, gen, x, y, text, colors):
        self._show(BlockOverlay, gen, x, y, text, colors)

    def _show(self, kind, gen, x, y, text, colors):
        global _last_result_text
        if gen != _gen:
            return
        self.clear()
        self.popup = kind()
        self.popup.present(gen, x, y, text, colors)
        if gen != _gen:
            self.clear()
            return
        _last_result_text = text


# == Whole-screen translation (controller mode) ===============================

SCREEN_MS = 30000
HOLD_PULSE_S = .24
HOLD_SCAN_S = .22
GLOW_FILL_S = .38
GLOW_DWELL_S = 1.10
PAD_DISMISS_GUARD_S = .10

class ScreenOverlay(QWidget):
    """Click-through layer with every translation drawn over its source text."""

    def __init__(self, signals, presenter):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|
                            Qt.Tool|Qt.NoDropShadowWindowHint|
                            Qt.WindowDoesNotAcceptFocus|Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._presenter = presenter
        self._cards = []; self._pending = None
        self._timer = QTimer(self); self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.clear)
        self._track = QTimer(self)
        self._track.setInterval(16)
        self._track.timeout.connect(self._track_pointer)
        self._activity = QTimer(self)
        self._activity.setInterval(32)
        self._activity.timeout.connect(self._track_activity)
        self._prefetched = []
        self._working_glow = []
        self._glow_colors = []
        self._consumed_xinput = set()
        self._pad_dismiss_until = 0.0
        self._selection = None
        self._outline = QRect()
        self._pulse = None
        self._preview = None
        self._preview_phase = "idle"
        self._after_release = None
        self._glow_started = None
        self._glow_finished = None
        self._glow_index = 0
        self._glow = []
        signals.pad.connect(self.action)
        signals.pad_select.connect(self.select)
        signals.mouse_hold.connect(self.mouse_hold)
        signals.pad_preview.connect(self._preview_ready)
        signals.hide_now.connect(self.clear)
        signals.show_block.connect(self._popup_shown)
        signals.show_screen.connect(self.present)
        signals.scan_done.connect(self.finish)

    def clear(self):
        self._timer.stop()
        self._track.stop()
        self._activity.stop()
        for future in self._prefetched:
            future.cancel()
        self._prefetched = []
        self._working_glow = []
        self._glow_colors = []
        self._selection = None
        self._outline = QRect()
        self._pulse = None
        self._preview = None
        self._preview_phase = "idle"
        self._after_release = None
        self._glow_started = None
        self._glow_finished = None
        self._glow_index = 0
        self._glow = []
        self._pending = None
        self._cards = []
        self.hide()

    def _popup_shown(self, gen, *_):
        # A bound method, not a lambda: a lambda would run on the worker thread.
        if gen == _gen:
            self.clear()

    def action(self, kind):
        if _tray_ref and not _tray_ref.enabled: return
        popup = self._presenter.popup
        busy = self.isVisible() or (popup is not None and popup.isVisible())
        gen = _next_gen()
        bus.hide_now.emit()
        bus.sel_cancel.emit()
        if busy: return
        try:
            monitor = _active_monitor()
        except Exception as exc:
            _log(f"[screen] monitor lookup failed: {exc}"); return
        self._place_on_monitor(monitor)
        self._pending = gen
        self._notice("Перевожу…", SCREEN_MS)
        if kind == "area" and _last_region:
            target, args = _run_last_area, (_last_region, gen)
        else:
            target, args = _run_screen, (monitor, gen)
        threading.Thread(target=target, args=args, daemon=True).start()

    def _place_on_monitor(self, monitor):
        lx, ly = _phys_to_logical(monitor["left"]+1, monitor["top"]+1)
        screen = QApplication.screenAt(QPoint(int(lx), int(ly))) or QApplication.primaryScreen()
        self.setGeometry(screen.geometry())

    def _dismiss_translation(self):
        popup = self._presenter.popup
        if (self._selection is None and
                (self._pending is not None or self.isVisible() or (popup is not None and popup.isVisible()))):
            self._pad_dismiss_until = time.monotonic()+PAD_DISMISS_GUARD_S
            _cancel_selection()
            return True
        return False

    def select(self, event, source):
        if event == "dismiss":
            self._dismiss_translation()
            return
        if event == "xinput_end":
            self._consumed_xinput.discard(source)
            return
        if event == "xinput_press":
            if self._dismiss_translation() or time.monotonic() < self._pad_dismiss_until:
                self._consumed_xinput.add(source)
            return
        if event in ("xinput_screen", "xinput_area"):
            if source not in self._consumed_xinput and time.monotonic() >= self._pad_dismiss_until:
                self.action(event.removeprefix("xinput_"))
            return
        if event == "press":
            if self._selection or (_tray_ref and not _tray_ref.enabled):
                return
            # Steam Input can surface the same physical press through HID and XInput.
            if self._dismiss_translation() or time.monotonic() < self._pad_dismiss_until:
                return
            _cancel_selection()
            self._begin_selection(source, _gen, _current_xy())
            return
        if not self._selection or self._selection[0] != source:
            return
        _, gen, started, point, monitor = self._selection
        area = None if source == "mouse" else self._drag_bounds()
        word = source != "mouse" and area is None and time.monotonic()-started < controllers.HOLD_S
        is_hold = area is None and not word
        preview, loading = self._preview, self._preview_phase == "loading"
        count = max(1, len(self._glow))
        glow, prefetched = [], ()
        if is_hold and event == "release" and gen == _gen:
            glow = self._glow
            prefetched, self._prefetched = tuple(self._prefetched[:count]), self._prefetched[count:]
        self.clear()
        if event != "release" or gen != _gen:
            return
        if not word:
            self._pending = gen
        if glow:
            self._show_working_glow(glow)
        if is_hold and loading:
            self._after_release = (gen, point, monitor)
            return
        self._release_scan(monitor, gen, point, area, word, preview if is_hold else None, count, prefetched)

    def _begin_selection(self, source, gen, point):
        try:
            monitor = _active_monitor(point)
        except Exception as exc:
            _log(f"[hold] monitor lookup failed: {exc}"); return
        self._place_on_monitor(monitor)
        self._selection = (source, gen, time.monotonic(), point, monitor)
        self._track.start()

    def mouse_hold(self, event, gen, x, y):
        if gen != _gen:
            return
        if event == "press":
            self._begin_selection("mouse", gen, (x, y))
        elif self._selection and self._selection[0] == "mouse":
            self.select(event, "mouse")

    @staticmethod
    def _release_scan(monitor, gen, point, area=None, word=False, preview=None, count=1, prefetched=()):
        options = {"preview": preview, "count": count} if preview is not None else {}
        if prefetched:
            options["prefetched"] = prefetched
        threading.Thread(target=_run_screen,
                         args=(monitor, gen, point if area is None else None, area, word),
                         kwargs=options,
                         daemon=True).start()

    def _preview_ready(self, gen, preview):
        if gen != _gen:
            return
        if self._after_release and self._after_release[0] == gen:
            _, point, monitor = self._after_release
            self._after_release = None
            # The hold was released before the first glow, so use the anchor only.
            if preview is not None and preview[2]:
                img, _, chain = preview
                l, t, r, b, *_ = chain[0]
                rect = self._line_rect((l/img.width, t/img.height, r/img.width, b/img.height))
                self._show_working_glow([(rect, 1, QPointF(rect.center()), _glow_color(img, (l, t, r, b)))])
            self._release_scan(monitor, gen, point, preview=preview)
        elif self._selection and self._selection[1] == gen:
            self._preview = preview
            self._preview_phase = "ready"
            self._track_pointer()

    def _drag_bounds(self):
        _, _, _, (ax, ay), monitor = self._selection
        x, y = _current_xy()
        x = min(max(x, monitor["left"]), monitor["left"]+monitor["width"]-1)
        y = min(max(y, monitor["top"]), monitor["top"]+monitor["height"]-1)
        if abs(ax-x) >= 8 and abs(ay-y) >= 8:
            return min(ax, x), min(ay, y), max(ax, x), max(ay, y)
        return None

    def _track_pointer(self):
        if not self._selection:
            return
        source, gen, started, (ax, ay), monitor = self._selection
        now = time.monotonic()
        elapsed = now-started
        if gen != _gen or elapsed > 90:
            self.clear()
            return
        area = None if source == "mouse" else self._drag_bounds()
        x, y = monitor["left"], monitor["top"]
        w, h = monitor["width"], monitor["height"]
        anchor = QPointF((ax-x)*self.width()/w, (ay-y)*self.height()/h)
        self._outline = QRect()
        if area is not None:
            l, t, r, b = area
            self._outline = self._line_rect(((l-x)/w, (t-y)/h, (r-x)/w, (b-y)/h))
        elif self._preview_phase == "idle" and elapsed >= HOLD_SCAN_S:
            self._preview_phase = "loading"
            threading.Thread(target=_scan_pad_hold, args=(monitor, (ax, ay), gen), daemon=True).start()
        self._glow = []
        if area is not None:
            self._glow_started = None
            self._glow_finished = None
            self._glow_index = 0
        elif elapsed >= controllers.HOLD_S and self._preview is not None:
            self._track_glow(now, anchor, gen)
        progress = (elapsed-controllers.HOLD_S)/HOLD_PULSE_S
        self._pulse = None
        if 0 <= progress < 1 and not self._glow:
            self._pulse = (anchor, progress)
        if area is None and self._pulse is None and not self._glow:
            self.hide()
            return
        if not self.isVisible():
            self.show()
            _exclude_from_capture(self)
        self.update()

    def _track_glow(self, now, anchor, gen):
        img, _, chain = self._preview
        if not chain:
            return
        if self._glow_started is None:
            self._glow_started = now
        if (self._glow_finished is not None and now-self._glow_finished >= GLOW_DWELL_S
                and self._glow_index+1 < len(chain)):
            self._glow_index += 1
            self._glow_started, self._glow_finished = now, None
        progress = min(1, (now-self._glow_started)/GLOW_FILL_S)
        if progress >= 1 and self._glow_finished is None:
            self._glow_finished = now
        for i, (l, t, r, b, *_) in enumerate(chain[:self._glow_index+1]):
            rect = self._line_rect((l/img.width, t/img.height, r/img.width, b/img.height))
            if i == len(self._glow_colors):
                self._glow_colors.append(_glow_color(img, (l, t, r, b)))
            self._glow.append((rect, 1 if i < self._glow_index else progress, anchor, self._glow_colors[i]))
        if len(self._prefetched) < len(self._glow):
            source = chain[len(self._prefetched)][4]
            self._prefetched.append(_prefetch_hold(gen, source))

    def _track_activity(self):
        if self._pending != _gen:
            self.clear()
        else:
            self.update()

    def _show_working_glow(self, glow):
        self._working_glow = glow
        self.show()
        _exclude_from_capture(self)
        self._activity.start()
        self.update()

    def _notice(self, text, duration):
        font = self._font(20)
        metrics = QFontMetrics(font)
        w, h = metrics.horizontalAdvance(text)+2*PAD_H, metrics.height()+2*PAD_V
        rect = _fit_screen_rect(QRect((self.width()-w)//2, self.height()-h-48, w, h),
                                _inset_screen(self.rect()))
        text = metrics.elidedText(text, Qt.ElideRight, max(1, rect.width()-8))
        self._display([(rect, font, text, _card_colors(None), None, None, None)], duration)

    @staticmethod
    def _font(pixels):
        font = QFont("Segoe UI" if _IS_WIN else "SF Pro Display")
        font.setPixelSize(pixels)
        return font

    def _display(self, cards, duration):
        self._activity.stop()
        self._working_glow = []
        self._cards = cards
        self.show()
        if _IS_MAC: self.raise_()
        _exclude_from_capture(self)
        self.update()
        self._timer.start(duration)

    def finish(self, gen, message):
        # Still pending means the scan ended without anything to show.
        if gen == _gen and self._pending == gen:
            self._pending = None
            self._notice(message, 1500)

    def present(self, gen, items):
        if gen != _gen: return
        self._pending = None
        self._display(self._layout(items), SCREEN_MS)

    def _line_rect(self, bounds):
        l, t, r, b = bounds
        x, y = round(l*self.width()), round(t*self.height())
        return QRect(x, y, max(1, round(r*self.width())-x), max(1, round(b*self.height())-y))

    @staticmethod
    def _text_rooms(rect, room, align):
        natural = rect.adjusted(0, room.top()-rect.top(), 0, room.bottom()-rect.bottom())
        before = rect.left()-room.left() if align else 0
        after = room.right()-rect.right() if align < 2 else 0
        if align == 1:
            before = after = min(before, after)
        return natural, natural.adjusted(-before, 0, after, 0)

    def _layout(self, items):
        cards = []
        safe = _inset_screen(self.rect())
        for text, patches, face, size_ratio, overflow in items:
            rects = [self._line_rect(bounds) for bounds, _, _, _, _ in patches]
            footprint = rects[0]
            for rect in rects[1:]:
                footprint = footprint.united(rect)
            offset = _fit_screen_rect(footprint, safe).topLeft()-footprint.topLeft()
            rects = [rect.translated(offset) for rect in rects]
            anchors = ([rect.left() for rect in rects], [rect.center().x() for rect in rects],
                       [rect.right() for rect in rects])
            spread = [max(values)-min(values) for values in anchors]
            # Small OCR shifts in a flush-left paragraph are weaker evidence than
            # the shared left margin. Near-equal line widths can make the centers tie.
            tolerance = .15*min(rect.height() for rect in rects)
            align = 0 if spread[0] <= min(spread)+tolerance else spread.index(min(spread))
            room_anchors = [QRect(rect) for rect in rects]
            if align == 0 and spread[0] <= tolerance:
                left = max(anchors[0])
                for rect in room_anchors:
                    if rect.right() >= left:
                        rect.setLeft(left)
            rooms = [self._text_rooms(rect, self._line_rect(patch[4]).translated(offset), align)
                     for rect, patch in zip(room_anchors, patches)]
            natural, expanded = zip(*((r.intersected(safe), e.intersected(safe)) for r, e in rooms))
            text = " ".join(text.split())
            size = max(1, round(size_ratio*self.height()))
            extra = self._line_rect(overflow).translated(offset) if overflow is not None else None
            if extra is not None and not safe.contains(extra):
                extra = None
            fit = self._fit_inline(text, face, size, natural, expanded, extra)
            if fit is None:
                continue
            font, lines, rooms = fit
            for rect, room, line, (_, area, patch, fg, _) in zip(rects, rooms, lines, patches):
                image = QImage(patch.tobytes(), patch.width, patch.height,
                               patch.width*3, QImage.Format_RGB888).copy()
                cards.append((rect, font, line, (QColor(*fg), align), image, self._line_rect(area), room))
            if len(lines) > len(rects) and lines[-1]:
                cards.append((extra, font, lines[-1], (QColor(*patches[-1][3]), align), None, None, extra))
        return cards

    @staticmethod
    def _fit_inline(text, face, size, natural, expanded, extra):
        font = face.font(size)
        for rooms in (natural, expanded):
            lines = typography.wrap_lines(text, font, rooms)
            if lines is not None:
                return font, lines, rooms
        for width in (94, 87):
            font.setStretch(width)
            lines = typography.wrap_lines(text, font, expanded)
            if lines is not None:
                return font, lines, expanded
        rooms = expanded + (extra,) if extra is not None else expanded
        for pixels in range(size, 0, -1):
            font = face.font(pixels)
            for width in (0, 87):
                font.setStretch(width)
                lines = typography.wrap_lines(text, font, rooms)
                if lines is not None:
                    return font, lines, rooms
        return None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        if not self._outline.isNull():
            p.setBrush(QColor(32, 184, 173, 36))
            p.setPen(QPen(C_ACCENT, 2))
            p.drawRect(self._outline)
        if self._pulse is not None:
            anchor, progress = self._pulse
            radius = 6+16*(1-(1-progress)**2)
            ring = QColor(C_ACCENT)
            ring.setAlpha(round(230*(1-progress)**2))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(ring, 2))
            p.drawEllipse(anchor, radius, radius)
        for i, (rect, progress, anchor, color) in enumerate(self._glow):
            self._paint_paragraph_glow(p, rect, progress, anchor, color)
            if i < len(self._prefetched) and not self._prefetched[i].done():
                self._paint_activity(p, rect, color)
        for rect, _, anchor, color in self._working_glow:
            self._paint_paragraph_glow(p, rect, 1, anchor, color)
            self._paint_activity(p, rect, color)
        # Paint the expanded background patches first so their edges cannot cover new text.
        for _, _, _, _, image, area, _ in self._cards:
            if image is not None:
                p.drawImage(area, image)
        for rect, font, text, colors, _, _, room in self._cards:
            p.setFont(font)
            if room is None:
                background, foreground, _ = colors
                p.setPen(Qt.NoPen); p.setBrush(background)
                p.drawRoundedRect(rect, 6, 6)
                p.setPen(foreground)
                p.drawText(rect, Qt.AlignCenter, text)
            else:
                p.save()
                p.setClipRect(room)
                foreground, align = colors
                p.setPen(foreground)
                ink = QFontMetricsF(font).tightBoundingRect(text)
                x = room.left()+(room.width()-ink.width())*align/2
                y = rect.top()+(rect.height()-ink.height())/2
                y = min(max(y, room.top()), room.top()+room.height()-ink.height())
                p.drawText(QPointF(x-ink.left(), y-ink.top()), text)
                p.restore()

    @staticmethod
    def _paint_activity(painter, rect, color):
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect.adjusted(-6, -5, 6, 5)), 7, 7)
        period = max(1, path.length()/2.2)
        pen = QPen(_with_alpha(color, 235), 2.2)
        pen.setDashPattern([period*.18, period*.82])
        pen.setDashOffset(-period*((time.monotonic()/1.15) % 1))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(pen)
        painter.drawPath(path)

    @staticmethod
    def _paint_paragraph_glow(painter, rect, progress, anchor, color):
        bounds = QRectF(rect.adjusted(-4, -3, 4, 3))
        frame = QPainterPath()
        frame.addRoundedRect(bounds, 5, 5)
        painter.save()
        if progress < 1:
            cx = min(max(anchor.x(), bounds.left()), bounds.right())
            cy = min(max(anchor.y(), bounds.top()), bounds.bottom())
            center = QPointF(cx, cy)
            dx = max(cx-bounds.left(), bounds.right()-cx)
            dy = max(cy-bounds.top(), bounds.bottom()-cy)
            radius = 6+(math.hypot(dx, dy)+12)*progress*(2-progress)
            gradient = QRadialGradient(center, radius)
            gradient.setColorAt(0, _with_alpha(color, 48))
            gradient.setColorAt(.68, _with_alpha(color, 32))
            gradient.setColorAt(.88, _with_alpha(color, 94))
            gradient.setColorAt(1, _with_alpha(color, 0))
            painter.fillPath(frame, gradient)
            reveal = QPainterPath()
            reveal.addEllipse(center, radius*.88, radius*.88)
            painter.setClipPath(reveal, Qt.IntersectClip)
        else:
            painter.fillPath(frame, _with_alpha(color, 38))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(_with_alpha(color, 48), 5))
        painter.drawPath(frame)
        painter.setPen(QPen(_with_alpha(color, 185), 1.3))
        painter.drawPath(frame)
        painter.restore()

# == Region selector ==========================================================

def _exclude_from_capture(widget):
    # This overlay sits directly on top of the exact area we're about to
    # screenshot for OCR - hide()-then-grab() has a real, measured intermittent
    # race where mss can still see this window's last-composited frame for a
    # variable, non-monotonic delay (confirmed empirically: capturing 15ms-
    # 200ms after hide() still occasionally returned the pre-hide frame).
    # WDA_EXCLUDEFROMCAPTURE makes Windows omit this window from every screen
    # capture unconditionally, regardless of hide/show timing - eliminates the
    # race outright instead of guessing at a delay. (Windows 10 2004+; no
    # macOS equivalent without PyObjC, so macOS relies on the settle delay in
    # _run_region instead.)
    if _IS_WIN:
        import ctypes
        try:
            ok = ctypes.windll.user32.SetWindowDisplayAffinity(int(widget.winId()), 0x11)
            if not ok:
                _log(f"[capture] SetWindowDisplayAffinity({widget.__class__.__name__}) "
                     f"returned failure - this window is NOT protected from capture")
        except Exception as e:
            _log(f"[capture] SetWindowDisplayAffinity failed: {e}")

class RegionSelector(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|
                            Qt.Tool|Qt.NoDropShadowWindowHint|Qt.WindowDoesNotAcceptFocus)
        self.setWindowFlag(Qt.WindowTransparentForInput)
        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.setInterval(90000)
        self._watchdog.timeout.connect(self._expire)
        self._frame_gen = None
        if _IS_WIN:
            self.setWindowFlag(Qt.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._raw_a = (0,0); self._raw_b = (0,0); self._geo = None
        self._excluded = False

    _frame = None

    def _expire(self):
        # The hook suppresses button-down. Polling OS button state can therefore
        # report "up" during a valid drag. Only recover after prolonged inactivity.
        global _middle_owned
        if self._frame_gen == _gen and _armed:
            _middle_owned = False
            _cancel_selection()
            self.cancel()

    def cancel(self):
        self._watchdog.stop()
        self.hide()
        self._frame = None
        self._frame_gen = None
        self._background = QPixmap()

    def freeze(self, gen, x, y):
        self.cancel()
        if gen != _gen: return
        try:
            import ctypes
            ctypes.windll.dwmapi.DwmFlush()
            with mss.MSS() as grabber:
                monitor = next(m for m in grabber.monitors[1:]
                               if m["left"] <= x < m["left"] + m["width"]
                               and m["top"] <= y < m["top"] + m["height"])
                raw = grabber.grab(monitor)
                self._origin = monitor["left"], monitor["top"]
                self._frame = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            if gen == _gen:
                self._frame_gen = gen
                self._watchdog.start()
            else:
                self.cancel()
        except Exception as exc:
            self.cancel()
            _log(f"[freeze] {exc}")

    def crop(self, l, t, w, h):
        ox, oy = self._origin
        frame, self._frame = self._frame, None
        return frame.crop((l-ox, t-oy, l-ox+w, t-oy+h))

    def word(self, gen, x, y):
        if gen != _gen or self._frame_gen != gen or self._frame is None:
            self.cancel()
            return
        self._watchdog.stop()
        self.hide()
        self._background = QPixmap()
        l, t = x-CAPTURE_W//2, y-CAPTURE_H//2
        img = self.crop(l, t, CAPTURE_W, CAPTURE_H)
        threading.Thread(target=_run, args=(x, y, gen, (img, l, t)), daemon=True).start()

    def begin(self, x, y):
        if _IS_WIN and (self._frame is None or self._frame_gen != _gen): return
        self._raw_a = self._raw_b = (x, y)
        lx, ly = _phys_to_logical(x, y)
        scr = QApplication.screenAt(QPoint(int(lx),int(ly))) or QApplication.primaryScreen()
        self._geo = scr.geometry()
        if _IS_WIN:
            from PySide6.QtGui import QImage
            width, height = self._frame.size
            rgb = self._frame.tobytes()
            image = QImage(rgb, width, height, width * 3, QImage.Format_RGB888)
            self._background = QPixmap.fromImage(image)
        self.setGeometry(self._geo)
        self.show()
        self.update()
        if not self._excluded:
            _exclude_from_capture(self); self._excluded = True

    def move_to(self, x, y):
        # Repaint only the changed strip, not the whole (often 4K) virtual screen -
        # keeps the drag feeling instant instead of redoing full-screen alpha compositing
        # on every mouse-move event.
        if self._geo is None: return
        if _IS_WIN and self._frame is not None:
            self._watchdog.start()
        dirty = self._local_rect().adjusted(-12,-12,12,12)
        self._raw_b = (x, y)
        dirty = dirty.united(self._local_rect().adjusted(-12,-12,12,12))
        self.update(dirty)

    def _local(self, x, y):
        lx, ly = _phys_to_logical(x, y)
        return QPoint(int(lx-self._geo.left()), int(ly-self._geo.top()))

    def _local_rect(self):
        return QRect(self._local(*self._raw_a), self._local(*self._raw_b)).normalized()

    def capture_rect(self):
        (ax,ay),(bx,by) = self._raw_a, self._raw_b
        l,t = min(ax,bx), min(ay,by)
        return int(l), int(t), int(abs(bx-ax)), int(abs(by-ay))

    def paintEvent(self,_):
        if self._geo is None: return
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        if _IS_WIN:
            p.drawPixmap(self.rect(), self._background)
            if self._raw_a == self._raw_b: return
        p.fillRect(self.rect(), QColor(6,8,16,90))
        r = self._local_rect()
        if r.width() < 1 or r.height() < 1: return
        rr = R+3
        clear = QPainterPath(); clear.addRoundedRect(r, rr, rr)
        p.save()
        if _IS_WIN:
            p.setClipPath(clear)
            p.drawPixmap(self.rect(), self._background)
        else:
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillPath(clear, Qt.transparent)
        p.restore()

        p.setPen(QPen(QColor("#112527"), 4))
        p.drawPath(clear)
        p.setPen(QPen(C_ACCENT, 2))
        p.drawPath(clear)

    def finish(self, gen, x, y):
        # A bound QObject method (unlike a plain function) gets its Qt signal
        # connection auto-queued onto this widget's own thread - without that,
        # hide()/paint state here would be touched from the pynput listener
        # thread and the dimmed frame could get stuck on screen forever.
        global _last_region
        self._watchdog.stop()
        self.hide()
        self._background = QPixmap()
        if gen != _gen or (_IS_WIN and (self._frame is None or self._frame_gen != gen)):
            self.cancel()
            return
        self._raw_b = (x, y)
        l, t, w, h = self.capture_rect()
        if w < 8 or h < 8:
            self.cancel()
            return
        img = None
        if _IS_WIN:
            ox, oy = self._origin
            right = min(l+w, ox+self._frame.width)
            bottom = min(t+h, oy+self._frame.height)
            l, t = max(l, ox), max(t, oy)
            w, h = right-l, bottom-t
            img = self.crop(l, t, w, h)
        _last_region = (l, t, w, h)
        threading.Thread(target=_run_region, args=(l, t, w, h, gen, img), daemon=True).start()

# == Autostart ================================================================

def _autostart_args():
    if getattr(sys,"frozen",False): return [str(Path(sys.executable))]
    return [sys.executable, str(Path(__file__).resolve())]

def _autostart_set(enable: bool):
    if _IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run",
                    0, winreg.KEY_SET_VALUE) as k:
                if enable:
                    value = " ".join(f'"{p}"' for p in _autostart_args())
                    winreg.SetValueEx(k,APP_NAME,0,winreg.REG_SZ,value)
                else:
                    try: winreg.DeleteValue(k,APP_NAME)
                    except FileNotFoundError: pass
        except Exception as e: _log(f"[autostart] {e}")
    elif _IS_MAC:
        plist = Path.home()/"Library"/"LaunchAgents"/"com.overlex.app.plist"
        if enable:
            args = "".join(f"<string>{p}</string>" for p in _autostart_args())
            plist.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.overlex.app</string>
  <key>ProgramArguments</key><array>{args}</array>
  <key>RunAtLoad</key><true/>
</dict></plist>""")
        else:
            plist.unlink(missing_ok=True)

def _autostart_get():
    if _IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                winreg.QueryValueEx(k,APP_NAME); return True
        except: return False
    elif _IS_MAC:
        return (Path.home()/"Library"/"LaunchAgents"/"com.overlex.app.plist").exists()
    return False

# == Tray =====================================================================

def _controller_button_icon(button):
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(2, 2)
        painter.setPen(QPen(QColor("#587672"), 1.25))
        painter.setBrush(QColor("#15282A"))
        painter.drawRoundedRect(QRectF(2, 4, 28, 24), 8, 8)
        painter.setPen(Qt.NoPen)
        for label, x, y in (("L4", 6, 8), ("L5", 6, 17), ("R4", 18, 8), ("R5", 18, 17)):
            painter.setBrush(C_ACCENT if label == button else QColor("#5B7776"))
            painter.drawRoundedRect(QRectF(x, y, 8, 6), 2.15, 2.15)
        if button is None:
            painter.setPen(QPen(QColor("#F4CC7B"), 2.2, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(QPointF(5, 26), QPointF(27, 6))
    return QIcon(pixmap)


def _update_badge(icon):
    badged = QIcon()
    for size in (16, 24, 32, 64):
        pixmap = icon.pixmap(size, size)
        edge = pixmap.width()/pixmap.devicePixelRatio()
        with QPainter(pixmap) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            center = QPointF(edge*.75, edge*.75)
            painter.setPen(QPen(QColor("#142133"), edge*.06))
            painter.setBrush(QColor("#FFC567"))
            painter.drawEllipse(center, edge*.21, edge*.21)
            painter.drawLine(QPointF(edge*.75, edge*.86), QPointF(edge*.75, edge*.65))
            painter.drawLine(QPointF(edge*.65, edge*.75), QPointF(edge*.75, edge*.65))
            painter.drawLine(QPointF(edge*.75, edge*.65), QPointF(edge*.85, edge*.75))
        badged.addPixmap(pixmap)
    return badged


class Tray(QSystemTrayIcon):
    def __init__(self, icon, app):
        super().__init__(icon); self._app=app; self._enabled=True
        hint = ("Option+Click a word to translate it - hold and drag to translate a whole sentence"
                if _IS_MAC else
                "Ctrl+Middle Click a word to translate it - hold and drag to translate a whole sentence")
        self.setToolTip(f"OverLex — {hint}")
        self._menu = QMenu()

        self._a_on = QAction("Active"); self._a_on.setCheckable(True)
        self._set_action_icon(self._a_on, QStyle.SP_MediaPlay)
        self._a_on.setChecked(True); self._a_on.triggered.connect(self._toggle)
        self._menu.addAction(self._a_on); self._menu.addSeparator()

        self._a_auto = QAction("Launch at login"); self._a_auto.setCheckable(True)
        self._set_action_icon(self._a_auto, QStyle.SP_ComputerIcon)
        self._a_auto.setChecked(_autostart_get())
        self._a_auto.triggered.connect(lambda c: _autostart_set(c))
        self._menu.addAction(self._a_auto); self._menu.addSeparator()

        if _IS_WIN:
            self._setup_controller()
        if getattr(sys, "frozen", False):
            self._setup_updates()
        self._a_quit = QAction("Quit")
        self._set_action_icon(self._a_quit, QStyle.SP_DialogCloseButton)
        self._a_quit.triggered.connect(self._do_quit)
        self._menu.addAction(self._a_quit)

        self.setContextMenu(self._menu); self.show()

    def notify(self, title, message, duration=10000):
        self.showMessage(title, message, self.icon(), duration)

    def _set_action_icon(self, action, symbol):
        action.setIcon(self._menu.style().standardIcon(symbol))
        action.setIconVisibleInMenu(True)

    def _setup_controller(self):
        from PySide6.QtGui import QActionGroup
        self._pad_menu = self._menu.addMenu("Steam Controller button")
        self._pad_menu.setIcon(_controller_button_icon(_settings["pad_button"]))
        self._pad_group = QActionGroup(self._pad_menu)
        for label, name in [(n, n) for n in controllers.BUTTONS] + [("Off (native shortcuts)", None)]:
            action = self._pad_menu.addAction(_controller_button_icon(name), label)
            action.setIconVisibleInMenu(True)
            action.setCheckable(True)
            action.setChecked(_settings["pad_button"] == name)
            action.triggered.connect(lambda _=False, n=name: self._change_pad_button(n))
            self._pad_group.addAction(action)
        self._menu.addSeparator()

    def _change_pad_button(self, name):
        _set_pad_button(name)
        self._pad_menu.setIcon(_controller_button_icon(name))

    updated = Signal(str, object, str)

    def _setup_updates(self):
        channel = Path(__file__).with_name("channel.txt")
        self._version = channel.read_text().strip() if channel.is_file() else "dev"
        self._update_offer = None
        self._update_base_icon = self.icon()
        self._update_tip = self.toolTip()
        self._check = self._menu.addAction("Check for updates…")
        self._set_action_icon(self._check, QStyle.SP_BrowserReload)
        self._check.triggered.connect(self._update_clicked)
        self.updated.connect(self._update_done)
        if updates.version(self._version):
            self._daily = QTimer(self)
            self._daily.timeout.connect(lambda: self._update("background"))
            self._daily.start(86400000)
            self._startup = QTimer(self)
            self._startup.setSingleShot(True)
            self._startup.timeout.connect(lambda: self._update("startup"))
            self._startup.start(1000)

    def _update_clicked(self):
        if self._update_offer:
            self._confirm_update(self._update_offer)
        else:
            self._update("manual")

    def _set_update_offer(self, offer):
        if offer == self._update_offer:
            return
        self._update_offer = offer
        label = f"Update available ({offer[0]})" if offer else "Check for updates"
        self._check.setText(f"{label}…")
        self._set_action_icon(self._check, QStyle.SP_ArrowDown if offer else QStyle.SP_BrowserReload)
        self.setToolTip(f"OverLex — {label}" if offer else self._update_tip)
        self.setIcon(_update_badge(self._update_base_icon) if offer else self._update_base_icon)

    def _confirm_update(self, offer):
        from PySide6.QtWidgets import QMessageBox
        self._check.setEnabled(False)
        details = ("Setup may close OverLex and will request administrator access."
                   if _IS_WIN else "Then quit OverLex and replace it from the disk image in Applications.")
        reply = QMessageBox.question(
            None, "OverLex update available",
            f"Download OverLex {offer[0]} from GitHub?\n\n{details}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        self._check.setEnabled(True)
        if reply == QMessageBox.Yes:
            self._update("manual", offer)

    def _update(self, reason, offer=None):
        if not self._check.isEnabled():
            return
        self._check.setEnabled(False)
        current = self._version

        def work():
            try:
                if offer:
                    self.updated.emit("ready", updates.download(offer), reason)
                else:
                    name = updates.NAME if _IS_WIN else updates.MAC_NAME
                    self.updated.emit("offer", updates.check(current, name), reason)
            except Exception as exc:
                self.updated.emit("error", str(exc), reason)

        threading.Thread(target=work, daemon=True).start()

    def _update_done(self, state, value, reason):
        self._check.setEnabled(True)
        if state == "error":
            _log(f"[updates] {value}")
            if reason == "manual":
                self.notify("Update failed", value)
        elif state == "ready":
            try:
                if _IS_WIN:
                    os.startfile(str(value))
                elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(value))):
                    raise OSError(f"Could not open {value}")
            except OSError as exc:
                self.notify("Could not launch installer", str(exc))
        else:
            self._set_update_offer(value)
            if value and reason in ("startup", "manual"):
                self._confirm_update(value)
            elif not value and reason == "manual":
                self.notify("OverLex", "No newer stable release found.")

    def _toggle(self, on):
        if not on:
            _cancel_selection()
        self._enabled = on
        self._a_on.setText("Active" if on else "Paused")
        self._set_action_icon(self._a_on, QStyle.SP_MediaPlay if on else QStyle.SP_MediaPause)

    def _do_quit(self):
        _log("[tray] quit"); self.hide(); self._app.quit()

    @property
    def enabled(self): return self._enabled

# == Main =====================================================================

_tray_ref = None

def _mc_guard(x, y, b, pressed):
    if _tray_ref and not _tray_ref.enabled: return
    _mc(x, y, b, pressed)

def main():
    global _tray_ref, _ms_listener
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = QApplication(sys.argv); app.setQuitOnLastWindowClosed(False)
    if _IS_WIN:
        from PySide6.QtCore import QLockFile
        instance = QLockFile(str(_data_dir / "OverLex.lock"))
        instance.setStaleLockTime(0)
        if not instance.tryLock(0):
            _log(f"[startup] instance lock unavailable: {instance.error()}")
            return
    app.setWindowIcon(_make_icon())
    _tray_ref = Tray(app.windowIcon(), app)
    presenter = ResultPresenter(bus)
    sel = RegionSelector()
    screen = ScreenOverlay(bus, presenter)
    bus.sel_start.connect(sel.begin)
    bus.sel_move.connect(sel.move_to)
    bus.sel_end.connect(sel.finish)
    bus.sel_cancel.connect(sel.cancel)
    bus.freeze.connect(sel.freeze)
    bus.word.connect(sel.word)
    kb = pkeyboard.Listener(on_press=_kp, on_release=_kr)
    _mouse_kwargs = {"win32_event_filter": _win_event_filter} if _IS_WIN else {}
    ms = pmouse.Listener(on_move=_mm, on_click=_mc_guard, **_mouse_kwargs)
    _ms_listener = ms
    kb.daemon = ms.daemon = True; kb.start(); ms.start()
    if _IS_WIN:
        controllers.Listener(lambda: _settings["pad_button"], _log, bus.pad_select.emit).start()
    _log("[main] listeners OK")

    if _IS_MAC and not _mac_accessibility_trusted():
        _log("[permissions] Accessibility NOT granted - mouse/keyboard hooks will receive nothing")
        _tray_ref.showMessage(
            "OverLex needs Accessibility access",
            "The tray icon is running, but translation won't respond to clicks until "
            "you enable it: System Settings → Privacy & Security → Accessibility → "
            "turn on OverLex (remove and re-add it if it's already listed there).",
            QSystemTrayIcon.Warning, 10000)
        import subprocess
        try:
            subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"])
        except Exception as e:
            _log(f"[permissions] failed to open System Settings: {e}")
    else:
        hint = ("Option+Click a word to translate it.\nHold and drag instead to translate a whole sentence."
                if _IS_MAC else
                "Ctrl+Middle Click a word to translate it.\nHold and drag instead to translate a whole sentence.")
        _tray_ref.notify("OverLex is running", hint, 4000)
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
