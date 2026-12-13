# Wisp remote apps in iShareScreen — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Open a Windows shortcut to read and send messages through Messages.app on one user's Mac, without streaming the desktop or blanking the Mac's display.

**Architecture:** Keep Wisp as the Mac host. Add a Wisp connection mode to the native iShareScreen viewer, alongside Apple Screen Sharing. Use one connection and one Windows window for the first release. Select the app by bundle ID, not by title or a saved window ID.

**Tech stack:** Swift, ScreenCaptureKit and VideoToolbox on macOS; Python, PyAV, GLFW, wgpu and the existing Qt launcher on Windows. Use Wisp protocol v2 over Tailscale.

## ISS implementation status

The Windows client uses the installed Tailscale connection. Protocol checks
used upstream `pier20-ai/wisp` at `6b878c1` because the planned `639d039`
revision was unavailable here. The owner reported the Wisp suite passed
outside the sandbox. The earlier encoder error below is historical.

ISS now includes the CLI, launchers, Windows shortcut creation, single-window
viewer and recovery. The tests use synthetic frames and loopback sockets.
Verification on the owner's Mac, physical DPI settings, shortcut pinning and
a clean Windows installation remains outstanding. Mixed implementation and
hardware checklist items stay open until those checks are complete.

## Scope and limits

- For the first release, use the installed Tailscale client on both machines. Connect to the Mac's MagicDNS name or Tailscale IP with standard Python TCP and UDP sockets. Leave Tailscale sign-in and device identity to the installed client. No embedded Tailscale library or separate ISS node is needed.
- The Mac must be awake, signed in to Messages and unlocked for control. Wisp needs Screen Recording and Accessibility. The Windows PC needs no Apple credentials. Do not enable Apple Screen Sharing for this mode.
- Wisp normally moves the window to a virtual display. If it cannot, the window can remain visible on the physical display. This is the same login session, not a private desktop. Do not promise hidden notifications or unattended unlock.
- **Selecting Messages is not an access restriction.** A trusted viewer can request other windows. Set **Allowed Viewers** to the owner's login and restrict network access to the intended PC. Do not expose the ports publicly. If the PC must be unable to access other apps, require the separate host policy below before use.
- The Windows viewer supports one existing or reopened window, video, input, resize, reconnect, a shortcut and mirrored app menus. No audio, desktop fallback, message database access, new Apple authentication or file transfer. Clipboard and notifications are separate opt-ins.
- Keep the native Windows title bar and the Mac toolbar. Use Wisp's window geometry and button rectangles to route the traffic lights to local close, minimize and maximize/restore. Use the selected app and stream for explicit Mac menu actions. Clear the menu on lock or disconnect.

## 1. Wisp: prove the host contract first

Base: Wisp `639d039`. Read `Sources/WispCommon/Protocol.swift`, `Sources/wisp/Viewer/Client.swift`, `Sources/wisp/Host/Host.swift` and `Sources/wisp/Host/Server.swift`. **No production host change is required by design for the first release.** Verify that assumption before adding commands.

- [ ] Check that no host is running. Build with `swift build -c release`. Use `WISP_NO_PROBE=1`, isolated `WISP_LOG_DIR`, `WISP_SUPPORT_DIR` and `WISP_SOCKET`, and private `WISP_PASTEBOARD` names per process. Use loopback only for automated tests.
- [ ] Start `.build/release/wisp send --synthetic 1600x1000 --codec h264`. In another terminal run `.build/release/wisp view 127.0.0.1 --snapshot out.png --open 2,3`. Require three valid images. Repeat with the default HEVC preference after stopping the first host. Record the actual codec from the frame flags.
- [ ] **Stop live video validation if the native viewer fails.** Earlier runs returned `OSStatus -12902` for both encoders, including outside the sandbox. Establish a working Mac encoder before diagnosing the Windows decoder. Continue offline tests independently.
- [ ] Add synthetic wire examples to `docs/testing.md` or a small fixture generator under `scripts/` using the Swift encoders. Include hello/ack, a window list, stream open/failure, input, a keyframe and a missing chunk with parity. Use invented names and synthetic pixels only. Keep the same expected bytes in iShareScreen tests. Never record real conversations.
- [ ] On a dedicated test Mac, verify that Messages appears in the list. Record its actual `WindowEntry.appKey`. Test `reopenApp` when running without a window and when quit. Check that a fresh list exposes the window without automatic following. If not, fix list refresh or reopen in `Host.swift` and rerun this check. Do not add a second launch protocol.

