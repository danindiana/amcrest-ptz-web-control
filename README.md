<p align="center">
  <img src="diagrams/logo.svg" alt="amcrest-ptz-web-control" width="640">
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-39ffe0?style=for-the-badge&labelColor=0b0f14"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-8f5cff?style=for-the-badge&labelColor=0b0f14">
  <img alt="Flask 3.1" src="https://img.shields.io/badge/flask-3.1-ff2ec4?style=for-the-badge&labelColor=0b0f14">
  <img alt="Platform: Linux" src="https://img.shields.io/badge/platform-linux-ffcb47?style=for-the-badge&labelColor=0b0f14">
</p>
<p align="center">
  <img alt="Camera: Amcrest/Dahua CGI" src="https://img.shields.io/badge/camera-Amcrest%2FDahua%20CGI-39ffe0?style=flat-square&labelColor=0b0f14">
  <img alt="Cloud required: no" src="https://img.shields.io/badge/cloud%20required-no-8f5cff?style=flat-square&labelColor=0b0f14">
  <img alt="PRs welcome" src="https://img.shields.io/badge/PRs-welcome-ff2ec4?style=flat-square&labelColor=0b0f14">
</p>

---

A small, self-hosted web app that gives you a proper pan/tilt/zoom control panel and a real live video feed for an Amcrest (Dahua-derived) PTZ camera — no cloud app, no vendor account, no NVR software. Point it at your camera's LAN IP and credentials, run it as a systemd service behind your own reverse proxy, and you get a clean dark-themed control page with an 8-way D-pad, zoom, adjustable speed, presets, and a genuinely live (not slideshow) video stream.

