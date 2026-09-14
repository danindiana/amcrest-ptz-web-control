import os
import subprocess
import requests
from flask import Flask, jsonify, request, Response, render_template

# CAMERA_HOST has no real default on purpose - point it at your own camera via
# ptz-control.env (copy ptz-control.env.example). The fallback below is a
# placeholder, not a working address.
CAMERA_HOST = os.environ.get("CAMERA_HOST", "192.168.1.100")
CAMERA_USER = os.environ["CAMERA_USER"]
CAMERA_PASS = os.environ["CAMERA_PASS"]
CAMERA_BASE = f"http://{CAMERA_HOST}"
CAMERA_RTSP_MAIN = f"rtsp://{CAMERA_USER}:{CAMERA_PASS}@{CAMERA_HOST}:554/cam/realmonitor?channel=1&subtype=0"

app = Flask(__name__)
auth = requests.auth.HTTPDigestAuth(CAMERA_USER, CAMERA_PASS)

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


def ptz_cgi(params, timeout=5):
    r = requests.get(f"{CAMERA_BASE}/cgi-bin/ptz.cgi", params=params, auth=auth, timeout=timeout)
    r.raise_for_status()
    return r.text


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
    body = request.get_json(force=True)
    direction = body.get("direction")
    action = body.get("action", "start")  # start | stop
    speed = clamp_speed(body.get("speed"))
    if direction not in DIRECTIONS:
        return jsonify({"error": f"unknown direction {direction}"}), 400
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
    body = request.get_json(force=True)
    direction = body.get("direction")  # in | out
    action = body.get("action", "start")
    speed = clamp_speed(body.get("speed"))
    code = "ZoomTele" if direction == "in" else "ZoomWide"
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
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def relay():
        try:
            while True:
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                yield chunk
        finally:
            proc.kill()
            proc.wait()

    return Response(
        relay(),
        content_type="multipart/x-mixed-replace; boundary=ffmpeg",
        direct_passthrough=True,
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
