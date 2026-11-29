#!/usr/bin/env python3
"""Log flood fixes: console filter, RCON reuse/batching, shared list snapshot, log throttling."""
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"
sys.path.insert(0, str(LIB))

import console_filter  # noqa: E402
import player_model  # noqa: E402
import rcon_client  # noqa: E402


def tmp_dir():
    root = ROOT / ".hasec-tmp"
    root.mkdir(exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="log-flut-", dir=root))


class FakeRconServer:
    """Minimal RCON server; counts accepted connections and received commands."""

    def __init__(self, password="pw"):
        self.password, self.connections, self.commands = password, 0, []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(5)
        self.port = self.listener.getsockname()[1]
        self.drop_next = False
        threading.Thread(target=self.serve, daemon=True).start()

    def recv(self, conn, size):
        data = b""
        while len(data) < size:
            chunk = conn.recv(size - len(data))
            if not chunk:
                raise OSError("closed")
            data += chunk
        return data

    def reply(self, conn, request_id, kind, body):
        payload = struct.pack("<ii", request_id, kind) + body.encode() + b"\x00\x00"
        conn.sendall(struct.pack("<i", len(payload)) + payload)

    def serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        try:
            while True:
                size = struct.unpack("<i", self.recv(conn, 4))[0]
                data = self.recv(conn, size)
                request_id, kind = struct.unpack("<ii", data[:8])
                body = data[8:-2].decode()
                if kind == 3:
                    self.reply(conn, request_id if body == self.password else -1, 2, "")
                elif kind == 0:
                    self.reply(conn, request_id, 0, "")  # sentinel, not a command
                else:
                    if self.drop_next:
                        self.drop_next = False
                        conn.close()
                        return
                    self.commands.append(body)
                    self.reply(conn, request_id, 0, "There are 0 of a max of 20 players online: ")
        except (OSError, struct.error):
            pass
        finally:
            conn.close()

    def close(self):
        self.listener.close()


class ConsoleFilterTests(unittest.TestCase):
    NOISE = [
        "[14:24:58 INFO]: Thread RCON Client /127.0.0.1 started",
        "[14:24:58 INFO]: Thread RCON Client /127.0.0.1 shutting down",
        "[14:24:58 INFO]: [Essentials] Rcon issued server command: /list ",
        "[14:26:18 INFO]: System chat: [Rcon: Saved the game]",
        "[14:26:18 INFO]: Saved the game",
    ]
    KEEP = [
        "[14:25:55 INFO]: Steve123 issued server command: /challange",
        "[14:25:55 INFO]: [Essentials] Rcon issued server command: /stop",
        "[14:25:55 INFO]: Alex456 joined the game",
        "[14:25:55 WARN]: Thread RCON Client /127.0.0.1 started badly",
        "[14:25:55 ERROR]: Rcon issued server command: /list failed",
        "java.lang.IllegalStateException: boom",
        "\tat net.minecraft.server.Main.main(Main.java:1)",
        "Caused by: Rcon issued server command: /list",
    ]

    def test_noise_removed_and_important_lines_kept(self):
        for line in self.NOISE:
            self.assertTrue(console_filter.is_noise(line), line)
        for line in self.KEEP:
            self.assertFalse(console_filter.is_noise(line), line)

    def test_option_off_filters_nothing(self):
        lines = [line + "\n" for line in self.NOISE + self.KEEP]
        self.assertEqual(list(console_filter.filter_lines(lines, enabled=False)), lines)
        kept = list(console_filter.filter_lines(lines, enabled=True))
        self.assertEqual(kept, [line + "\n" for line in self.KEEP])

    def test_cli_filters_stream_and_off_argument(self):
        data = ("\n".join(self.NOISE + self.KEEP) + "\n").encode()
        script = str(LIB / "console_filter.py")
        on = subprocess.run([sys.executable, "-I", script, "TRUE"], input=data, capture_output=True, timeout=20)
        off = subprocess.run([sys.executable, "-I", script, "FALSE"], input=data, capture_output=True, timeout=20)
        self.assertEqual(on.stdout.decode().splitlines(), self.KEEP)
        self.assertEqual(off.stdout, data)


class RconClientTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeRconServer()
        self.addCleanup(self.server.close)

    def client(self, **kwargs):
        client = rcon_client.RconClient("127.0.0.1", self.server.port, kwargs.pop("password", "pw"), **kwargs)
        self.addCleanup(client.close)
        return client

    def test_one_connection_is_reused_for_many_commands(self):
        client = self.client()
        for _ in range(5):
            self.assertIn("players online", client.command("list"))
        self.assertEqual(client.connections_opened, 1)
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(self.server.commands, ["list"] * 5)

    def test_no_replay_after_dropped_response(self):
        client = self.client()
        client.command("list")
        self.server.drop_next = True
        with self.assertRaises(rcon_client.RconError) as raised:
            client.command("list")
        self.assertTrue(raised.exception.sent)
        self.assertEqual(client.connections_opened, 1)
        self.assertIsNone(client._sock)

    def test_wrong_password_raises(self):
        with self.assertRaises(rcon_client.RconError):
            self.client(password="wrong").command("list")

    def test_thread_safe_shared_connection(self):
        client = self.client()
        errors = []

        def work():
            try:
                for _ in range(10):
                    client.command("list")
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(errors, [])
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(len(self.server.commands), 40)

    def test_challenge_burst_uses_one_connection(self):
        client = self.client()
        commands = [f"tellraw Steve123 {i}" for i in range(9)]
        results = rcon_client.run_batch(commands, client)
        self.assertEqual(len(results), 9)
        self.assertTrue(all(ok for ok, _ in results))
        self.assertEqual(self.server.connections, 1)

    def test_batch_stops_and_reports_when_unreachable(self):
        self.server.close()
        client = rcon_client.RconClient("127.0.0.1", self.server.port, "pw", timeout=1)
        results = rcon_client.run_batch(["say a", "say b"], client)
        self.assertEqual([ok for ok, _ in results], [False])

    def test_batch_cli_exit_codes(self):
        env = {**os.environ, "ENABLE_RCON": "TRUE", "RCON_PASSWORD": "pw", "RCON_PORT": str(self.server.port)}
        script = str(LIB / "rcon_client.py")
        done = subprocess.run([sys.executable, "-I", script, "batch"], input="say a\nsay b\n", text=True, env=env, capture_output=True, timeout=20)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(self.server.commands, ["say a", "say b"])
        self.server.close()
        down = subprocess.run([sys.executable, "-I", script, "batch"], input="say a\n", text=True, env=env, capture_output=True, timeout=20)
        self.assertEqual(down.returncode, 3)  # nothing sent: bash falls back to rcon-cli
        off = subprocess.run([sys.executable, "-I", script, "batch"], input="say a\n", text=True, env={**os.environ, "ENABLE_RCON": "FALSE"}, capture_output=True, timeout=20)
        self.assertEqual(off.returncode, 0)


class SnapshotAndThrottleTests(unittest.TestCase):
    def test_snapshot_disabled_without_cache_dir(self):
        env = {}
        rcon_client.store_snapshot("x", environ=env)
        self.assertIsNone(rcon_client.read_snapshot(environ=env))
        self.assertTrue(rcon_client.allow_log("k", environ=env))
        self.assertTrue(rcon_client.allow_log("k", environ=env))

    def test_snapshot_ttl(self):
        env = {rcon_client.CACHE_ENV: str(tmp_dir())}
        rcon_client.store_snapshot("There are 0 of a max of 20 players online:", now=1000, environ=env)
        self.assertEqual(rcon_client.read_snapshot(ttl=15, now=1010, environ=env), "There are 0 of a max of 20 players online:")
        self.assertIsNone(rcon_client.read_snapshot(ttl=15, now=1016, environ=env))

    def test_status_line_is_throttled(self):
        env = {rcon_client.CACHE_ENV: str(tmp_dir())}
        self.assertTrue(rcon_client.allow_log("challenge-progress", 300, now=0, environ=env))
        self.assertFalse(rcon_client.allow_log("challenge-progress", 300, now=10, environ=env))
        self.assertFalse(rcon_client.allow_log("challenge-progress", 300, now=299, environ=env))
        self.assertTrue(rcon_client.allow_log("challenge-progress", 300, now=301, environ=env))
        self.assertTrue(rcon_client.allow_log("other", 300, now=302, environ=env))

    def test_player_list_shares_one_rcon_query(self):
        env = {rcon_client.CACHE_ENV: str(tmp_dir())}
        config = {"enable_rcon": True, "rcon_password": "pw", "rcon_port": 25575}
        completed = subprocess.CompletedProcess([], 0, stdout="There are 2 of a max of 20 players online: Steve123, Alex456\n", stderr="")
        with patch.dict("os.environ", env), patch.object(player_model.subprocess, "run", return_value=completed) as run:
            first = player_model.rcon_list(config)
            second = player_model.rcon_list(config)
            third = player_model.rcon_list(config)
        self.assertEqual(first, ["Steve123", "Alex456"])
        self.assertEqual(first, second)
        self.assertEqual(first, third)
        self.assertEqual(run.call_count, 1)

    def test_player_list_without_cache_dir_queries_each_time(self):
        config = {"enable_rcon": True, "rcon_password": "pw"}
        completed = subprocess.CompletedProcess([], 0, stdout="There are 0 of a max of 20 players online:\n", stderr="")
        with patch.dict("os.environ", {}, clear=False) as env, patch.object(player_model.subprocess, "run", return_value=completed) as run:
            env.pop(rcon_client.CACHE_ENV, None)
            player_model.rcon_list(config)
            player_model.rcon_list(config)
        self.assertEqual(run.call_count, 2)

    def test_challenge_executor_list_uses_snapshot(self):
        import challenge_machine as machine

        env = {"ENABLE_RCON": "TRUE", "RCON_PASSWORD": "pw", "RCON_PORT": "25575", rcon_client.CACHE_ENV: str(tmp_dir())}
        completed = subprocess.CompletedProcess([], 0, stdout="There are 1 of a max of 20 players online: Steve123\n", stderr="")
        with patch.dict("os.environ", env), patch.object(machine.subprocess, "run", return_value=completed) as run:
            executor = machine.rcon_executor_from_env(env)
            self.assertEqual(executor("list"), (True, completed.stdout.strip()))
            self.assertEqual(executor("list"), (True, completed.stdout.strip()))
            executor("say hi")
        self.assertEqual(run.call_count, 2)  # one list + one say