This exists because the stock Amcrest web UI is clunky, plugin-dependent, and awkward to reach reliably from a browser — and because getting *smooth, high-resolution, continuously-live* video out of one of these cameras turned out to involve chasing down three separate, unrelated bugs. Read on for the war story, or skip to [Quick start](#quick-start) if you just want it running.

## What it does

- **Live video**, not a slideshow — a real MJPEG stream, transcoded server-side from the camera's RTSP main feed via `ffmpeg`, at whatever resolution you've configured on the camera (720p by default in this setup; the camera we built this against maxes out at 1080p).
- **Full PTZ control** — 8-direction continuous pan/tilt, zoom in/out, up to 8 presets (goto + save), all with an adjustable speed percentage slider instead of a hardcoded rate.
- **Talks directly to the camera's own CGI API** (`ptz.cgi`, `snapshot.cgi`, `configManager.cgi`) over HTTP digest auth — nothing installed on the camera itself, nothing proprietary on the server side beyond Flask + ffmpeg.
- **Runs as a plain systemd service** behind your existing nginx (or any reverse proxy) — no Docker required, though nothing stops you from containerizing it.

## Screenshots

Real frames pulled straight from `/api/snapshot` on a live deployment — wide angle, a panned angle, and a zoomed-in detail shot (showing actual resolution/sharpness at 1280x720):

<p align="center">
  <img src="screenshots/camera-view-1.jpg" alt="Camera view - wide angle" width="360">
  <img src="screenshots/camera-view-2-panned.jpg" alt="Camera view - panned" width="360">
  <img src="screenshots/camera-view-3-zoomed.jpg" alt="Camera view - zoomed detail" width="360">
</p>

## Diagrams

See [`diagrams/`](diagrams/) for the full set — architecture, request flows, and three "lessons learned" diagrams covering the actual bugs this project ran into (below).

<p align="center">
  <img src="diagrams/01-architecture.svg" alt="System architecture" width="800">
</p>

## Quick start

```bash
git clone https://github.com/danindiana/amcrest-ptz-web-control.git
cd amcrest-ptz-web-control

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp ptz-control.env.example ptz-control.env
# edit ptz-control.env: CAMERA_HOST, CAMERA_USER, CAMERA_PASS

# dev run
CAMERA_HOST=... CAMERA_USER=... CAMERA_PASS=... python3 app.py
# -> http://127.0.0.1:5000/
```

For a real deployment, use the systemd unit and nginx snippet in [`deploy/`](deploy/) — see [Deploying for real](#deploying-for-real) below for why the nginx config has two separate server blocks.

## Architecture

```mermaid
flowchart LR
    Browser -->|controls, status, presets, zoom| N1[nginx :443<br/>HTTP/2 site<br/>/ptz/*]
    Browser -->|live video img stream| N2[nginx :8444<br/>HTTP/1.1 only<br/>/ptz-stream/*]
    N1 --> G[gunicorn<br/>4 workers, timeout=3600s]
    N2 --> G
    G --> F[Flask app.py<br/>PTZ control + relay]
    F -->|spawn per connection| FF[ffmpeg<br/>RTSP to MJPEG]
    F -->|ptz.cgi, snapshot.cgi<br/>digest auth| C[Amcrest camera<br/>CGI API + RTSP]
    FF -->|RTSP main stream| C
```

Full-size versions of this and nine more diagrams (request sequences, the bug write-ups below, credential flow, service topology) live in [`diagrams/`](diagrams/) as both `.svg` and `.png`.

## Lessons learned (the interesting part)

Getting from "camera has a web UI" to "smooth continuous live video with responsive controls" took three separate, unrelated bugs to track down. Each one is written up as its own diagram in [`diagrams/`](diagrams/) — summarized here:

### 1. `multipart/x-mixed-replace` silently stalls over HTTP/2

The live view uses the classic MJPEG-over-`<img>` trick: an endpoint that streams `multipart/x-mixed-replace`, and the browser just keeps swapping in each new JPEG frame. This works great over HTTP/1.1 — but **Chrome/Chromium has long-standing unreliable support for it over HTTP/2**. The stream would play a handful of frames, then silently go quiet. No error, no console warning — it just stopped.

Since HTTP/2 vs HTTP/1.1 is negotiated per-TCP-connection via ALPN, you can't selectively disable it for one `location` on a shared `listen 443 ssl http2` server block. The fix: a **second, dedicated nginx server block on its own port, HTTP/1.1-only** (no `http2` keyword), serving *just* the stream endpoint. Everything else (controls, status, presets) stays on the normal HTTP/2 site.

<p align="center"><img src="diagrams/04-http2-multipart-bug.svg" alt="HTTP/2 multipart bug diagram" width="600"></p>

### 2. gunicorn's default 30-second worker timeout kills long-lived streams

Even after fixing the HTTP/2 issue, the feed kept blinking off — this time roughly every 30-40 seconds. `journalctl` had the answer immediately:

```
[CRITICAL] WORKER TIMEOUT (pid:...)
```

Gunicorn's **sync worker only "checks in" with its master process between requests**, not while a single response is actively streaming. The default `--timeout 30` kills any worker that hasn't checked in for 30 seconds — including one that's happily relaying video the entire time. Fix: `--timeout 3600` on the gunicorn command line. Obvious in hindsight, invisible until you actually read the worker logs instead of just the network layer.

<p align="center"><img src="diagrams/05-gunicorn-worker-timeout.svg" alt="gunicorn worker timeout diagram" width="600"></p>

### 3. The camera's `configManager.cgi` needs the *complete* field set, not a patch

Trying to bump just the FPS and bitrate on one stream profile (`Encode[0].ExtraFormat[0].Video.FPS=25&...BitRate=1024`, two fields only) didn't just fail to apply — it **silently corrupted the profile**: `Compression` flipped from `H.264` to `MJPG`, `BitRate` collapsed to `9`, `FPS` became `10`, none of which were even in the request. Re-sending *all* the relevant fields together in one call (compression, bitrate control, bitrate, FPS, GOP, quality, profile, resolution, enable flag) fixed it cleanly.

The bigger lesson: **verify camera config changes against the actual stream** (`ffprobe` against the real RTSP feed), not just the config API's own readback — a "successful" readback isn't proof anything really changed, and in one case a setting that read back correctly still reverted after a camera reboot.

<p align="center"><img src="diagrams/06-configmanager-full-field-lesson.svg" alt="configManager full-field-set lesson diagram" width="600"></p>

### Side quest: does flipping `Telnet.Enable` actually open telnet?

Old forum posts (ipcamtalk, the Amcrest forum) suggested Amcrest's CGI API still carries a vestigial `Telnet.Enable` config flag inherited from the shared Dahua codebase, but that the actual telnet daemon was stripped out of Amcrest firmware builds. Tested it directly: flipped the flag (`OK`, readback confirms `true`), then checked — port 23 stayed **closed, actively refused**, both immediately and after a delay, with a full port sweep confirming no new listener appeared anywhere. Reverted the flag afterward. Old forum knowledge, confirmed correct on current firmware.

<p align="center"><img src="diagrams/10-telnet-dead-end.svg" alt="Telnet dead end diagram" width="600"></p>

## Deploying for real

1. Copy the app somewhere like `/opt/amcrest-ptz-web-control`, set up a venv, `pip install -r requirements.txt`.
2. Copy `ptz-control.env.example` → `ptz-control.env`, fill in your camera's real IP/user/password, `chmod 600` it. **Never commit this file.**
3. Install [`deploy/amcrest-ptz-web-control.service`](deploy/amcrest-ptz-web-control.service), adjusting the user and paths, then `systemctl enable --now amcrest-ptz-web-control`.
4. Add [`deploy/nginx-snippet.conf`](deploy/nginx-snippet.conf) to your nginx config — note it's **two blocks**, not one, per [Lesson #1](#1-multipartx-mixed-replace-silently-stalls-over-http2) above.

## Camera CGI reference (what this app actually calls)

| Endpoint | Purpose |
|---|---|
| `GET /cgi-bin/ptz.cgi?action=start\|stop&code=Up\|Down\|...&arg2=speed` | Continuous pan/tilt/zoom |
| `GET /cgi-bin/ptz.cgi?action=getStatus` | Current pan/tilt/zoom position |
| `GET /cgi-bin/ptz.cgi?action=start&code=GotoPreset\|SetPreset&arg2=id` | Presets |
| `GET /cgi-bin/snapshot.cgi?channel=1` | Single JPEG snapshot |
| `rtsp://user:pass@host:554/cam/realmonitor?channel=1&subtype=0` | Main RTSP stream (what gets transcoded to MJPEG for the live view) |

All authenticated via HTTP digest auth with the camera's admin credentials. This project doesn't touch ONVIF, RTMP, or the camera's proprietary port `37777` protocol — plain Dahua-style CGI was sufficient for everything here.

## What this isn't

- Not an NVR / recording solution — it's a control surface + live view, nothing more.
- Not camera-model-agnostic out of the box — built and tested against an Amcrest IP2M-853E (Ambarella S3LM SoC, Dahua-derived firmware). The CGI API is shared across a lot of Dahua-OEM'd cameras though, so it likely works with minimal changes on similar hardware.
- No authentication in front of the control page itself beyond whatever your reverse proxy provides — this is designed for a trusted LAN, not the open internet.

## License

MIT — see [LICENSE](LICENSE).
