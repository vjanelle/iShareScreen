# iShareScreen

Cross-platform Python client for Apple's macOS Screen Sharing **High
Performance** mode (HEVC RExt 4:4:4 over UDP/SRTP). Renders the host
Mac's screen in a native wgpu window with hardware decode where
available.

## Wisp remote apps on Windows

To open one Mac window, install and sign in to Tailscale on both machines.
Run Wisp v2 on the awake, unlocked Mac with Screen Recording and
Accessibility permissions. Limit Allowed Viewers to your login and tailnet
access to the intended PC on TCP 7878 and UDP 7879. Keep these ports private.
This mode requires no Apple Screen Sharing setup or Apple credentials on Windows.

For Messages, enable **Wisp → Settings → Sharing → Windows → Put shared
windows on virtual displays** on the Mac. Quit and reopen Wisp after changing
this setting or if display creation failed. Wisp can keep using the physical
display for the rest of that sharing session after a failure. Check **Troubleshooting
→ Reveal Logs in Finder** and look in `wisp.log` for the most recent
`moved … onto virtual display`, `virtual display unavailable`, or Accessibility
failure. Window titles in these logs may contain private information.

The [updated Wisp host](https://github.com/vjanelle/wisp/commit/c3c504b371b571b9d4ff8d2dc49976ac170cf9e2) keeps Messages
at the lower-right of one virtual display and reports placement failures
to this viewer. With an unmodified Wisp host, the viewer requests a
window-sized display instead. Resizing can briefly pause video while Wisp
moves the app. Stock Wisp v2 does not report physical display fallback.

Choose **Wisp remote app** in the native launcher and enter the Mac's
MagicDNS name or Tailscale IP. Click **Choose app…** to list apps reported
by Wisp, select one, then connect. Discovery requires an available Wisp
connection. You can also enter a bundle ID directly, including for an
app that isn't running. The Windows launcher can save a shortcut.
For example, if Wisp lists Messages as
`com.apple.MobileSMS`, run

```powershell
iss wisp --host macbook --app com.apple.MobileSMS
make run-debug ARGS="--host macbook-pro --app com.apple.MobileSMS"
```

Right-click the running viewer's Windows taskbar icon and choose **Settings**
to edit the host, bundle ID and Messages alerts. Choose **Save Windows shortcut**
to reuse those settings or **Open new viewer** to connect with them. The current
session stays open and unchanged. Shortcuts saved from a development build
use that Python environment.

On Windows the title bar shows the app name and the icon supplied by Wisp.
The title bar and menus follow the Mac toolbar color. The Mac toolbar stays
visible. When Wisp supplies button positions, the red, yellow and green buttons
close the viewer, minimize it and toggle maximize, respectively.

The Windows menu bar mirrors the selected Mac app through Wisp Accessibility.
These commands act on the Mac, including **Close Window** and **Quit**.
Menu contents refresh asynchronously. Reopen a menu to see recent changes.
If only **Wisp** appears, choose **Refresh Mac menus** and check Accessibility
on the Mac. Additional windows and dialogs may require interaction on the Mac.

If several windows match, choose one. An explicit launch can reopen the app.
If the Mac replaces a window during a desktop session change, ISS looks
for the app again using its bundle ID. Automatic retries only open existing
windows. Press F5 when the title offers a retry to allow reopening the app.
Closing the viewer leaves the Mac window open.

The viewer uses software H.264 or HEVC decoding and GPU rendering. Keyboard
input assumes matching US layouts and maps Ctrl to Command. Clipboard sync
and audio are disabled. Selecting a bundle ID does not restrict
the viewer's access on the host. The app shares the signed-in Mac session
and may remain visible on its physical display.

### Optional Messages alerts

Wisp v2 has no message arrival event. Use a Mac Shortcuts automation to send
a generic signal to the connected Windows viewer. This requires a Mac with
the [Message automation trigger](https://support.apple.com/guide/shortcuts-mac/add-automations-apdfbdbd7123/mac).

1. In the Windows launcher select **Wisp remote app**, enter
   `com.apple.MobileSMS`, and check **New message alerts from Mac Shortcuts**
   before connecting or saving a shortcut. For the CLI use
   `iss wisp --host macbook --app com.apple.MobileSMS --notifications`.
2. Get the Windows Tailscale IP with `tailscale ip -4`. For an IPv6 session
   use the local address in the viewer's “Messages alerts listening” log.
   Allow UDP 7880 from the Mac to that Windows address in your tailnet rules
   and Windows firewall. Keep this port private.
3. On the Mac, create a shortcut with a **Run Shell Script** action.
   Replace `WINDOWS_TAILSCALE_IP` below with the address from step 2.
   Leave shortcut input out of the script. If needed, review Apple's
   [Shortcuts scripting settings](https://support.apple.com/guide/shortcuts-mac/advanced-shortcuts-settings-apdfeb05586f/mac).

   ```sh
   printf 'ISS1 %s\n' "$(/usr/bin/uuidgen)" | /usr/bin/nc -u -w 1 WINDOWS_TAILSCALE_IP 7880
   ```

4. Run the shortcut once with the viewer connected to test it. Then add a
   **Message** automation, select your desired senders or filters, and set it
   to run the shortcut immediately. Click the Windows alert to focus Messages.

Each run sends a random identifier only. The viewer accepts packets from the
connected Mac, ignores duplicate IDs and groups bursts within two seconds.
Alerts follow the automation's filters, independently of the Mac's notification
settings. UDP delivery is best effort. Windows can suppress banners. Alerts
are discarded while locked or disconnected, with no catch-up on reconnect.

## Apple Screen Sharing setup

### On the host Mac (the target you want to view)

1. Any modern macOS that supports the Screen Sharing app's High
   Performance mode (Apple Silicon, recent macOS).
2. *System Settings → General → Sharing → **Screen Sharing*** → toggle on.

### On the viewing machine

#### macOS

1. Install Python 3.10 or later (from [python.org](https://www.python.org/downloads/),
   `brew install python`, or `uv python install 3.13`).
2. Install iShareScreen:
   ```sh
   pip install git+https://github.com/renegadelink/iShareScreen.git
   ```

#### Windows

Build the single-file desktop app on Windows with Python 3.12 or newer:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[windows-build]"
python -m PyInstaller --noconfirm --clean packaging/windows/isharescreen.spec
```

Launch `dist\iShareScreen.exe`. It opens a native connect window and uses the
native video viewer; Python does not need to be installed on the machine that
runs the built executable. See [the Windows build notes](packaging/windows/README.md)
for details. For development from Python instead of the packaged app, install
the `windows` extra:

```powershell
python -m pip install -e ".[windows]"
```

To build an MSI installer, install the .NET 6 SDK or newer and run
`packaging\windows\build-msi.ps1`. The MSI is written to `dist\iShareScreen.msi`.

Audio uses the included PyAV plain AAC-ELD decoder automatically, without an
environment variable or another DLL. If PyAV cannot initialize, the client
tries **libfdk-aac**, available through [MSYS2](https://www.msys2.org):

```powershell
pacman -Sy --noconfirm mingw-w64-x86_64-fdk-aac
```

Without a usable audio decoder, video continues and a warning is logged. See
[audio configuration and negotiation notes](docs/audio-negotiation.md).

For command-line use, the existing CLI entry remains available after installing
the Python package:

```powershell
iss --host mac.local -u me --password-stdin
```

`--password-stdin` masks the password when run interactively. To reuse the
host/account and password saved by the connect window:

```powershell
uv run --no-sync iss --saved-credentials --frontend desktop --verbose
```

For development, `make run-debug` opens the connection screen and enables DEBUG
logging for sessions started there. To connect immediately with saved credentials,
pass `HOST=mac.local` on the command line. To connect to the last saved host, pass
`HOST=` explicitly. Pass additional options for a direct session with `ARGS`.

On Windows, Auto prefers **Windows Media Foundation** for HEVC 4:4:4.
Install Microsoft's HEVC Video Extensions and run `iss --list-decoders` to
check for `mf-hevc444`. The live decoder reports `mf-d3d11`. Use
`--decoder mf` to request it explicitly. If the extension or GPU cannot
decode the sample, Auto continues through the other available decoders.
Windows HEVC probing and playback skip CUDA/NVDEC.

Windows HDR uses HEVC 10-bit 4:4:4 decoding, preserves
the stream's color metadata, and presents linear scRGB through a D3D12 FP16
surface. Enable HDR for the viewer's monitor in Windows display settings and
select HDR in the native connect window, or run:

```powershell
make run-debug HOST=mac.local ARGS="--hdr"
```

Windows HDR sessions request one full picture per frame by default. Set
`ISS_TILES_PER_FRAME=4` to request the previous four-tile mode.

For a bandwidth experiment, add `--video-mbps 75` or `--video-mbps 100`
to the debug arguments. This changes the mode-7 video offer at connection
marker 262144. The default is 60 Mbps. The Mac can ignore or reject higher
values. Audio and Nearby mode 9 keep their original offers.

Compare similar large updates at each setting. In the debug log,
`rx_span` measures time between the first and last socket reads for a picture,
`max_gap` is the longest gap between those reads, and `after_rx` measures the
remaining time before frame reassembly. `payload_mbps` is the picture's
payload rate over that interval, not a measurement of link capacity.

With automatic resolution, the desktop viewer remembers the last window size,
position, monitor and maximized state. It requests that size when connecting.
If the monitor is missing, it opens on the primary display. An explicit
`--advertise WxH` bypasses saved geometry.

Desktop white follows the monitor's Windows SDR brightness setting, including
when moving the viewer between monitors. `--hdr-white-nits 240` overrides it.
This is an exposure adjustment for the remote desktop and scales HDR highlights
too; use `--hdr-white-nits 80` for the stream's absolute PQ luminance.
The log identifies the actual decoded bit depth/transfer function and the
selected white level; enabling hardware decoding alone does not enable HDR.
Only one viewer may own the fixed media UDP ports on Windows; close another
session before starting a foreground debug session.

#### Linux (Debian / Ubuntu)

For a standalone viewer, use the **x86_64 AppImage** from the Linux AppImage
CI artifact (unzip the artifact first):

```sh
chmod +x iShareScreen-0.1.0-x86_64.AppImage
./iShareScreen-0.1.0-x86_64.AppImage
```

Python, the native PySide6/Qt GUI, application dependencies, and PortAudio are bundled. CI builds on
Ubuntu 22.04 (glibc 2.35 baseline); locally built images require the build
host's glibc or newer. Your desktop supplies graphics drivers and its D-Bus
session. Launching the AppImage opens the native connection window and
diagnostics dashboard, with video in a separate native viewer window.
The previous browser controller is available with `--browser-ui`; browser
video requires a browser supporting WebTransport and WebCodecs.

If FUSE is unavailable, extract and run instead:

```sh
./iShareScreen-0.1.0-x86_64.AppImage --appimage-extract
./squashfs-root/AppRun
```

On Linux, **Save password in desktop keyring (KDE / GNOME)** saves the submitted
host/account password using GNOME Keyring (Secret Service) or KDE Wallet
(Plasma 5/6). Saved credentials fill the masked password field when the host
and account match. Keyring requests run in the background so unlock prompts
do not freeze the form.
**Forget saved password** deletes the entry for the host/account currently
entered. Connecting with Save unchecked also removes that saved entry.
Your desktop may ask to unlock or grant access to its keyring. If access
fails, enter the password manually; there is no plaintext storage fallback.
Passwords are never written to JSON settings. The optional browser controller
keeps saved passwords server-side and accepts a blank field to retrieve them.
CLI `--password-stdin` continues to work without accessing the keyring.

**Verify the Mac before connecting.** The native desktop asks you to approve the
Screen Sharing RSA key for each new host and port. To check it independently,
run the following command on the Mac from a checkout with the project environment
installed and Screen Sharing enabled.

```sh
uv run --no-sync python tools/mac_fingerprint.py
```

The helper connects only to localhost on port 5900 and sends no credentials.
Compare the entire SHA-256 fingerprint with the desktop prompt. Choose **No** on any
difference. **Yes** saves
the fingerprint after successful authentication. Approving without comparing
assumes the first connection is trustworthy.

An unexpected key change blocks login. After independently confirming a
legitimate replacement, remove only the file named in the error and reconnect.
For unattended desktop sessions use a remembered key or pass the verified
`--host-fingerprint SHA256:…` value. This flag cannot override an existing pin.

All clients now verify the Mac's SRP proof and stop on authentication failure.
Only use the explicit CLI option `--auth nonsrp` for a legacy host that needs
RSA1+AES authentication. That mode lacks SRP mutual authentication.

Audio uses the bundled PyAV plain AAC-ELD decoder by default. Optional host
packages: `libfdk-aac2` for the alternative AAC-ELD-SBR decoder,
`xclip` (X11) or `wl-clipboard` (Wayland) for clipboard synchronization,
and your GPU's VAAPI driver for hardware video decoding. These packages
are separate from the Python environment bundled in the image.

HEVC hardware selection also tries Vulkan through PyAV's `HWAccel` API.
The linked FFmpeg must include that decoder backend, and the GPU/driver
must support the stream's HEVC RExt 4:4:4 profile. Vulkan rendering support
alone does not establish Vulkan video decoding support. Standard PyAV Linux
wheels may omit VAAPI and Vulkan: installing Mesa drivers does not add those
backends to an already bundled FFmpeg. The viewer probes a real sample and
tries hardware HEVC 4:4:4, then hardware HEVC 4:2:0, then AVC.

To install from source instead:

1. Install Python and the system libraries that the GPU + window stack
   need (Vulkan loader, OpenGL, X11 / Wayland surfaces, PortAudio,
   AAC-ELD-SBR audio decoder):
   ```sh
   sudo apt install python3 python3-pip python3-venv \
       libvulkan1 libgl1 libegl1 \
       libxrandr2 libxinerama1 libxcursor1 libxi6 \
       libportaudio2 libfdk-aac2 libxcb-cursor0 libxkbcommon-x11-0 \
       build-essential pkg-config python3-dev libdbus-1-dev libglib2.0-dev \
       xclip
   ```
   `libfdk-aac2` is optional: audio tries the included PyAV decoder first,
   then FDK if PyAV cannot initialize. The PyAV path was verified on Windows
   against macOS 27.2. Video works without an audio decoder.

   `xclip` enables bidirectional clipboard sync with the macOS host. On
   Wayland desktops use `wl-clipboard` instead. If neither is installed
   iss logs a one-line warning at startup and runs without clipboard
   sync — everything else still works.
2. (Optional, for hardware HEVC decode on Intel GPUs) install vaapi:
   ```sh
   sudo apt install vainfo intel-media-va-driver-non-free
   ```
   For AMD, swap the driver: `sudo apt install mesa-va-drivers`.
3. Install iShareScreen (in a venv recommended):
   ```sh
   python3 -m venv ~/.venvs/iss
   ~/.venvs/iss/bin/pip install git+https://github.com/renegadelink/iShareScreen.git
   ~/.venvs/iss/bin/iss     # or symlink to ~/.local/bin
   ```

For Fedora / Arch / openSUSE, translate the apt package names with your
distro's package manager (most are named the same or very close).

### Building the Linux AppImage

Build on Ubuntu 22.04 x86_64 for the supported baseline. Newer build hosts
produce images requiring their newer glibc. No macOS host is needed to build.

```sh
sudo apt install python3 python3-venv build-essential pkg-config \
    libdbus-1-dev libglib2.0-dev libportaudio2 curl \
    libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 \
    libxcb-xinerama0 libxcb-xkb1 libxkbcommon-x11-0 \
    libegl1 libgl1 libfontconfig1 libwayland-client0 \
    libwayland-cursor0 libwayland-egl1 libxkbcommon0
python3 -m venv .venv-build
.venv-build/bin/python -m pip install '.[test]' -r packaging/linux/requirements-build.txt
QT_QPA_PLATFORM=offscreen .venv-build/bin/python -m pytest
PYTHON=.venv-build/bin/python packaging/linux/build.sh
```

The build downloads checksum-verified appimagetool 1.9.1 and produces
`dist/iShareScreen-0.1.0-x86_64.AppImage` plus its SHA-256 checksum.
It reuses that tool's embedded runtime, so no floating runtime download is
needed. `APPIMAGETOOL=/path/to/appimagetool.AppImage` can supply a trusted
local tool instead; you are responsible for verifying an override.
`ISS_PORTAUDIO_LIBRARY=/path/to/libportaudio.so.2` can supply a library
outside standard distro paths. Exact installed package versions and the
build's glibc are recorded in `usr/share/doc/isharescreen/build-info.json`
inside the image. Python dependency ranges remain as declared in
`pyproject.toml`; the build is repeatable but is not bit-for-bit reproducible.

The `Linux AppImage` GitHub Actions workflow runs tests and builds an artifact;
it does not publish a release.

### Firewall

iss connects to the host Mac over **TCP 5900** (control) plus two UDP
flows: **5900** (audio + RTCP) and **5901** (video). It sends from both
UDP ports during connect. If a firewall still blocks the stream, allow
UDP 5900–5901 inbound.

## Usage

```sh
iss
```

On Linux and Windows, opens the native Qt connection form and diagnostics
dashboard. Video streams in a separate native window. Connection settings
pre-fill the form on the next launch. Passwords are saved only when requested,
in the Linux desktop keyring or Windows Credential Manager.
The native app asks once whether to check GitHub for new releases. If enabled,
it checks at startup and shows the available version. Choose **Skip This
Version** to hide its startup notice while keeping notices for future releases.
Uncheck **Help → Check for Updates
Automatically** to turn off automatic checks. **Help → Check for Updates** runs
a manual check, including for a skipped version.
Ctrl-C in the launching terminal stops the active viewer worker and exits
the native application cleanly.

To use the previous browser controller instead:

```sh
iss --browser-ui
# or ./dist/iShareScreen-0.1.0-x86_64.AppImage --browser-ui
```

Any flag accepted by `iss --headless` also pre-fills the form, so
launchers can do:

```sh
iss --host mac.local -u me --advertise 1920x1080 --no-curtain
```

Useful keys in the live session: **f** force IDR refresh (fixes the
rare gray patch the auto-recovery doesn't catch), **r** reconnect,
**d** disconnect, **Ctrl-B** save a bug-report snapshot, **q** quit.

For CI / scripted use:

```sh
echo "$PASSWORD" | iss --headless --host mac.local -u me --password-stdin --auto-quit-secs 30
```

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).

This is an independent reverse-engineering of a publicly-documented
network protocol. No Apple source code, headers, or symbols are
included.
