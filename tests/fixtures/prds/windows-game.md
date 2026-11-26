# PRD: Windows Arena Shooter

## Overview

A small first-person arena shooter built exclusively for **Windows 10/11**. The game uses DirectX 11 for rendering and XInput for gamepad support. There is no Linux or macOS port; all development and quality checks assume a Windows PC with a GPU and optional Xbox-compatible controller.

**Platform:** Windows only (DirectX, XInput).

## Goals

- Deliver playable single-player arena combat with keyboard/mouse and gamepad.
- Keep the codebase MSVC-friendly and testable only on Windows hardware.
- Ship a standalone `.exe` installer for Windows x64.

## Requirements

1. Initialize a DirectX 11 swap chain and render a simple arena with one enemy type.
2. Read XInput gamepad state each frame; fall back to keyboard/mouse when no pad is connected.
3. Implement player movement, shooting, and basic enemy AI on the main thread.
4. Package the game with an Inno Setup script producing a signed (optional) Windows installer.
5. Provide a `README` that states Windows 10/11 x64, Visual C++ redistributable, and DirectX runtime requirements.

## Verification

All acceptance checks run on a **Windows PC** with the game installed locally:

1. Launch the built `.exe` from Visual Studio or the release folder; confirm the arena loads and input responds.
2. Plug in an Xbox-compatible controller; confirm movement and firing work via XInput without keyboard.
3. Run a five-minute gameplay session: spawn, defeat at least three enemies, exit cleanly without crash.
4. Install from the generated setup executable on a second Windows machine; repeat step 1.

No automated cloud verification applies; gameplay validation requires local Windows execution only.