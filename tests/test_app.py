#!/usr/bin/env python3
"""Unit tests for Amcrest PTZ Web Control API validation and URL encoding."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

# Configure credentials containing URL-special characters before importing app
os.environ["CAMERA_HOST"] = "192.0.2.10"
os.environ["CAMERA_USER"] = "admin"
os.environ["CAMERA_PASS"] = "p@ss:w/rd#1*"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as ptz_app  # noqa: E402


class PtzAppTests(unittest.TestCase):
    def setUp(self):
        self.client = ptz_app.app.test_client()

    def test_rtsp_url_percent_encodes_special_password_chars(self):
        self.assertIn("rtsp://admin:p%40ss%3Aw%2Frd%231%2A@192.0.2.10:554/", ptz_app.CAMERA_RTSP_MAIN)

    def test_clamp_speed(self):
        self.assertEqual(ptz_app.clamp_speed(-5), 1)
        self.assertEqual(ptz_app.clamp_speed(999), 255)
        self.assertEqual(ptz_app.clamp_speed("bad"), 3)
        self.assertEqual(ptz_app.clamp_speed(None), 3)

    def test_move_rejects_invalid_body_direction_and_action(self):
        self.assertEqual(self.client.post("/api/move", data="not-json", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post("/api/move", json=["not", "dict"]).status_code, 400)
        self.assertEqual(self.client.post("/api/move", json={"direction": "sideways"}).status_code, 400)
        self.assertEqual(self.client.post("/api/move", json={"direction": "up", "action": "nuke"}).status_code, 400)

    def test_zoom_rejects_invalid_direction_and_action(self):
        self.assertEqual(self.client.post("/api/zoom", json={"direction": "bogus"}).status_code, 400)
        self.assertEqual(self.client.post("/api/zoom", json={"direction": "in", "action": "bad"}).status_code, 400)
        with mock.patch.object(ptz_app, "ptz_cgi", return_value="OK") as m:
            resp = self.client.post("/api/zoom", json={"direction": "in", "action": "start", "speed": 5})
            self.assertEqual(resp.status_code, 200)
            m.assert_called_once()
            self.assertEqual(m.call_args[0][0]["code"], "ZoomTele")

    def test_preset_validates_range(self):
        self.assertEqual(self.client.post("/api/preset/0/goto").status_code, 400)
        self.assertEqual(self.client.post("/api/preset/256/set").status_code, 400)
        with mock.patch.object(ptz_app, "ptz_cgi", return_value="OK"):
            self.assertEqual(self.client.post("/api/preset/1/goto").status_code, 200)
            self.assertEqual(self.client.post("/api/preset/255/set").status_code, 200)


if __name__ == "__main__":
    unittest.main()