## 2. iShareScreen: connect and select one app

Base: `../iShareScreen` at `c25cc64`. Paths below are relative to that repository. Python module paths start at `src/isharescreen/`.

- [ ] Add `tests/test_wisp_protocol.py` and `tests/test_wisp_session.py` first. Use the Swift fixtures and a fake loopback host. Test fragmented and combined TCP reads, malformed lengths, unknown messages, refusal, version mismatch and failed opens on stream zero.
- [ ] Add `proxy/wisp/protocol.py` for big-endian v2 framing and payloads. Add `proxy/wisp/session.py` for connection state. Keep `proxy/session.py` and its Apple negotiation unchanged. In `cli.py`, dispatch a new `iss wisp --host <tailnet-name> --app <bundle-id>` command before any Apple credential check. Never try the other protocol after a failure.
- [ ] Send `hello` on TCP 7878. Initially advertise neither clipboard nor `followsNewWindows`. Validate `helloAck` before sending commands. Send `viewerScreen` in logical points with the backing scale. Send the session's UDP hello to port 7879 every second and track `helloEcho`. Pin the UDP peer to the connected host. Handle `refused` and host lock status explicitly.
- [ ] Request `windowList`. Match the exact bundle ID. Open the matching window with `openStream(windowID)`; never use zero as a fallback. If several match, let the user choose. If none match, send `reopenApp` once on explicit launch, then refresh the list for up to 10 seconds. Show a retry action on timeout. Do not treat a `pid:` key as a stable shortcut.
- [ ] Bind `streamOpened` to the requested window and verify the app identity before showing pixels or enabling input. Track `windowInfo`, `windowChrome` and `streamClosed`. Reject unrelated streams. Test missing apps, duplicate windows, changed IDs and exhausted stream slots. A failed selection must never show another app.

## 3. iShareScreen: display the window

- [ ] In `tests/test_wisp_video.py`, replay out-of-order, duplicated, missing, oversized and stale packets. Require bounded memory and no stale frame after reconnect. Test one loss repaired by parity, two losses requiring retransmission, and recovery with a fresh keyframe.
- [ ] Implement `proxy/wisp/video.py` against `RemoteStream` in Wisp's `Viewer/Client.swift`. Reassemble by stream and frame number. Validate counts and sizes before allocation. Mirror XOR recovery, TCP `nack`, expiry and `keyframeRequest`. Discard incomplete frames and reset decoder references after unrecoverable loss. Do not mistake an idle conversation for a dead video path.
- [ ] Parse `FrameTag`, flags, parameter sets and length-prefixed NAL units. Start with H.264, then support the host's default HEVC path. Feed complete access units to PyAV with the correct parameter sets. Test multiple slices per frame, resize and codec changes. Reuse `proxy/media/avc.py` and `hevc.py` only where compatible: their Apple-specific packet and tile assumptions do not define Wisp frames. Do not send Wisp packets through RTP/SRTP processing.
- [ ] In `frontend/desktop/app.py`, separate Apple session construction from reusable window and drawing code. Use `frontend/desktop/gpu.py` to draw one decoded surface. Keep network and decode work off the UI thread. Present the newest decoded frame and bound the queue. Disable Apple-only display, audio and session controls. Test with the packaged Windows viewer, including software decoding when hardware decoding is unavailable.

## 4. iShareScreen: control Messages safely