class ControllerScriptTests(unittest.TestCase):
    def test_controller_wiring(self):
        text = (ROOT / "minecraft-java/rootfs/usr/local/bin/ha-minecraft").read_text(encoding="utf-8")
        self.assertIn("log_filter_console_noise", text)
        self.assertIn("console_filter.py", text)
        self.assertIn("rcon_client.py", text)
        self.assertIn("CHALLENGE_POLL_INTERVAL_SECONDS=20", text)
        self.assertNotIn("\n  /start &\n", text)  # only the forwarding helper starts /start


class StartupNoiseTests(unittest.TestCase):
    SCRIPT = ROOT / "minecraft-java/rootfs/usr/local/bin/ha-minecraft"

    def run_function(self, names, body):
        import re
        import shutil

        bash = os.environ.get("HA_TEST_BASH") or shutil.which("bash")
        if not bash or subprocess.run([bash, "-c", "true"], capture_output=True).returncode != 0:
            self.skipTest("usable bash not available")
        source = self.SCRIPT.read_text(encoding="utf-8")
        functions = [re.search(r"^" + name + r"\(\) \{\n.*?^\}", source, re.M | re.S).group(0) for name in names]
        prelude = (
            'log() { echo "[$1] $2"; }\n'
            'sanitize_plugin_slug() { echo "$1"; }\n'
            "combine_lines() { printf '%s\\n' \"$1\" \"$2\"; }\n"
            "plugin_preset_urls() { :; }\n"
        )
        return subprocess.run([bash, "-c", prelude + "\n".join(functions) + "\n" + body], capture_output=True, text=True, timeout=30)

    def test_unresolvable_plugin_is_one_line_without_traceback(self):
        result = self.run_function(["build_plugin_list"], r"""
resolve_modrinth_plugin_url() { printf 'Traceback (most recent call last):\n  File "x"\nValueError: Concrete Minecraft version required\n' >&2; return 1; }
build_plugin_list none "luckperms" "" LATEST
""")
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        # Git-Bash ohne /tmp warnt beim Start selbst ("could not find /tmp"); das ist Umgebung, nicht Skript.
        lines = [line for line in result.stderr.splitlines() if line and "could not find /tmp" not in line]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("luckperms", lines[0])
        self.assertIn("Concrete Minecraft version required", lines[0])

    def test_resolved_plugin_url_is_passed_on(self):
        result = self.run_function(["build_plugin_list"], """
resolve_modrinth_plugin_url() { echo "https://example.invalid/a.jar#sha512=abc"; }
build_plugin_list none "luckperms" "" 1.21.4
""")
        self.assertIn("https://example.invalid/a.jar#sha512=abc", result.stdout)

    def test_startup_json_is_not_printed(self):
        text = self.SCRIPT.read_text(encoding="utf-8")
        self.assertIn('--status-file "${SECURITY_STATUS_FILE}" >/dev/null || {', text)
        self.assertNotIn("print(json.dumps(security.configure_connection_throttle", text)


if __name__ == "__main__":
    unittest.main()
