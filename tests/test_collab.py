#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双机协作（指导页共享 + 「请松开」提示）的标准库 unittest。

覆盖：
  - 房间创建/快照/404；
  - 按键实例（pressId）上报与清洗；
  - 一条提示串行：未处理完拒绝第二条（409），结束后可发下一条；
  - 学生端判定对应的服务端状态机：shown->complied、sent->missed；
  - 试按结束/失焦作废把未完成提示收起（dismissed）；
  - HTTP 路由冒烟（创建/轮询/上报/409/404）。

运行：python3 -I tests/test_collab.py
"""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

TARGET = {
    "groupIndex": 0, "dots": [0], "label": "1",
    "bits": 0, "layoutId": 0, "swaps": 0,
    "keys": ["f"], "keySet": "f",
}


class RoomManagerLogicTests(unittest.TestCase):
    def setUp(self):
        self.rm = server.RoomManager()

    def test_create_and_get(self):
        room = self.rm.create_room(TARGET)
        self.assertRegex(room["id"], r"^[A-Za-z0-9]{8}$")
        self.assertEqual(room["target"]["keys"], ["f"])
        self.assertTrue(room["roundActive"])
        self.assertIsNone(room["openNudge"])
        self.assertTrue(room["canSend"])
        again = self.rm.get_room(room["id"], role="teacher")
        self.assertGreater(again["teacherSeen"], 0)

    def test_unknown_room_404(self):
        with self.assertRaises(server.RoomAPIError) as cm:
            self.rm.get_room("deadbeef")
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(server.RoomAPIError):
            self.rm.create_nudge("nope", "KeyF", "p1")

    def test_presence_keeps_press_instances(self):
        room = self.rm.create_room(TARGET)
        snap = self.rm.update_presence(room["id"], [
            {"code": "KeyF", "pressId": "r1-p1"},
            {"code": "KeyF", "pressId": "r1-p2"},  # 同码去重，保留第一条
            {"code": "KeyD", "pressId": "r1-p3"},
        ], True)
        held = {h["code"]: h["pressId"] for h in snap["presence"]["held"]}
        self.assertEqual(held, {"KeyF": "r1-p1", "KeyD": "r1-p3"})

    def test_presence_rejects_bad_code(self):
        room = self.rm.create_room(TARGET)
        with self.assertRaises(server.RoomAPIError):
            self.rm.update_presence(room["id"], [{"code": "../etc", "pressId": "p1"}], True)
        with self.assertRaises(server.RoomAPIError):
            self.rm.update_presence(room["id"], [{"code": "KeyF", "pressId": "x" * 100}], True)

    def test_serial_nudge_then_comply_allows_next(self):
        room = self.rm.create_room(TARGET)
        rid = room["id"]
        n1, snap = self.rm.create_nudge(rid, "KeyF", "r1-p1")
        self.assertEqual(n1["status"], "sent")
        self.assertFalse(snap["canSend"])
        # 一条没处理完 -> 第二条 409
        with self.assertRaises(server.RoomAPIError) as cm:
            self.rm.create_nudge(rid, "KeyF", "r1-p1")
        self.assertEqual(cm.exception.status, 409)
        # 学生确认那次按键仍按住 -> shown -> 松开 -> complied
        n, snap = self.rm.report_nudge(rid, n1["id"], "shown")
        self.assertEqual(n["status"], "shown")
        self.assertIsNotNone(n["shownAt"])
        # 非法/迟到的跃迁（shown 后又报 missed）幂等忽略，不改变状态
        n, _ = self.rm.report_nudge(rid, n1["id"], "missed")
        self.assertEqual(n["status"], "shown")
        n, snap = self.rm.report_nudge(rid, n1["id"], "complied")
        self.assertEqual(n["status"], "complied")
        self.assertIsNotNone(n["resolvedAt"])
        self.assertIsNone(snap["openNudge"])
        self.assertTrue(snap["canSend"])
        # 处理完后可以发下一条（同键新实例）
        n2, snap = self.rm.create_nudge(rid, "KeyF", "r1-p2")
        self.assertEqual(n2["id"], 2)
        self.assertEqual(n2["status"], "sent")

    def test_missed_path_for_release_then_repress(self):
        # 老师点的是 p1；学生收到时 p1 已结束（同键已是 p2）-> missed
        room = self.rm.create_room(TARGET)
        rid = room["id"]
        n, _ = self.rm.create_nudge(rid, "KeyF", "r1-p1")
        n2, snap = self.rm.report_nudge(rid, n["id"], "missed")
        self.assertEqual(n2["status"], "missed")
        self.assertEqual(n2["missReason"], "release-before-show")
        self.assertIsNotNone(n2["resolvedAt"])
        self.assertTrue(snap["canSend"])  # 错过也算处理完，可发下一条

    def test_round_end_dismisses_open_nudges(self):
        for reason in ("ended", "void"):
            rm = server.RoomManager()
            room = rm.create_room(TARGET)
            rm.create_nudge(room["id"], "KeyF", "p1")
            snap = rm.end_round(room["id"], reason)
            self.assertFalse(snap["roundActive"])
            self.assertEqual(snap["roundEndReason"], reason)
            self.assertEqual(snap["nudges"][0]["status"], "dismissed")
            self.assertEqual(snap["nudges"][0]["dismissReason"], reason)
            with self.assertRaises(server.RoomAPIError) as cm:
                rm.create_nudge(room["id"], "KeyF", "p2")
            self.assertEqual(cm.exception.status, 409)

        # shown 状态的提示在结束时同样收起
        rm = server.RoomManager()
        room = rm.create_room(TARGET)
        n, _ = rm.create_nudge(room["id"], "KeyD", "p9")
        rm.report_nudge(room["id"], n["id"], "shown")
        snap = rm.end_round(room["id"], "void")
        self.assertEqual(snap["nudges"][0]["status"], "dismissed")

    def test_late_comply_after_dismiss_is_idempotent(self):
        rm = server.RoomManager()
        room = rm.create_room(TARGET)
        n, _ = rm.create_nudge(room["id"], "KeyF", "p1")
        rm.end_round(room["id"], "ended")
        # 迟到的 complied 不报错、不复活
        n2, snap = rm.report_nudge(room["id"], n["id"], "complied")
        self.assertEqual(n2["status"], "dismissed")
        self.assertFalse(snap["roundActive"])


class RoomHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = server.AppState()
        handler = server.build_handler(cls.state)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def request(self, method, path, obj=None):
        data = json.dumps(obj).encode("utf-8") if obj is not None else None
        req = urllib.request.Request(
            self.url(path), data=data, method=method,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:  # noqa: F821
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_full_http_flow(self):
        status, body = self.request("POST", "/api/rooms", {"target": TARGET})
        self.assertEqual(status, 201, body)
        rid = body["roomId"]
        self.assertRegex(body["teacherPath"], r"^/t/[A-Za-z0-9]{8}$")

        status, room = self.request("GET", f"/api/rooms/{rid}?role=teacher")
        self.assertEqual(status, 200)
        self.assertEqual(room["target"]["keys"], ["f"])

        status, body = self.request("POST", f"/api/rooms/{rid}/presence", {
            "held": [{"code": "KeyF", "pressId": "r1-p1"}], "roundActive": True})
        self.assertEqual(status, 200)
        self.assertEqual(body["room"]["presence"]["held"][0]["pressId"], "r1-p1")

        status, body = self.request("POST", f"/api/rooms/{rid}/nudges",
                                    {"code": "KeyF", "pressId": "r1-p1"})
        self.assertEqual(status, 201, body)
        nid = body["nudge"]["id"]

        status, body = self.request("POST", f"/api/rooms/{rid}/nudges",
                                    {"code": "KeyF", "pressId": "r1-p1"})
        self.assertEqual(status, 409)

        status, body = self.request(
            "POST", f"/api/rooms/{rid}/nudges/{nid}/report", {"status": "shown"})
        self.assertEqual(status, 200)
        self.assertEqual(body["nudge"]["status"], "shown")
        status, body = self.request(
            "POST", f"/api/rooms/{rid}/nudges/{nid}/report", {"status": "complied"})
        self.assertEqual(status, 200)
        self.assertEqual(body["nudge"]["status"], "complied")

        status, body = self.request("POST", f"/api/rooms/{rid}/round-end",
                                    {"reason": "ended"})
        self.assertEqual(status, 200)
        self.assertFalse(body["room"]["roundActive"])

        # 友好老师页与静态资源可访问
        with urllib.request.urlopen(self.url(f"/t/{rid}"), timeout=5) as r:
            html = r.read().decode("utf-8")
            self.assertEqual(r.status, 200)
            self.assertIn("老师端", html)
        with urllib.request.urlopen(self.url("/teacher.js"), timeout=5) as r:
            self.assertIn("api/rooms", r.read().decode("utf-8"))
        status, body = self.request("GET", "/api/net-info")
        self.assertEqual(status, 200)
        self.assertIn("lanIps", body)

    def test_room_404_http(self):
        status, body = self.request("GET", "/api/rooms/nope1234")
        self.assertEqual(status, 404)
        self.assertIn("不存在", body["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
