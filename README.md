<p align="center">
  <img src="tools/assets/icon_master.png" width="96" height="96" alt="OverLex logo">
</p>

<h1 align="center">OverLex</h1>

<p align="center"><strong>Translate the text on your screen from English to Russian.</strong><br>
Point at a word, drag around a paragraph, or translate text in place while you play or read.</p>

<p align="center">
  <a href="https://github.com/rsx-xxx/OverLex/releases/latest/download/OverLex-Setup.exe"><strong>Download for Windows</strong></a> ·
  <a href="https://github.com/rsx-xxx/OverLex/releases/latest/download/OverLex.dmg"><strong>Download for macOS</strong></a> ·
  <a href="https://github.com/rsx-xxx/OverLex/releases/latest">Release notes</a>
</p>

![Before and after showing an English game journal translated to Russian in the same layout, with a gold serif title and italic body](tools/assets/translation-preview.png)

*Original demo text and an OverLex render. In-place mode estimates the source font, size, weight, and slant. Longer translations use nearby space and reflow before reducing font size. Custom game fonts and textured backgrounds are approximated from screen pixels.*

## 🖱️ Quick start

| Platform | Translate a word | Translate a region |
| --- | --- | --- |
| Windows | `Ctrl` + middle-click | Hold `Ctrl` and drag with the middle mouse button, then release |
| macOS | `Option` + click | Hold `Option` and drag with the left mouse button, then release |

Use `Esc` to cancel or dismiss the result. On macOS, `Ctrl` + `Option` + `Space` also translates the word under the cursor.

For paragraph selection, point at the text and hold `Ctrl` + middle mouse on Windows or `Option` + left mouse on macOS. Release to show the translation. Move the pointer while holding to draw a region.

## 🎮 Steam Controller and Steam Input

On Windows, the **2026 Steam Controller** uses **L5** by default. The **Steam Controller button** tray menu shows a diagram for each back button.

| Back-button gesture | Result |
| --- | --- |
| Point at a word and tap | Show its translation near the cursor |
| Point at a paragraph, hold until it glows, then release | Translate the highlighted paragraph in place |
| Keep holding after the glow fills | After a short pause, add the next nearby paragraph in the same column |
| Hold and drag diagonally with the trackpad, then release | Translate the text inside the outline in place |

The cursor pulses after about half a second while OCR finds the paragraph. The glow picks up the color of the surrounding area and spreads outward from the pointer. It pauses for just over a second after filling each paragraph. Release as soon as the last paragraph you want starts to glow. A light travels around the border while OverLex translates highlighted text in the background. Results appear on release, or as soon as they're ready. Translations leave a small margin around the edges of the display.

Press any button on a natively supported Steam or Xbox-compatible controller to clear a translation. Clicking a trackpad counts as a press. Touching it to move the pointer leaves the translation visible. With keyboard-only Steam Input mappings, bind `Esc` to a button to dismiss translations.

The trackpad needs to move the system cursor. If it controls the camera, set the trackpad to **As Mouse** in your Steam Input layout. Use a button that's free in the game and play in borderless or windowed mode so the overlay can appear.

**Original Steam Controller, Steam Deck, and other Steam Input devices.** Bind one button to hold `Ctrl` + `Alt` + `F8` (`Ctrl` + `Option` + `F8` on macOS). Add the keys in that order and release them when the button is released. Use either the Steam Input binding or the native OverLex shortcut for that button.

**Whole screen.** Press `Ctrl` + `Alt` + `Home` (`Ctrl` + `Option` + `Home` on macOS) or tap **View + right stick click** on a Windows Xbox-compatible controller. Use `End` in place of `Home`, or hold the Xbox chord, to reuse the last mouse selection if available.

## 📦 Install and update

- **Windows 10/11.** Run [OverLex-Setup.exe](https://github.com/rsx-xxx/OverLex/releases/latest/download/OverLex-Setup.exe). The installer follows your Windows light or dark setting. If SmartScreen opens after downloading from GitHub Releases, select **More info → Run anyway**.
- **macOS on Apple Silicon.** Open [OverLex.dmg](https://github.com/rsx-xxx/OverLex/releases/latest/download/OverLex.dmg) and drag OverLex into Applications. Grant OverLex permission in **System Settings → Privacy & Security → Accessibility**. If macOS blocks the first launch, use **Open Anyway** in **Privacy & Security**.
- **Updates.** Stable builds on Windows and macOS offer newer releases at startup. The tray or menu bar icon keeps an update badge if you defer. Open **Update available…** to return to the offer. OverLex verifies the download's size and SHA-256 digest before opening it.

## 🔒 OCR and translation

Screen captures stay in memory and OCR runs on the device. Recognized English text is sent to Google Translate or MyMemory. During a hold, each paragraph is sent when it starts to glow. Whole-screen mode can include text from other windows on the active display.

If the original text comes back unchanged, check `overlex.log` in `%LOCALAPPDATA%\OverLex\` on Windows or `~/Library/Application Support/OverLex/` on macOS.

## 🛠️ Build from source

```bash
python -m pip install -r requirements.txt
python overlex.py
python -m unittest
```

On macOS, install the Xcode Command Line Tools with `xcode-select --install` for the OCR helper. Build with `build_win.bat` on Windows or `bash build_mac.sh` on macOS. The [release workflow](.github/workflows/release.yml) builds and publishes installers for versioned tags.

[Unlicense](LICENSE) · Public domain
