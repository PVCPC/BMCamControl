# BMCamControl

Remote control for Blackmagic cameras from a web browser, on Windows or Mac.
It talks to the camera's built-in REST API over USB-C or the network.

![Camera controls](screenshots/overview.png)

**What you can control:** record start/stop and timecode, ISO, shutter (angle
or speed), white balance and tint, iris, focus, autofocus (including
click-to-focus), recording format (resolution, BRAW quality, frame rate,
off-speed), dynamic range, and the display LUTs on LCD, HDMI, viewfinder and
stream. You can also upload `.cube` LUTs to the card. A raw-command box lets
you send any REST API call by hand.

Built and tested with a Cinema Camera 6K. Other Blackmagic cameras with the
REST API should work, but the controls that aren't supported will just stay
greyed out.

> Not made by or affiliated with Blackmagic Design.

## Requirements

- **Python 3.9 or newer.** No extra packages: it only uses Python's built-in libraries.
  - **Windows:** install from [python.org](https://www.python.org/downloads/) and
    tick **"Add python.exe to PATH"** in the installer.
  - **Mac:** `python3` is usually already there. If not, macOS offers to install it
    the first time you run the app.
- A web browser.
- The camera connected by USB-C or on the same network as the computer.

## Start it

Download this repository (**Code → Download ZIP**, then unzip it) and run the launcher:

| | |
|---|---|
| **Windows** | Double-click `Camera Control.bat` |
| **Mac** | Double-click `Camera Control.command` |
| **Any OS, from a terminal** | `python3 camcontrol.py` (or `python camcontrol.py` on Windows) |

Your browser opens at http://localhost:8765. Leave the terminal window open while
you use the app, and close it to quit.

**Mac, first run:** if macOS says the file can't be opened because it's from
an unidentified developer, right-click `Camera Control.command` → **Open** →
**Open**. You only need to do that once.

## Connect your camera

![Connecting](screenshots/connect.png)

There are three ways to point the app at your camera. Use whichever works:

1. **Find camera.** Click it and the app searches for the camera by itself. It
   finds cameras plugged straight into the computer by USB-C or ethernet, and
   ones that answer at their default network name (`Cinema-Camera-6K.local`).
2. **Type the IP.** Enter your camera's IP address in the box at the top right
   (for example `192.168.1.50`) and click **Connect**, or press Enter. The
   camera shows its IP address in its network settings, in the Setup menu.
3. **From the command line.** Put the IP after the launcher or script:
   ```
   python3 camcontrol.py 192.168.1.50
   ```

The app remembers the last camera it connected to, in `last_camera.txt` next
to the script, and tries it first next time. Delete that file to forget it.

If it drops the connection (camera off, cable pulled), the app keeps looking
and reconnects by itself.

## Try it without a camera

```
python3 demo.py
```

This runs the same app against a simulated camera with made-up settings, so
you can click around without a camera. The screenshots in this README were
taken in demo mode.

![Recording](screenshots/recording.png)

## LUTs

The camera's API can only switch display LUTs on and off, so to change which
LUT a display uses, the app saves the camera's state as a preset called
`CamControl LUT`, rewrites the LUT names in it, and loads it back.

The camera only uses LUTs it has imported. **Upload to card** copies `.cube`
files into a `LUTs` folder on the card. Then import each one once on the
camera itself (LUTs → Import, choose the card). After that it's in the list
in the app.

## Troubleshooting

- **"Camera not found"**: type the camera's IP and click **Connect**. Check the
  camera and computer are on the same network, or that the USB-C cable carries
  data, not just power.
- **Mac: found nothing at all.** macOS may have asked whether Terminal can
  find devices on your local network. If that was declined, turn it on in
  System Settings → Privacy & Security → Local Network → Terminal.
- **Windows: "python is not recognized"**: Python isn't on PATH. Re-run the
  Python installer, choose **Modify**, and tick **Add Python to environment
  variables**.
- **Port 8765 is already in use**: the app is probably already running in another
  window. Close that one first.
- **Some controls are greyed out**: the camera or lens doesn't support them.
  Remote focus and iris, for example, need an electronic lens.

## How it works

`camcontrol.py` is a small local web server. It serves the page
(`index.html`) and passes the page's requests on to the camera at
`http://<camera>/control/api/v1/...`, so the browser doesn't run into
cross-origin limits. It listens only on this computer (`127.0.0.1`), so
other devices on the network can't use it. LUT uploads use the camera's
built-in FTP server.

API reference: Blackmagic's *REST API for Blackmagic Cameras* documentation,
linked from the **Raw command** panel in the app.

## License

MIT. See [LICENSE](LICENSE).
