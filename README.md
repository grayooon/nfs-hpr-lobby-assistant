# NFS Hot Pursuit Remastered Lobby Assistant

[简体中文](README_CN.md) · [V3.0 release](https://github.com/grayooon/nfs-hpr-lobby-assistant/releases/tag/V3.0)

A Windows helper for *Need for Speed: Hot Pursuit Remastered*. It uses the OBS Virtual Camera and OpenCV to recognize lobby screens, navigate matchmaking menus, and select cars. V3.0 also includes an automatic throttle mode; it does not steer the car or modify game memory. Use automation only where it is permitted.

## Install and run V3.0

You need Windows, Python 3.10 or newer, and OBS Studio.

1. Download and extract the [V3.0 source ZIP](https://github.com/grayooon/nfs-hpr-lobby-assistant/archive/refs/tags/V3.0.zip) for its `assets/` folder.
2. Download the standalone [`v3.0.py` release attachment](https://github.com/grayooon/nfs-hpr-lobby-assistant/releases/download/V3.0/v3.0.py) and place it **next to** `assets/`, not inside it. The source ZIP does not include `v3.0.py`; the scripts already in the ZIP are older versions.

   ```text
   nfs-hpr-lobby-assistant-3.0/
   ├── v3.0.py
   └── assets/
       ├── main_page.png
       ├── select_car.png
       └── … (16 PNG templates total)
   ```

3. Open PowerShell or Command Prompt in that folder and install OpenCV:

   ```powershell
   python -m pip install opencv-python
   ```

   OpenCV is the only direct third-party Python dependency for V3.0. `requirements.txt` is for older scripts; V3.0 does not require `pydirectinput` or `keyboard`.

4. Add the game capture source in OBS and start **Virtual Camera**. From the same terminal, run:

   ```powershell
   python v3.0.py
   ```

   The console should show `NFS 自动参赛脚本 v3.0` and report 16 of 16 templates loaded. Open the game's main menu and press `7` to start.

## Controls

| Key | Action |
| --- | --- |
| `7` | Start lobby detection and menu automation |
| `9` or `5` | Enter sleep mode with automatic throttle |
| `0` | Suspend automation without exiting the script |
| `Ctrl+C` in the terminal | Exit the script |

The script starts suspended. During automatic car selection, use the left/right arrow keys to take over and confirm your selection manually. After a normal ready confirmation, the script waits 40 seconds before entering automatic throttle mode. Exit the script before switching to another app if you want to ensure it can no longer send keyboard input.

## Configuration and troubleshooting

- **Car selection:** Edit `CAR_CLICKS` near the top of `v3.0.py`. Under `POLICE` or `RACER`, each number is how many times to press Right for that class before confirming. `0` selects the first car.
- **Wrong script or missing templates:** Check the V3.0 startup banner and put the original `assets/` folder beside the downloaded script. Keep the PNG names unchanged.
- **Camera opens but menus are not recognized:** Check that OBS Virtual Camera is outputting the scene with the game, not a different scene or source. If it is opening the wrong camera, check `CAMERA_ID` (default `0`). The script requests a 1920 × 1080 camera feed; this does not guarantee that every OBS or game layout matches the templates.

## License

[MIT](LICENSE)
