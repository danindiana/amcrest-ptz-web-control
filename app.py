import os
import subprocess
import threading
from urllib.parse import quote

import requests
from flask import Flask, jsonify, request, Response, render_template

# CAMERA_HOST has no real default on purpose - point it at your own camera via
# ptz-control.env (copy ptz-control.env.example). The fallback below is a
# placeholder, not a working address.
CAMERA_HOST = os.environ.get("CAMERA_HOST", "192.168.1.100")
CAMERA_USER = os.environ["CAMERA_USER"]
CAMERA_PASS = os.environ["CAMERA_PASS"]
CAMERA_BASE = f"http://{CAMERA_HOST}"
CAMERA_RTSP_MAIN = (
    f"rtsp://{quote(CAMERA_USER, safe='')}:{quote(CAMERA_PASS, safe='')}@{CAMERA_HOST}:554"
    "/cam/realmonitor?channel=1&subtype=0"
)
MAX_STREAMS = int(os.environ.get("MAX_STREAMS", "4"))

app = Flask(__name__)
auth = requests.auth.HTTPDigestAuth(CAMERA_USER, CAMERA_PASS)
_stream_slots = threading.Semaphore(MAX_STREAMS)

# Dahua/Amcrest ptz.cgi "code" values for continuous move directions.
DIRECTIONS = {
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "upleft": "LeftUp",
    "upright": "RightUp",
    "downleft": "LeftDown",
    "downright": "RightDown",
}
ZOOM_DIRECTIONS = {"in": "ZoomTele", "out": "ZoomWide"}
VALID_ACTIONS = {"start", "stop"}


def ptz_cgi(params, timeout=5):
    r = requests.get(f"{CAMERA_BASE}/cgi-bin/ptz.cgi", params=params, auth=auth, timeout=timeout)
    r.raise_for_status()
    return r.text


def _json_object():
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        return None
    return body


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/status")
def status():
    text = ptz_cgi({"action": "getStatus"})
    data = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    return jsonify(data)


def clamp_speed(value, default=3):
    try:
        speed = int(value)
    except (TypeError, ValueError):
        speed = default
    return max(1, min(255, speed))


@app.post("/api/move")
def move():
    body = _json_object()
    if body is None:
        return jsonify({"error": "request body must be a JSON object"}), 400
    direction = body.get("direction")
    action = body.get("action", "start")
    speed = clamp_speed(body.get("speed"))
    if direction not in DIRECTIONS:
        return jsonify({"error": f"unknown direction {direction!r}"}), 400
    if action not in VALID_ACTIONS:
        return jsonify({"error": f"invalid action {action!r} (expected 'start' or 'stop')"}), 400
    code = DIRECTIONS[direction]
    params = {
        "action": action,
        "channel": 1,
        "code": code,
        "arg1": 0,
        "arg2": speed,
        "arg3": 0,
    }
    text = ptz_cgi(params)
    return jsonify({"ok": "OK" in text or text.strip() == "", "raw": text})


@app.post("/api/zoom")
def zoom():
    body = _json_object()
    if body is None:
        return jsonify({"error": "request body must be a JSON object"}), 400
    direction = body.get("direction")  # in | out
    action = body.get("action", "start")
    speed = clamp_speed(body.get("speed"))
    if direction not in ZOOM_DIRECTIONS:
        return jsonify({"error": f"unknown zoom direction {direction!r} (expected 'in' or 'out')"}), 400
    if action not in VALID_ACTIONS:
        return jsonify({"error": f"invalid action {action!r} (expected 'start' or 'stop')"}), 400
    code = ZOOM_DIRECTIONS[direction]
    params = {
        "action": action,
        "channel": 1,
        "code": code,
        "arg1": 0,
        "arg2": speed,
        "arg3": 0,
    }
    text = ptz_cgi(params)
    return jsonify({"ok": "OK" in text or text.strip() == "", "raw": text})


@app.post("/api/preset/<int:preset_id>/goto")
def preset_goto(preset_id):
    if not (1 <= preset_id <= 255):
        return jsonify({"error": "preset_id must be 1..255"}), 400
    params = {
        "action": "start",
        "channel": 1,
        "code": "GotoPreset",
        "arg1": 0,
        "arg2": preset_id,
        "arg3": 0,
    }
    text = ptz_cgi(params)
    return jsonify({"ok": True, "raw": text})


@app.post("/api/preset/<int:preset_id>/set")
def preset_set(preset_id):
    if not (1 <= preset_id <= 255):
        return jsonify({"error": "preset_id must be 1..255"}), 400
    params = {
        "action": "start",
        "channel": 1,
        "code": "SetPreset",
        "arg1": 0,
        "arg2": preset_id,
        "arg3": 0,
    }
    text = ptz_cgi(params)
    return jsonify({"ok": True, "raw": text})


@app.get("/api/snapshot")
def snapshot():
    r = requests.get(
        f"{CAMERA_BASE}/cgi-bin/snapshot.cgi",
        params={"channel": 1},
        auth=auth,
        timeout=8,
    )
    r.raise_for_status()
    return Response(r.content, mimetype="image/jpeg")


@app.get("/api/stream")
def stream():
    if not _stream_slots.acquire(blocking=False):
        return jsonify({"error": "too many active video streams"}), 503

    # The camera's own mjpg/video.cgi endpoint only offers a low-res sub-stream,
    # and is flaky about its encoder profile persisting (see README - "Lessons
    # learned" for the full story). Instead, pull the RTSP main stream (set to
    # whatever resolution you've configured on the camera, e.g. 1280x720) and
    # transcode it to MJPEG ourselves with ffmpeg.
    cmd = [
        "ffmpeg",
        "-rtsp_transport", "tcp",
        "-i", CAMERA_RTSP_MAIN,
        "-f", "mpjpeg",
        "-an",
        "-r", "10",
        "-q:v", "8",
        "-fflags", "nobuffer",
        "pipe:1",
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError as exc:
        _stream_slots.release()
        return jsonify({"error": f"failed to launch ffmpeg: {exc}"}), 500

    def relay():
        try:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except OSError:
                pass
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
            _stream_slots.release()

    return Response(
        relay(),
        content_type="multipart/x-mixed-replace; boundary=ffmpeg",
        direct_passthrough=True,
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
