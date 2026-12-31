# Snippie

A lightweight **Windows 11-style snipping & image markup tool** for **KDE Plasma 6 Wayland**, focused on instant clipboard capture, an uncluttered Fluent overlay, and a compact markup editor.

## History & Context

Snippie was built during a move from Windows 11 to KDE Plasma 6 Wayland (Kubuntu 26.04 LTS). KDE's built-in Spectacle is capable (and stays untouched for screen recording), but its image-capture overlay felt busier than Windows 11's quick `Win + Shift + S` → drag → paste flow.

Originally started as `kde-win-snipper`, Snippie grew across quick iterations to bridge that gap:

- **`v1.0.0`** — Native C++ Qt6 helper talking directly to `org.kde.KWin.ScreenShot2` (fast, full-resolution Wayland capture without XDG portal popups, with automatic Spectacle fallback), a warm background daemon holding `KGlobalAccel` hotkeys, a centered Fluent capture bar, and clipboard-first PNG copy.
- **`v1.1.0`** — Post-capture `Copied | Edit | Done` floating pill with adjustable handles, automatic KDE Light/Dark theme following, and a Windows 11-style markup editor (Pen, Highlighter, stroke-accurate Eraser, floating Shapes bar with Fill/Outline, Crop, optional `tesseract` OCR, and external image-editor handoff).
- **`v1.2.0`–`v1.3.x`** — Modular refactor (`editor.py`, `canvas.py`, `widgets.py`), hot-path performance upgrades (parallel `mmap` capture, async background `wl-copy` + zero-re-encode PNG saves, tiled `QBrush` canvas, zero-copy CoW undo, zero-wakeup daemon), enlarged HiDPI icons, auto-scaling preview on resize/maximize, `Save` button in the overlay bar, and automatic dismissal on `Alt + Tab` / focus loss.
- **`v1.4.0`–`v1.4.2`** — Rebranded as **Snippie** with a redesigned Fluent app icon, native `ext-data-control-v1` clipboard publisher (zero focus steal, zero clipboard history spam), and non-blocking `O_NONBLOCK` pipe handling for large PNG pastes into XWayland apps.
- **`v1.5.0`** — Added Windows 11-style **Color Picker** (eyedropper) with nearest-neighbor pixel loupe (`HEX` / `RGB` / `HSL`) directly on the capture bar.
- **`v1.6.0`** — Added offline **Text Extractor (OCR)** powered by **RapidOCR (PP-OCRv5 Latin)** running in an on-demand auto-exiting worker venv (0 MB idle RAM), replacing Tesseract across both the capture bar and markup editor.

## AI Disclosure

This project was built collaboratively with AI coding assistants (primarily Gemini via Antigravity), which wrote the bulk of the code and automated checks under iterative human direction, requirements, visual feedback, and live testing on KDE Plasma 6 Wayland. Review the code before relying on it in your own setup, as it was tailored around one personal KDE Wayland workflow rather than broad multi-distro packaging.

## What It Does

- **Capture overlay (`Print` / `Win + Shift + S`):** Rectangle, Freeform (transparent PNG), Window, Full-screen, **Text Extractor (OCR)** (`5` / `T`), and **Color Picker** (`6` / `C`). Drag and release copies straight to the Wayland clipboard (native `ext-data-control-v1` publisher, no auto-save or toast spam by default) and shows a compact `Ready | Edit | Save | Done` bar; `Alt + Tab`bing away closes cleanly.
- **Text Extractor (OCR):** Offline **RapidOCR (PP-OCRv5 Latin)** running in an isolated on-demand worker subprocess that auto-exits after ~2.5 min of inactivity (0 MB idle RAM). Handles 125%+ HiDPI physical crops, border padding for tight single-line crops, dark-mode auto-inversion, and reading-order line grouping, copying plain UTF-8 text without creating an image clipboard entry.
- **Color Picker:** Undimmed frozen screen with a zoomed nearest-neighbor pixel loupe (`7×7` / `11×11` / `15×15`), 1-pixel arrow-key nudging, and persisted `HEX` / `RGB` / `HSL` clipboard copy.
- **Markup editor:** Light/Dark adaptive Windows 11 toolbar with Ballpoint Pen, Highlighter, Stroke Eraser (*Erase all ink*), Shapes (Rectangle, Ellipse, Line, Arrow with Fill/Outline/Opacity/Size popovers), interactive Crop, RapidOCR Text Actions drawer, auto-scaling preview on resize/maximize, Undo/Redo, Save As, Copy, and external image-app handoff.
- **Direct shortcuts:** `Alt + Print` captures the active window; `Meta + Print` / `Shift + Print` captures full screen straight to the clipboard.

## Requirements & Build

Tested on **Kubuntu 26.04 LTS (KDE Plasma 6.6, Wayland)**.

- **Runtime:** Python 3, PyQt6, `python3-gi` (D-Bus/GLib), `wl-clipboard` (`wl-copy` fallback), and optional RapidOCR venv (`rapidocr` + `onnxruntime` CPU + `opencv-python-headless` with pre-fetched PP-OCRv5 Latin ONNX models; installed via `sudo make install-ocr-system` or on first click from the native in-app installer).
- **Build (C++ `ScreenShot2` helper):** `g++`, `pkg-config`, `qt6-base-dev` (`Qt6Core`, `Qt6DBus`, `Qt6Gui`).

```bash
make install                 # User-local (~/.local)
# or:
sudo make install-system     # System-wide (/usr/local)
sudo make install-ocr-system # Optional shared offline RapidOCR PP-OCRv5 Latin venv
snippie --daemon
```

> **Note on `ScreenShot2`:** KWin restricts `org.kde.KWin.ScreenShot2` to binaries declared with `X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2` in a matching `.desktop` file. If not configured, the helper falls back automatically to `spectacle -f -b -n`.

### CLI

```bash
snippie --snip              # Open capture overlay (default)
snippie --snip --mode ocr   # Open directly in Text Extractor (OCR) mode
snippie --snip --mode colorpicker
snippie --snip --mode window
snippie --active-window     # Active window -> clipboard
snippie --fullscreen        # Full screen -> clipboard
snippie --editor [file]     # Open markup editor
snippie --daemon            # Run background daemon
```

## License

Licensed under the [MIT License](LICENSE).
