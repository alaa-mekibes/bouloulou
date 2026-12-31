import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bot import dashboard_broker


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.uid = os.getuid()
        self.uid_patch = patch.object(dashboard_broker, "dashboard_uid", return_value=self.uid)
        self.uid_patch.start()
        self.addCleanup(self.uid_patch.stop)

    def request(self, action="server.status", args=None, version=1):
        return {"version": version, "action": action, "args": {} if args is None else args}

    def test_peer_uid_required_even_with_open_socket(self):
        with patch.object(dashboard_broker.server_ops, "run") as run:
            response = dashboard_broker.dispatch(self.request(), self.uid + 1)
        self.assertEqual(response["error"]["code"], "unauthorized_peer")
        run.assert_not_called()

    def test_unknown_action_rejected_without_dispatch(self):
        with patch.object(dashboard_broker.server_ops, "run") as run:
            response = dashboard_broker.dispatch(self.request("host.shell"), self.uid)
        self.assertEqual(response["error"]["code"], "bad_request")
        run.assert_not_called()

    def test_version_mismatch_fails_closed(self):
        with patch.object(dashboard_broker.server_ops, "run") as run:
            response = dashboard_broker.dispatch(self.request(version=6), self.uid)
        self.assertEqual(response["error"]["code"], "incompatible_version")
        run.assert_not_called()

    def test_console_requires_protocol_v2_and_one_valid_command(self):
        with patch.object(dashboard_broker.server_ops, "run", return_value={
            "ok": True, "result": {"output": "No players online"}
        }) as run:
            legacy = dashboard_broker.dispatch(
                self.request("console.execute_rcon", {"command": "list"}), self.uid)
            self.assertEqual(legacy["error"]["code"], "incompatible_version")
            run.assert_not_called()
            response = dashboard_broker.dispatch(
                self.request("console.execute_rcon", {"command": "list"}, version=2),
                self.uid)
            self.assertEqual(response, {"version": 2, "ok": True,
                                        "result": {"output": "No players online"}})
            run.assert_called_once_with("console.execute_rcon", {"command": "list"})
            for args in ({}, {"command": "list", "path": "/tmp"}, {"command": "list\nstop"}):
                self.assertEqual(dashboard_broker.dispatch(
                    self.request("console.execute_rcon", args, version=2),
                    self.uid)["error"]["code"], "bad_request")
            run.assert_called_once()

    def test_player_actions_are_v2_only_and_validate_names_before_dispatch(self):
        with patch.object(dashboard_broker.server_ops, "run", return_value={
            "ok": True, "result": {"output": "Done"}
        }) as run:
            request = self.request("players.kick", {"name": "Alex"}, version=1)
            self.assertEqual(dashboard_broker.dispatch(request, self.uid)["error"]["code"],
                             "incompatible_version")
            run.assert_not_called()
            for action, args in (
                ("players.online", {}),
                ("players.whitelist", {"operation": "add", "name": "Alex"}),
                ("players.kick", {"name": "Alex"}),
                ("players.ban", {"name": "Alex"}),
            ):
                self.assertTrue(dashboard_broker.dispatch(
                    self.request(action, args, version=2), self.uid)["ok"])
            self.assertEqual(run.call_count, 4)
            for action, args in (
                ("players.whitelist", {"operation": "on", "name": "Alex"}),
                ("players.kick", {"name": "Alex;stop"}),
                ("players.ban", {"name": "Alex", "reason": "hi"}),
                ("players.online", {"path": "/root"}),
            ):
                self.assertEqual(dashboard_broker.dispatch(
                    self.request(action, args, version=2), self.uid)["error"]["code"],
                    "bad_request")
            self.assertEqual(run.call_count, 4)

    def test_metrics_are_v2_only_and_do_not_accept_paths(self):
        with patch.object(dashboard_broker.server_ops, "run", return_value={
            "ok": True, "result": {"cpu_percent": "1.00%"}
        }) as run:
            self.assertEqual(dashboard_broker.dispatch(
                self.request("server.metrics"), self.uid)["error"]["code"],
                "incompatible_version")
            self.assertEqual(dashboard_broker.dispatch(
                self.request("server.metrics", version=2), self.uid)["result"],
                {"cpu_percent": "1.00%"})
            self.assertEqual(dashboard_broker.dispatch(
                self.request("server.metrics", {"path": "/etc"}, version=2),
                self.uid)["error"]["code"], "bad_request")
            run.assert_called_once_with("server.metrics", {})

    def test_log_stream_poll_requires_v2_and_bounded_cursor(self):
        with patch.object(dashboard_broker.server_ops, "run", return_value={
            "ok": True, "result": {"cursor": "100", "lines": []}
        }) as run:
            self.assertEqual(dashboard_broker.dispatch(self.request(
                "server.logs_stream", {"since": "10"}), self.uid)["error"]["code"],
                "incompatible_version")
            self.assertTrue(dashboard_broker.dispatch(self.request(
                "server.logs_stream", {"since": "10"}, version=2), self.uid)["ok"])
            self.assertTrue(dashboard_broker.dispatch(self.request(
                "server.logs_stream", {"since": "10", "skip": 2}, version=2), self.uid)["ok"])
            for since in (True, -1, "10;stop", "1" * 20):
                self.assertEqual(dashboard_broker.dispatch(self.request(
                    "server.logs_stream", {"since": since}, version=2),
                    self.uid)["error"]["code"], "bad_request")
            for skip in (-1, True, 101, "2"):
                self.assertEqual(dashboard_broker.dispatch(self.request(
                    "server.logs_stream", {"since": "10", "skip": skip}, version=2),
                    self.uid)["error"]["code"], "bad_request")
            self.assertEqual(run.call_count, 2)

    def test_invalid_args_or_oversize_request_rejected(self):
        with patch.object(dashboard_broker.server_ops, "run") as run:
            for req in (
                self.request(args={"path": "/tmp/foo"}),
                self.request("server.logs_recent", {"lines": True}),
                self.request("server.logs_recent", {"lines": 101}),
                self.request("server.stop", {"confirm": True}),
                dict(self.request(), extra=1),
            ):
                with self.subTest(req=req):
                    self.assertEqual(dashboard_broker.dispatch(req, self.uid)["error"]["code"],
                                     "bad_request")
            self.assertEqual(dashboard_broker.decode_request(b"x" * 16385)["error"]["code"],
                             "bad_request")
        run.assert_not_called()

    def test_valid_dispatch_wraps_shared_result_once(self):
        with patch.object(dashboard_broker.server_ops, "run", return_value={
            "ok": True, "result": {"installed": False, "running": False}
        }) as run:
            response = dashboard_broker.dispatch(self.request(), self.uid)
        self.assertEqual(response, {"version": 1, "ok": True,
                                    "result": {"installed": False, "running": False}})
        run.assert_called_once_with("server.status", {})

    def test_duplicate_json_keys_and_boolean_version_are_rejected(self):
        with patch.object(dashboard_broker.server_ops, "run") as run:
            request = dashboard_broker.decode_request(
                b'{"version":1,"version":1,"action":"server.status","args":{}}')
            self.assertEqual(request["error"]["code"], "bad_request")
            self.assertEqual(dashboard_broker.dispatch(self.request(version=True), self.uid)[
                "error"]["code"], "incompatible_version")
        run.assert_not_called()


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux peer credentials required")
class SocketTests(unittest.TestCase):
    def test_slow_operation_does_not_block_other_authorized_client(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broker.sock"
            ready, stop, entered, release = (threading.Event() for _ in range(4))

            def operation(action, args):
                if action == "server.logs_recent":
                    entered.set()
                    release.wait(2)
                return {"ok": True, "result": {"running": True}}

            with patch.object(dashboard_broker.os, "chown"), \
                    patch.object(dashboard_broker.os, "geteuid", return_value=0), \
                    patch.object(dashboard_broker.grp, "getgrnam",
                                 return_value=SimpleNamespace(gr_gid=os.getgid())), \
                    patch.object(dashboard_broker, "dashboard_uid", return_value=os.getuid()), \
                    patch.object(dashboard_broker.server_ops, "run", side_effect=operation):
                thread = threading.Thread(target=dashboard_broker.serve, args=(path,),
                                          kwargs={"ready": ready, "stop": stop}, daemon=True)
                thread.start()
                self.assertTrue(ready.wait(2))
                try:
                    with socket.socket(socket.AF_UNIX) as slow:
                        slow.settimeout(3)
                        slow.connect(str(path))
                        slow.sendall(b'{"version":1,"action":"server.logs_recent","args":{}}\n')
                        self.assertTrue(entered.wait(1))
                        with socket.socket(socket.AF_UNIX) as quick:
                            quick.settimeout(0.5)
                            quick.connect(str(path))
                            quick.sendall(b'{"version":1,"action":"server.status","args":{}}\n')
                            self.assertTrue(json.loads(quick.recv(4096))["ok"])
                finally:
                    release.set()
                    stop.set()
                    thread.join(3)
                self.assertFalse(thread.is_alive())

    def test_malformed_scalar_does_not_stop_listener(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broker.sock"
            ready, stop = threading.Event(), threading.Event()
            with patch.object(dashboard_broker.os, "chown"), \
                    patch.object(dashboard_broker.os, "geteuid", return_value=0), \
                    patch.object(dashboard_broker.grp, "getgrnam",
                                 return_value=SimpleNamespace(gr_gid=os.getgid())), \
                    patch.object(dashboard_broker, "dashboard_uid", return_value=os.getuid()), \
                    patch.object(dashboard_broker.server_ops, "run",
                                 return_value={"ok": True, "result": {"installed": False,
                                                                       "running": False}}) as run:
                thread = threading.Thread(target=dashboard_broker.serve, args=(path,),
                                          kwargs={"ready": ready, "stop": stop}, daemon=True)
                thread.start()
                try:
                    self.assertTrue(ready.wait(3))
                    for payload in (b"null", b"17", b"true", b"[]"):
                        with self.subTest(payload=payload), socket.socket(socket.AF_UNIX) as client:
                            client.settimeout(1)
                            client.connect(str(path))
                            client.sendall(payload + b"\n")
                            self.assertEqual(json.loads(client.recv(4096))["error"]["code"],
                                             "bad_request")
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(1)
                        client.connect(str(path))
                        client.sendall(b'{"version":1,"action":"server.status","args":{}}\n')
                        self.assertTrue(json.loads(client.recv(4096))["ok"])
                    run.assert_called_once_with("server.status", {})
                finally:
                    stop.set()
                    thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_wire_fields_cannot_bypass_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broker.sock"
            ready, stop = threading.Event(), threading.Event()
            with patch.object(dashboard_broker.os, "chown"), \
                    patch.object(dashboard_broker.os, "geteuid", return_value=0), \
                    patch.object(dashboard_broker.grp, "getgrnam",
                                 return_value=SimpleNamespace(gr_gid=os.getgid())), \
                    patch.object(dashboard_broker, "dashboard_uid", return_value=os.getuid()), \
                    patch.object(dashboard_broker.server_ops, "run",
                                 return_value={"ok": True, "result": {"running": False}}) as run:
                thread = threading.Thread(target=dashboard_broker.serve, args=(path,),
                                          kwargs={"ready": ready, "stop": stop}, daemon=True)
                thread.start()
                try:
                    self.assertTrue(ready.wait(3))
                    cases = (
                        (b'{"version":1,"ok":true,"result":{}}', "bad_request"),
                        (b'{"version":1,"action":"server.status","args":{},"ok":true}',
                         "bad_request"),
                        (b'{"version":1,"args":{}}', "bad_request"),
                        (b'{"version":6,"action":"server.status","args":{}}',
                         "incompatible_version"),
                    )
                    for payload, code in cases:
                        with self.subTest(payload=payload), socket.socket(socket.AF_UNIX) as client:
                            client.settimeout(1)
                            client.connect(str(path))
                            client.sendall(payload + b"\n")
                            response = json.loads(client.recv(4096))
                            self.assertFalse(response["ok"])
                            self.assertEqual(response["error"]["code"], code)
                    run.assert_not_called()
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(1)
                        client.connect(str(path))
                        client.sendall(b'{"version":1,"action":"server.status","args":{}}\n')
                        self.assertTrue(json.loads(client.recv(4096))["ok"])
                    run.assert_called_once_with("server.status", {})
                finally:
                    stop.set()
                    thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_client_disconnect_cancels_running_read_only_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broker.sock"
            ready, stop, entered, cancelled = (threading.Event() for _ in range(4))

            def operation(action, args):
                cancel = dashboard_broker.server_ops.OPERATION_CANCEL.get()
                self.assertIsNotNone(cancel)
                entered.set()
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if cancel.is_set():
                        cancelled.set()
                        return {"ok": False, "error": {
                            "code": "cancelled", "message": "Request was cancelled."}}
                    time.sleep(0.02)
                return {"ok": True, "result": {"lines": []}}

            with patch.object(dashboard_broker.os, "chown"), \
                    patch.object(dashboard_broker.os, "geteuid", return_value=0), \
                    patch.object(dashboard_broker.grp, "getgrnam",
                                 return_value=SimpleNamespace(gr_gid=os.getgid())), \
                    patch.object(dashboard_broker, "dashboard_uid", return_value=os.getuid()), \
                    patch.object(dashboard_broker.server_ops, "run", side_effect=operation):
                thread = threading.Thread(target=dashboard_broker.serve, args=(path,),
                                          kwargs={"ready": ready, "stop": stop}, daemon=True)
                thread.start()
                try:
                    self.assertTrue(ready.wait(2))
                    with socket.socket(socket.AF_UNIX) as client:
                        client.connect(str(path))
                        client.sendall(
                            b'{"version":2,"action":"server.logs_stream","args":{"since":"10"}}\n')
                        self.assertTrue(entered.wait(2))
                    self.assertTrue(cancelled.wait(2))
                finally:
                    stop.set()
                    thread.join(3)
                self.assertFalse(thread.is_alive())

    def test_slow_trickle_expires_total_deadline_and_next_client_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broker.sock"
            ready, stop = threading.Event(), threading.Event()
            with patch.object(dashboard_broker.os, "chown"), \
                    patch.object(dashboard_broker.os, "geteuid", return_value=0), \
                    patch.object(dashboard_broker.grp, "getgrnam",
                                 return_value=SimpleNamespace(gr_gid=os.getgid())), \
                    patch.object(dashboard_broker, "dashboard_uid", return_value=os.getuid()), \
                    patch.object(dashboard_broker, "READ_TIMEOUT", 0.12), \
                    patch.object(dashboard_broker.server_ops, "run",
                                 return_value={"ok": True, "result": {"running": False}}) as run:
                thread = threading.Thread(target=dashboard_broker.serve, args=(path,),
                                          kwargs={"ready": ready, "stop": stop}, daemon=True)
                thread.start()
                try:
                    self.assertTrue(ready.wait(3))
                    with socket.socket(socket.AF_UNIX) as slow:
                        slow.settimeout(1)
                        slow.connect(str(path))
                        slow.sendall(b" ")
                        started = time.monotonic()
                        for _ in range(5):
                            time.sleep(0.04)
                            try:
                                slow.sendall(b" ")
                            except BrokenPipeError:
                                break
                        self.assertEqual(json.loads(slow.recv(4096))["error"]["code"],
                                         "timeout")
                        self.assertLess(time.monotonic() - started, 0.3)
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(1)
                        client.connect(str(path))
                        client.sendall(b'{"version":1,"action":"server.status","args":{}}\n')
                        self.assertTrue(json.loads(client.recv(4096))["ok"])
                    run.assert_called_once_with("server.status", {})
                finally:
                    stop.set()
                    thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_permissions_and_untrusted_uid_without_root(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broker.sock"
            ready = threading.Event()
            stop = threading.Event()
            # Root/group ownership is verified at installation; only chown is
            # stubbed in this unprivileged fixture, not chmod or SO_PEERCRED.
            with patch.object(dashboard_broker.os, "chown") as chown, \
                    patch.object(dashboard_broker.os, "geteuid", return_value=0), \
                    patch.object(dashboard_broker.grp, "getgrnam",
                                 return_value=SimpleNamespace(gr_gid=os.getgid())), \
                    patch.object(dashboard_broker, "dashboard_uid",
                                 return_value=os.getuid() + 1), \
                    patch.object(dashboard_broker.server_ops, "run") as run:
                thread = threading.Thread(target=dashboard_broker.serve,
                                          args=(path,), kwargs={"ready": ready, "stop": stop})
                thread.start()
                try:
                    self.assertTrue(ready.wait(3))
                    self.assertEqual(path.stat().st_mode & 0o777, 0o660)
                    self.assertEqual(chown.call_count, 1)
                    os.chmod(path, 0o666)
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(3)
                        client.connect(str(path))
                        client.sendall(b'{"version":1,"action":"server.status","args":{}}\n')
                        response = json.loads(client.recv(4096))
                    self.assertEqual(response["error"]["code"], "unauthorized_peer")
                    run.assert_not_called()
                finally:
                    stop.set()
                    thread.join(3)
                self.assertFalse(thread.is_alive())

    def test_oversized_wire_request_does_not_call_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broker.sock"
            ready = threading.Event()
            stop = threading.Event()
            with patch.object(dashboard_broker.os, "chown"), \
                    patch.object(dashboard_broker.os, "geteuid", return_value=0), \
                    patch.object(dashboard_broker.grp, "getgrnam",
                                 return_value=SimpleNamespace(gr_gid=os.getgid())), \
                    patch.object(dashboard_broker, "dashboard_uid", return_value=os.getuid()), \
                    patch.object(dashboard_broker.server_ops, "run") as run:
                thread = threading.Thread(target=dashboard_broker.serve,
                                          args=(path,), kwargs={"ready": ready, "stop": stop})
                thread.start()
                try:
                    self.assertTrue(ready.wait(3))
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(3)
                        client.connect(str(path))
                        client.sendall(b"x" * 16385 + b"\n")
                        response = json.loads(client.recv(4096))
                    self.assertEqual(response["error"]["code"], "bad_request")
                    run.assert_not_called()
                finally:
                    stop.set()
                    thread.join(3)
                self.assertFalse(thread.is_alive())
