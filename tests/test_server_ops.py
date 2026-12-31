import json
import datetime
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from bot import server_ops
from bot import operation_lock


ROOT = pathlib.Path(__file__).resolve().parents[1]


class ServerOpsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.mc_dir = pathlib.Path(temp.name)
        self.compose = self.mc_dir / "docker-compose.yml"
        self.path_patch = mock.patch.object(server_ops, "MC_DIR", self.mc_dir)
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        lock_patch = mock.patch.object(server_ops, "OPERATION_LOCK",
                                      self.mc_dir / "operation.lock")
        lock_patch.start()
        self.addCleanup(lock_patch.stop)
        if os.name == "nt":
            fake_fcntl = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8,
                                               flock=lambda *_: None)
            fcntl_patch = mock.patch.dict(sys.modules, {"fcntl": fake_fcntl})
            fcntl_patch.start()
            self.addCleanup(fcntl_patch.stop)
            for name, value in (("O_NOFOLLOW", 0), ("O_NONBLOCK", 0),
                                ("O_CLOEXEC", 0), ("geteuid", lambda: 0)):
                patch = mock.patch.object(operation_lock.os, name, value, create=True)
                patch.start()
                self.addCleanup(patch.stop)
            check_patch = mock.patch.object(operation_lock, "_check_file")
            check_patch.start()
            self.addCleanup(check_patch.stop)

    @staticmethod
    def completed(stdout="", stderr="", code=0):
        return subprocess.CompletedProcess([], code, stdout, stderr)

    def test_status_distinguishes_absent_stopped_running(self):
        with mock.patch.object(server_ops.subprocess, "run") as execute:
            self.assertEqual(server_ops.run("server.status", {}),
                             {"ok": True, "result": {"installed": False, "running": False}})
            execute.assert_not_called()
            self.compose.write_text("services: {}\n", encoding="utf-8")
            execute.return_value = self.completed("")
            self.assertEqual(server_ops.run("server.status", {}),
                             {"ok": True, "result": {"installed": True, "running": False}})
            execute.return_value = self.completed("other\nminecraft-server\n")
            self.assertEqual(server_ops.run("server.status", {}),
                             {"ok": True, "result": {"installed": True, "running": True}})
            self.assertEqual(execute.call_args.args[0],
                             ["docker", "ps", "--format", "{{.Names}}"])

    def test_power_uses_fixed_argv_and_reports_real_post_state(self):
        self.compose.touch()
        for action, initial, compose_args, after, expected in (
            ("server.start", "", ["up", "-d"], "minecraft-server\n", True),
            ("server.stop", "minecraft-server\n", ["down"], "", False),
            ("server.restart", "minecraft-server\n", ["restart"], "minecraft-server\n", True),
        ):
            with self.subTest(action=action):
                with mock.patch.object(server_ops.subprocess, "run", side_effect=[
                    self.completed(initial), self.completed(), self.completed(after),
                ]) as execute:
                    self.assertEqual(server_ops.run(action, {}),
                                     {"ok": True, "result": {"running": expected}})
                    self.assertEqual([call.args[0] for call in execute.call_args_list],
                                     [["docker", "ps", "--format", "{{.Names}}"],
                                      ["docker", "compose", "-f", str(self.compose), *compose_args],
                                      ["docker", "ps", "--format", "{{.Names}}"]])
                    for call in execute.call_args_list:
                        self.assertNotIn("shell", call.kwargs)

    def test_invalid_power_transition_never_invokes_docker(self):
        self.compose.touch()
        for action, state in (("server.start", "minecraft-server\n"),
                              ("server.stop", ""), ("server.restart", "")):
            with self.subTest(action=action):
                with mock.patch.object(server_ops.subprocess, "run",
                                       return_value=self.completed(state)) as execute:
                    self.assertEqual(server_ops.run(action, {})["error"]["code"], "unavailable")
                    self.assertEqual(execute.call_count, 1)
        self.compose.unlink()
        with mock.patch.object(server_ops.subprocess, "run") as execute:
            self.assertEqual(server_ops.run("server.start", {})["error"]["code"],
                             "not_installed")
            execute.assert_not_called()

    def test_logs_are_bounded(self):
        self.compose.touch()
        with mock.patch.object(server_ops, "_capture_logs",
                               return_value=self.completed("first\nsecond\n")) as execute:
            self.assertEqual(server_ops.run("server.logs_recent", {"lines": 1}),
                             {"ok": True, "result": {"lines": ["second"]}})
            self.assertEqual(execute.call_args.args[0],
                             ["docker", "logs", "--tail", "1", "minecraft-server"])
        with mock.patch.object(server_ops, "_capture_logs",
                               return_value=self.completed("")) as execute:
            self.assertEqual(server_ops.run("server.logs_recent", {}),
                             {"ok": True, "result": {"lines": []}})
            self.assertEqual(execute.call_args.args[0][3], "100")

    def test_rcon_command_is_one_bounded_game_command_not_a_host_shell(self):
        self.compose.touch()
        with mock.patch.object(server_ops.subprocess, "run",
                               return_value=self.completed("minecraft-server\n")) as execute, \
             mock.patch.object(server_ops, "_capture_logs",
                               return_value=self.completed(
                                   "There are 0 of a max of 20 players online\n")) as capture:
            result = server_ops.run("console.execute_rcon", {"command": "list"})
            self.assertEqual(result, {"ok": True, "result": {
                "output": "There are 0 of a max of 20 players online"
            }})
            self.assertEqual(capture.call_args.args[0],
                             ["/bin/bash", server_ops.RCON_SCRIPT, "list"])
            self.assertNotIn("shell", capture.call_args.kwargs)
            self.assertEqual(execute.call_count, 1)
        with mock.patch.object(server_ops.subprocess, "run") as execute:
            for command in ("", " list", "list\nsay bad", "list\r", "x" * 513):
                with self.subTest(command=command[:20]):
                    self.assertEqual(server_ops.run(
                        "console.execute_rcon", {"command": command})["error"]["code"],
                        "bad_request")
            execute.assert_not_called()

    def test_player_actions_reject_invalid_names_before_docker_and_use_fixed_commands(self):
        self.compose.touch()
        with mock.patch.object(server_ops, "_rcon", return_value={
            "ok": True, "result": {"output": "Done"}
        }) as rcon:
            for action, args, command in (
                ("players.whitelist", {"operation": "add", "name": "Alex_1"}, "whitelist add Alex_1"),
                ("players.whitelist", {"operation": "remove", "name": "Alex_1"}, "whitelist remove Alex_1"),
                ("players.kick", {"name": "Alex_1"}, "kick Alex_1"),
                ("players.ban", {"name": "Alex_1"}, "ban Alex_1"),
            ):
                with self.subTest(action=action):
                    self.assertTrue(server_ops.run(action, args)["ok"])
                    self.assertEqual(rcon.call_args.args, (command,))
            count = rcon.call_count
            for action, args in (
                ("players.ban", {"name": "Alex;op @a"}),
                ("players.kick", {"name": "a"}),
                ("players.whitelist", {"operation": "on", "name": "Alex"}),
                ("players.whitelist", {"operation": "add", "name": "Alex", "extra": 1}),
                ("players.ban", {"name": "Alex\nstop"}),
                ("players.ban", {"name": "ééé"}),
            ):
                self.assertEqual(server_ops.run(action, args)["error"]["code"], "bad_request")
            self.assertEqual(rcon.call_count, count)

    def test_online_players_reports_real_list_or_unavailable(self):
        self.compose.touch()
        with mock.patch.object(server_ops, "_rcon", return_value={"ok": True, "result": {
            "output": "There are 2 of a max of 20 players online: Alex, Steve"
        }}) as rcon:
            self.assertEqual(server_ops.run("players.online", {}), {"ok": True, "result": {
                "online": 2, "max": 20, "names": ["Alex", "Steve"]
            }})
            self.assertEqual(rcon.call_args.args, ("list",))
        with mock.patch.object(server_ops, "_rcon", return_value={"ok": True, "result": {
            "output": "unknown server format"
        }}):
            self.assertEqual(server_ops.run("players.online", {})["error"]["code"], "unavailable")

    def test_metrics_label_container_resources_and_host_disk(self):
        self.compose.touch()
        readings = iter((
            self.completed('{"CPUPerc":"12.50%","MemUsage":"512MiB / 2GiB","MemPerc":"25.00%"}\n'),
            self.completed("2026-12-31T09:00:00Z\n"),
        ))
        with mock.patch.object(server_ops, "_running", return_value=True), \
             mock.patch.object(server_ops, "_capture_logs", side_effect=lambda *a, **kw: next(readings)) as capture, \
             mock.patch.object(shutil, "disk_usage",
                               return_value=types.SimpleNamespace(total=1000, used=400, free=600)) as disk, \
             mock.patch.object(server_ops, "_utcnow",
                               return_value=datetime.datetime(2026, 12, 31, 10, 0, tzinfo=datetime.timezone.utc)):
            result = server_ops.run("server.metrics", {})
        self.assertEqual(result, {"ok": True, "result": {
            "cpu_percent": "12.50%", "memory_usage": "512MiB / 2GiB",
            "memory_percent": "25.00%", "host_disk_used_bytes": 400,
            "host_disk_total_bytes": 1000, "uptime_seconds": 3600,
        }})
        self.assertEqual(capture.call_args_list[0].args[0],
                         ["docker", "stats", "--no-stream", "--format", "json", "minecraft-server"])
        self.assertEqual(capture.call_args_list[1].args[0],
                         ["docker", "inspect", "--format", "{{.State.StartedAt}}", "minecraft-server"])
        disk.assert_called_once_with(self.mc_dir)
        self.assertEqual(server_ops.run("server.metrics", {"path": "/etc"})["error"]["code"],
                         "bad_request")

    def test_metrics_unavailable_when_server_stops_or_docker_output_is_malformed(self):
        self.compose.touch()
        with mock.patch.object(server_ops, "_running", return_value=False) as running, \
             mock.patch.object(server_ops, "_capture_logs") as capture:
            self.assertEqual(server_ops.run("server.metrics", {})["error"]["code"], "unavailable")
            running.assert_called_once()
            capture.assert_not_called()
        with mock.patch.object(server_ops, "_running", return_value=True), \
             mock.patch.object(server_ops, "_capture_logs",
                               return_value=self.completed('{"CPUPerc":"oops"}\n')):
            self.assertEqual(server_ops.run("server.metrics", {})["error"]["code"], "unavailable")

    def test_stream_poll_returns_bounded_timestamped_lines_after_cursor(self):
        self.compose.touch()
        output = "2026-12-31T10:00:00.000000001Z [Server] Alex joined\n2026-12-31T10:00:00.000000002Z [Server] Alex left\n"
        with mock.patch.object(server_ops, "_running", return_value=True), \
             mock.patch.object(server_ops, "_capture_logs",
                               return_value=self.completed(output)) as capture:
            result = server_ops.run("server.logs_stream", {"since": "1798711200000000000"})
        self.assertEqual(result["result"]["lines"], [
            "[Server] Alex joined", "[Server] Alex left"])
        self.assertGreater(int(result["result"]["cursor"]), 1798711200000000000)
        self.assertEqual(capture.call_args.args[0][:5],
                         ["docker", "logs", "--timestamps", "--since", "1798711200.000000000"])
        with mock.patch.object(server_ops, "_capture_logs") as capture:
            for value in (-1, True, "1;stop", "1" * 20):
                self.assertEqual(server_ops.run("server.logs_stream", {"since": value})["error"]["code"],
                                 "bad_request")
            capture.assert_not_called()

    def test_stream_poll_keeps_distinct_lines_with_equal_nanosecond_timestamp(self):
        self.compose.touch()
        stamp = "2026-12-31T10:00:00.000000001Z"
        first = f"{stamp} first\n{stamp} second\n"
        next_batch = first + f"{stamp} third\n"
        with mock.patch.object(server_ops, "_running", return_value=True), \
             mock.patch.object(server_ops, "_capture_logs", side_effect=[
                 self.completed(first), self.completed(next_batch),
             ]) as capture:
            initial = server_ops.run("server.logs_stream", {"since": "1798711200000000000"})
            self.assertEqual(initial["result"]["lines"], ["first", "second"])
            followup = server_ops.run("server.logs_stream", {
                "since": initial["result"]["cursor"], "skip": initial["result"]["offset"],
            })
        self.assertEqual(followup["result"]["lines"], ["third"])
        self.assertEqual(followup["result"]["offset"], 3)
        self.assertEqual(capture.call_args.args[0][4], "1798711200.000000000")

    def test_stats_reuse_world_discovery_and_existing_parser(self):
        self.compose.touch()
        data = self.mc_dir / "data"
        stats = data / "village" / "stats"
        stats.mkdir(parents=True)
        (data / "server.properties").write_text("level-name=village\n", encoding="utf-8")
        player_id = "442088d4-d1e2-3417-b1cd-dea04af7f4f9"
        (stats / (player_id + ".json")).write_text(
            '{"stats":{"minecraft:custom":{"minecraft:deaths":2}}}', encoding="utf-8")
        (data / "usercache.json").write_text(
            '[{"uuid":"' + player_id + '","name":"Alex"}]', encoding="utf-8")
        result = server_ops.run("players.stats", {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["players"][0]["name"], "Alex")
        self.assertEqual(result["result"]["players"][0]["deaths"], 2)
        self.assertEqual(result["result"]["players"][0]["status"], "supported")
        (stats / (player_id + ".json")).unlink()
        self.assertEqual(server_ops.run("players.stats", {})["result"]["players"], [])
        stats.rmdir()
        self.assertEqual(server_ops.run("players.stats", {})["error"]["code"], "unavailable")

    def test_unknown_action_and_extra_args_rejected(self):
        self.compose.touch()
        bad = [
            ("server.wipe", {}),
            ("server.status", {"path": "/tmp/evil"}),
            ("server.start", {"command": "touch /tmp/evil"}),
            ("server.logs_recent", {"lines": "1; rm -rf /"}),
            ("server.logs_recent", {"lines": True}),
            ("server.logs_recent", {"lines": 0}),
            ("server.logs_recent", {"lines": 101}),
            ("server.logs_recent", {"lines": 1, "path": "/tmp/evil"}),
            ("server.status", []),
        ]
        with mock.patch.object(server_ops.subprocess, "run") as execute:
            for action, args in bad:
                with self.subTest(action=action, args=args):
                    self.assertEqual(server_ops.run(action, args)["error"]["code"], "bad_request")
            execute.assert_not_called()

    def test_unavailable_docker_and_failed_commands_do_not_claim_success(self):
        self.compose.touch()
        with mock.patch.object(server_ops.subprocess, "run",
                               side_effect=FileNotFoundError):
            self.assertEqual(server_ops.run("server.status", {})["error"]["code"], "unavailable")
        with mock.patch.object(server_ops.subprocess, "run", side_effect=[
            self.completed(""), self.completed(stderr="secret", code=1),
        ]):
            result = server_ops.run("server.start", {})
            self.assertEqual(result["error"]["code"], "operation_failed")
            self.assertNotIn("secret", str(result))
        with mock.patch.object(server_ops.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("docker", 1)):
            self.assertEqual(server_ops.run("server.status", {})["error"]["code"], "timeout")

    def test_cli_json_rejects_extra_positional_arguments(self):
        script = pathlib.Path(server_ops.__file__)
        completed = subprocess.run([sys.executable, str(script), "server.status", "1"],
                                   capture_output=True, text=True)
        self.assertEqual(json.loads(completed.stdout)["error"]["code"], "bad_request")
        self.assertNotEqual(completed.returncode, 0)

    @unittest.skipIf(os.name == "nt", "POSIX pipes required for Linux Docker capture")
    def test_huge_log_line_is_rejected_during_capture_and_process_is_reaped(self):
        self.compose.touch()
        original_popen = subprocess.Popen
        processes = []

        def launch(argv, **kwargs):
            self.assertEqual(argv, ["docker", "logs", "--tail", "1", "minecraft-server"])
            self.assertNotIn("shell", kwargs)
            process = original_popen(
                [sys.executable, "-c", "import os; os.write(1, b'x' * 1048576)"],
                **kwargs,
            )
            processes.append(process)
            return process

        with mock.patch.object(server_ops.subprocess, "Popen", side_effect=launch):
            result = server_ops.run("server.logs_recent", {"lines": 1})
        self.assertEqual(result["error"]["code"], "operation_failed")
        self.assertLess(len(json.dumps(result).encode("utf-8")), 1024)
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].poll())

    @unittest.skipIf(os.name == "nt", "POSIX pipes required for Linux Docker capture")
    def test_log_response_is_bounded_even_when_json_escapes_expand_it(self):
        self.compose.touch()
        original_popen = subprocess.Popen

        def launch(argv, **kwargs):
            return original_popen(
                [sys.executable, "-c", "import os; os.write(1, b'\\x01' * 13000)"],
                **kwargs,
            )

        with mock.patch.object(server_ops.subprocess, "Popen", side_effect=launch):
            result = server_ops.run("server.logs_recent", {"lines": 1})
        self.assertEqual(result["error"]["code"], "operation_failed")

    @unittest.skipIf(os.name == "nt", "POSIX pipes required for Linux Docker capture")
    def test_non_utf8_log_bytes_return_structured_json(self):
        self.compose.touch()
        original_popen = subprocess.Popen

        def launch(argv, **kwargs):
            return original_popen(
                [sys.executable, "-c", "import os; os.write(1, b'hello\\xff\\n')"],
                **kwargs,
            )

        with mock.patch.object(server_ops.subprocess, "Popen", side_effect=launch):
            result = server_ops.run("server.logs_recent", {"lines": 1})
        self.assertEqual(result, {"ok": True, "result": {"lines": ["hello\ufffd"]}})
        self.assertEqual(json.loads(json.dumps(result)), result)

    @unittest.skipIf(os.name == "nt", "POSIX pipes required for Linux Docker capture")
    def test_log_capture_timeout_kills_and_reaps_process(self):
        original_popen = subprocess.Popen
        processes = []

        def launch(argv, **kwargs):
            process = original_popen([sys.executable, "-c", "import time; time.sleep(10)"],
                                     **kwargs)
            processes.append(process)
            return process

        with mock.patch.object(server_ops.subprocess, "Popen", side_effect=launch):
            with self.assertRaises(subprocess.TimeoutExpired):
                server_ops._capture_logs(["docker", "logs", "--tail", "1",
                                         "minecraft-server"], timeout=0.1)
        self.assertIsNotNone(processes[0].poll())

    def test_decode_failure_is_a_structured_error_not_an_exception(self):
        self.compose.touch()
        failure = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte")
        with mock.patch.object(server_ops, "_capture_logs", side_effect=failure):
            result = server_ops.run("server.logs_recent", {"lines": 1})
        self.assertEqual(result["error"]["code"], "operation_failed")
        self.assertEqual(set(result), {"ok", "error"})

    @unittest.skipIf(os.name == "nt", "Bash integration requires the Ubuntu runtime")
    def test_shell_adapter_formats_fake_operations_and_rejects_bad_json(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        manager = (root / "scripts" / "manager.sh").read_text(encoding="utf-8")
        functions = manager.split("server_state() {", 1)[1].split(
            "check_bot_installed() {", 1
        )[0]
        formatter = 'command py -3 "$@"' if os.name == "nt" else 'command python3 "$@"'
        harness = (
            "server_state() {" + functions
            + 'python3() { if [ "$1" = "$BOT_CODE_DIR/server_ops.py" ]; then '
            + 'printf "%s" "$FAKE_RESPONSE"; else ' + formatter + '; fi; }\n'
            + 'BOT_CODE_DIR=/unused\n"$@"\n'
        )
        cases = (
            (["server_operation", "server.start"],
             '{"ok":true,"result":{"running":true}}', 0, "[✓] Server started."),
            (["server_operation", "server.stop"],
             '{"ok":true,"result":{"running":false}}', 0, "[✓] Server stopped."),
            (["server_operation", "server.restart"],
             '{"ok":true,"result":{"running":true}}', 0, "[✓] Server restarted."),
            (["server_operation", "server.logs_recent"],
             '{"ok":true,"result":{"lines":["line one","line two"]}}',
             0, "line one\nline two"),
            (["server_state"], '{"ok":true,"result":{"installed":false,"running":false}}',
             0, "absent"),
            (["server_state"], '{"ok":false,"error":{"code":"unavailable","message":"Offline"}}',
             0, "unavailable"),
            (["server_state"], "", 0, "unavailable"),
            (["server_state"], "{broken", 0, "unavailable"),
            (["server_operation", "server.start"],
             '{"ok":false,"error":{"code":"unavailable","message":"Offline"}}',
             1, "[-] Offline"),
            (["server_operation", "server.start"], "", 1,
             "Could not read Minecraft operation result"),
            (["server_operation", "server.start"], "{broken", 1,
             "Could not read Minecraft operation result"),
            (["server_operation", "server.start"], '{"ok":true,"result":{}}', 1,
             "Could not read Minecraft operation result"),
            (["server_operation", "server.start"],
             '{"ok":true,"result":{"running":"true"}}', 1,
             "Could not read Minecraft operation result"),
            (["server_operation", "server.stop"],
             '{"ok":true,"result":{"running":true}}', 1,
             "Could not read Minecraft operation result"),
            (["server_operation", "server.logs_recent"],
             '{"ok":true,"result":{"lines":["good",42]}}', 1,
             "Could not read Minecraft operation result"),
            (["server_state"],
             '{"ok":true,"result":{"installed":"false","running":false}}', 0,
             "unavailable"),
        )
        for call, fake, status, display in cases:
            with self.subTest(call=call, fake=fake):
                result = subprocess.run(["bash", "-c", harness, "--", *call], text=True,
                                        capture_output=True, env={**os.environ,
                                                                 "FAKE_RESPONSE": fake})
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(display, result.stdout)


class RconHelperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env.get("PATH", "")
        self.calls = self.root / "docker.calls"
        self.env["DOCKER_CALLS"] = str(self.calls)
        docker = self.bin / "docker"
        docker.write_text(
            "#!/bin/sh\nfor arg in \"$@\"; do printf '%s\n' \"$arg\" >> \"$DOCKER_CALLS\"; done\n"
            "if [ \"$1\" = exec ]; then echo Done; fi\n", encoding="utf-8")
        docker.chmod(0o755)

    def test_rcon_helper_passes_one_literal_game_command_not_a_host_shell(self):
        marker = self.root / "injected"
        result = subprocess.run(
            ["bash", str(ROOT / "scripts" / "rcon.sh"), f"say $(touch {marker})"],
            env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Done", result.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(self.calls.read_text(encoding="utf-8").splitlines(),
                         ["exec", "minecraft-server", "rcon-cli", f"say $(touch {marker})"])
        rejected = subprocess.run(
            ["bash", str(ROOT / "scripts" / "rcon.sh"), ""],
            env=self.env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(rejected.returncode, 0)

    def test_interactive_command_loop_uses_shared_rcon_helper(self):
        script = self.root / "command.sh"
        shutil.copyfile(ROOT / "scripts" / "command.sh", script)
        (self.root / "rcon.sh").write_text(
            "#!/bin/bash\nprintf 'rcon:%s\n' \"$1\"\n", encoding="utf-8")
        docker = self.bin / "docker"
        docker.write_text(
            "#!/bin/sh\nfor arg in \"$@\"; do printf '%s\\n' \"$arg\" >> \"$DOCKER_CALLS\"; done\n"
            "echo minecraft-server\n", encoding="utf-8")
        docker.chmod(0o755)
        result = subprocess.run(
            ["bash", str(script)], input="list\nquit\n", env=self.env,
            capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("rcon:list", result.stdout)
        self.assertNotIn("exec", self.calls.read_text(encoding="utf-8"))


class OperationCancellationTests(unittest.TestCase):
    def test_capture_logs_kills_subprocess_promptly_when_cancelled(self):
        cancel = threading.Event()
        token = server_ops.OPERATION_CANCEL.set(cancel)
        self.addCleanup(server_ops.OPERATION_CANCEL.reset, token)
        timer = threading.Timer(0.15, cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        with self.assertRaises(server_ops.OperationCancelled):
            server_ops._capture_logs(
                [sys.executable, "-c", "import time; time.sleep(10)"], timeout=10)
        self.assertLess(time.monotonic() - started, 2)

    def test_execute_kills_subprocess_promptly_when_cancelled(self):
        cancel = threading.Event()
        token = server_ops.OPERATION_CANCEL.set(cancel)
        self.addCleanup(server_ops.OPERATION_CANCEL.reset, token)
        timer = threading.Timer(0.15, cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        with self.assertRaises(server_ops.OperationCancelled):
            server_ops._execute(
                [sys.executable, "-c", "import time; time.sleep(10)"], timeout=10)
        self.assertLess(time.monotonic() - started, 2)

    def test_run_maps_cancellation_without_spawning(self):
        cancel = threading.Event()
        cancel.set()
        token = server_ops.OPERATION_CANCEL.set(cancel)
        self.addCleanup(server_ops.OPERATION_CANCEL.reset, token)
        with tempfile.TemporaryDirectory() as directory:
            mc = pathlib.Path(directory)
            (mc / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
            with mock.patch.object(server_ops, "MC_DIR", mc), \
                    mock.patch.object(server_ops.subprocess, "Popen") as popen:
                self.assertEqual(server_ops.run("server.logs_recent", {})["error"]["code"],
                                 "cancelled")
        popen.assert_not_called()
