# <img src="tools/assets/icon_master.png" width="44" align="center" alt=""> OverLex

Instant on-screen EN→RU translation. Point at a word, or drag over a sentence — works over
games, browsers, any application, no copy-paste needed.

## Windows selection and updates

Hold Ctrl and press the middle mouse button. Drag to select text on a frozen
image of the starting monitor. Release to translate or press Esc to cancel.
The snapshot is taken on button-down. The click-through frozen view appears
only when dragging. A single click leaves the foreground window uncovered.
Esc cancels immediately. After 90 seconds without movement a stuck selection expires. OverLex blocks vertical and horizontal
wheel input during selection and for 250 ms after release. Scrolling after
that dismisses any translation and cancels pending results. Word lookup
requires a hit within four screen pixels of a detected word. Both popups
sample the local background and choose contrasting text. The underlying game or video keeps
running. The snapshot stays in memory and OCR runs locally. Recognized text
goes to Google Translate or MyMemory.

Windows installers built from stable tags (for example `v0.1.5`) check GitHub
30 seconds after launch and daily while running. Use **Check for updates…**
in the tray for a manual check. Rolling builds only check manually and offer
the newest stable version, which may predate the rolling build.

Publish a higher `vMAJOR.MINOR.PATCH` tag through the existing release workflow
to distribute a patch. After confirmation, OverLex downloads the full
`OverLex-Setup.exe`, checks its size and SHA-256 against GitHub's release
metadata, and opens Setup for an in-place upgrade. This trusts the GitHub
repository and release pipeline. The digest does not authenticate the publisher.
Existing installations without the updater need one manual upgrade.

## Controllers

Point with a trackpad that moves the system cursor. On Windows with a Steam Controller (2026),
use `L5` or choose another back button under **Steam Controller button** in the tray.

| Gesture | Translation |
|---|---|
| Point at a word and tap | Show the word's translation next to the cursor |
| Point into a paragraph, hold briefly, then release | Translate the paragraph in place |
| Hold and drag diagonally with the trackpad, then release | Translate text inside the outlined rectangle in place |

If the trackpad controls the camera or a joystick, set its behavior to **As Mouse** in the
Steam Input layout for the desktop or game. Use a free back button so the game can leave it
unbound. Run games in borderless or windowed mode so the overlay is visible.

For the original Steam Controller, Steam Deck, other Steam Input devices, and macOS, bind a
button to hold `Ctrl+Alt+F8` (`Ctrl+Option+F8` on macOS) for the same pointing gestures.
Add the three keys in order and hold them until the button is released. Use either a Steam Input
binding or the native OverLex back button for that control.

For whole-screen translation, bind `Ctrl+Alt+Home` (`Ctrl+Option+Home` on macOS) or tap
**View + right stick click** on an Xbox-compatible controller. `Ctrl+Alt+End` or holding the Xbox
chord reuses the last mouse selection if available. Whole-screen mode sends recognized English
text from the active display to the translation service. OCR runs locally.

## Download

| Platform | Link |
|---|---|
| Windows 10/11 | [OverLex-Setup.exe](../../releases/latest) |
| macOS 12+ (Apple Silicon) | [OverLex.dmg](../../releases/latest) |

The installer isn't code-signed (that costs money this hobby project doesn't spend), so Windows
SmartScreen and macOS Gatekeeper will warn on first run — click through (**More info → Run
anyway** / **Open Anyway** in System Settings → Privacy & Security).

## Usage

| Action | Result |
|---|---|
| **Windows:** `Ctrl` + Middle Click a word | Translate that word |
| **macOS:** `Option` + Click a word | Translate that word |
| **macOS:** `Ctrl` + `Option` + `Space` | Translate the word under the cursor, no click needed |
| Same click, but **hold and drag** before releasing | Select a region — translates everything inside it as one sentence |
| `Esc` while dragging | Cancel the selection |
| Click the popup | Dismiss it |
| Tray icon | Pause, launch-at-login, or quit |

If a translation ever just shows the original text back unchanged, check `overlex.log`
(`%LOCALAPPDATA%\OverLex\` on Windows, `~/Library/Application Support/OverLex/` on macOS) — it
logs exactly which translation attempt failed and why.

## Building from source

```bash
pip install -r requirements.txt
python overlex.py          # run
build_win.bat               # or: bash build_mac.sh — produces the installer/DMG
```

macOS needs Xcode Command Line Tools (`xcode-select --install`) and Accessibility permission
(System Settings → Privacy & Security → Accessibility). Build/CI details, the Inno Setup script,
and macOS notarization secrets are in `installer/`, `.github/workflows/release.yml`, and
`build_mac.sh` respectively.

## License

Public domain — do whatever you want with it, no warranty. See [LICENSE](LICENSE) (Unlicense).