- [ ] Add `tests/test_wisp_input.py` and `proxy/wisp/input.py`. Route GLFW events before the RFB conversion in `frontend/desktop/keymap.py`. Wisp expects Mac virtual key codes and modifier flags, not X11 keysyms. Start with matching US layouts. Map common Windows copy, paste and select-all shortcuts to Command. Do not send both physical and character callbacks for one keystroke.
- [ ] Map pointer coordinates through the actual image rectangle to `0…65535`. Ignore clicks in letterboxing. Include click count, drag button and wheel position. Send wheel deltas in sixteenths of a line. Release held keys and buttons on focus loss. Disable input while locked, disconnected or awaiting the first valid frame. Never queue or replay text or Return across a reconnect.
- [ ] Debounce `resizeWindow` requests in logical points. Match request IDs to host geometry and use the returned size, not the requested size, for input. Verify sidebar selection and text insertion at 100%, 150% and 200% Windows scaling. Test an app minimum size and a moved or resized window.
- [ ] Use Wisp's synthetic input log to verify single delivery of clicks, Shift+Return, Return, shortcuts and scrolls. With consent, send one unique message to a test conversation. Check delivery exactly once. Test emoji through the Mac picker. Do not claim arbitrary Unicode or IME support from physical key mapping alone.

## 5. Windows launch and recovery

- [ ] In `gui/native_connect.py`, `gui/connect.py` and `gui/native_session.py`, add a distinct **Wisp remote app** choice. Request only the host and app. Skip password storage, Apple session selection and Apple negotiation. Test both command builders, including frozen worker arguments. Keep existing Apple profiles unchanged.
- [ ] Create a Windows shortcut targeting the packaged executable with the tested Wisp arguments. Save only the host and stable app key. Use a generic app title, not a conversation name. Verify pinning and relaunch on Windows. Check `packaging/windows/isharescreen.spec` for modules missed by the frozen build.
- [ ] After a transient disconnect, close old sockets and discard frame, input and decoder state. Retry after 1, 2, 4, 8 and 16 seconds, then offer manual retry. Get a new session and resolve the app again. Do not relaunch an intentionally closed app, steal another active viewer's connection or retry a refusal. Use a separate `probe` before automatic reconnect to check viewer occupancy.
- [ ] Closing the Windows viewer sends `closeStream`, not `windowAction(close)`. Cancel all retries. Verify that Messages remains open and Wisp restores placement after teardown. Show a lock notice until the Mac is unlocked locally. Clear displayed content on lock or disconnect.

## 6. Optional follow-up work

| Feature | Wisp host | iShareScreen viewer |
| --- | --- | --- |
| Clipboard | Reuse `Sources/wisp/Clipboard.swift` and v2 capability negotiation. | Adapt `proxy/local_clipboard.py`. Start with opt-in text only. Honor size limits, disable state and echo suppression. Use private test pasteboards only. |
| Messages-only access | Add an opt-in host policy in `App/HostWindow.swift` and `Host/Host.swift`. Enforce it on lists, icons, primary and explicit opens, reopen, menus, new windows, panels and side-channel input. Recheck ownership before capture and control. Disable clipboard and unrestricted actions in this mode. | Show the permitted app only. Test denied requests directly against the host. A filtered picker is not enforcement. A shared Mac login is still not an isolated account. |
| Windows notifications | First prove a reliable, permitted unread signal on the target Mac. A changed video frame does not prove message arrival. If viable, add an opt-in feature bit and generic event in `Sources/WispCommon/Protocol.swift` and `Host/Server.swift`. | Show a generic alert without sender or text. Deduplicate events and focus the existing window on click. If no reliable signal exists, omit alerts. Never inspect the Messages database or use screen OCR. |
| Additional windows | Reuse `followsNewWindows`, `newWindowHeld` and existing panel handling. | Keep one session. Allocate a decoder, input target and native window per stream. Test dialogs and independent close before enabling automatic following. |

## Release checks

- [ ] Run `make test` in iShareScreen. Verify the existing Apple Screen Sharing mode still connects. Build and test the Windows executable and MSI per `packaging/windows/README.md` on a clean PC.
- [ ] For Wisp changes, rerun the native loopback check. For input or freshness changes, run `scripts/e2e.sh` on a dedicated Mac. Update `docs/multi-window.md` with actual results and any wire additions. Never change display lifecycle queues or bypass `DisplayGate` for this feature.
- [ ] On the owner's test pair only, launch Messages from the shortcut, read, type, send, resize, disconnect, reconnect and close. Verify the physical Mac screen does not blank and no unrelated desktop appears. Check lock, denial and network loss. Record first-frame time, input-to-display delay, recovery time and decoder type without message content. Mark untested hardware paths explicitly.
