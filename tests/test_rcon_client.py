#!/usr/bin/env python3
"""RCON framing, replay safety and CLI fallback contract; only loopback or mocks."""
import io
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"))
import rcon_client as rcon


def packet(request_id, body=b"", kind=0):
    payload = struct.pack("<ii", request_id, kind) + body + b"\x00\x00"
    return struct.pack("<i", len(payload)) + payload


class LoopbackServer:
    def __init__(self, respond):
        self.respond = respond
        self.commands = []
        self.errors = []
        self.stop = threading.Event()
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(2)
        self.listener.settimeout(0.1)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(0.5)
                try:
                    while not self.stop.is_set():
                        size = struct.unpack("<i", rcon._recv_exact(conn, 4))[0]
                        data = rcon._recv_exact(conn, size)
                        request_id, kind = struct.unpack("<ii", data[:8])
                        body = data[8:-2]
                        if kind == rcon.AUTH:
                            conn.sendall(packet(request_id if body == b"pw" else -1, kind=2))
                        elif kind == rcon.COMMAND:
                            self.commands.append(body.decode())
                            self.respond(conn, request_id, body)
                        else:
                            conn.sendall(packet(request_id))
                except OSError:
                    pass
                except Exception as exc:
                    self.errors.append(exc)

    def close(self):
        self.stop.set()
        self.listener.close()
        self.thread.join(2)
        if self.thread.is_alive() or self.errors:
            raise AssertionError(f"Fake server did not finish cleanly: {self.errors}")


class MemorySocket:
    """Packet-aware socket mock, with deterministic failure before a write."""
    def __init__(self):
        self.incoming = bytearray()
        self.commands = []
        self.closed = False
        self.fail_kind = None
        self.send_error = BrokenPipeError

    def settimeout(self, timeout):
        pass

    def send(self, data):
        request_id, kind = struct.unpack("<ii", data[4:12])
        if kind == self.fail_kind:
            raise self.send_error("injected send failure")
        if kind == rcon.AUTH:
            self.incoming.extend(packet(request_id, kind=2))
        elif kind == rcon.COMMAND:
            self.commands.append(data[12:-2].decode())
            self.incoming.extend(packet(request_id, b"ok"))
        else:
            self.incoming.extend(packet(request_id))
        return len(data)

    def recv(self, size):
        result = self.incoming[:size]
        del self.incoming[:size]
        return bytes(result)

    def close(self):
        self.closed = True


class RconSafetyTests(unittest.TestCase):
    def loopback(self, respond, timeout=0.2, password="pw"):
        server = LoopbackServer(respond)
        self.addCleanup(server.close)
        client = rcon.RconClient(port=server.port, password=password, timeout=timeout)
        self.addCleanup(client.close)
        return server, client

    def memory(self):
        first, second = MemorySocket(), MemorySocket()
        connector = Mock(side_effect=[first, second])
        client = rcon.RconClient(connector=connector)
        self.addCleanup(client.close)
        return client, first, second, connector

    def test_multipart_and_next_command_ignore_foreign_ids(self):
        # UTF-8 codepoint split across packet boundaries must also survive.
        expected = b"x" * 4095 + "ä".encode() + b"y" * 4096

        def respond(conn, rid, body):
            conn.sendall(packet(rid - 1, b"stale"))
            if body == b"long":
                for start in range(0, len(expected), 4096):
                    conn.sendall(packet(rid, expected[start:start + 4096]))
            else:
                conn.sendall(packet(rid, b"own response"))

        server, client = self.loopback(respond, timeout=1)
        self.assertEqual(client.command("long"), expected.decode())
        self.assertEqual(client.command("next"), "own response")
        self.assertEqual(server.commands, ["long", "next"])
        self.assertEqual(client.connections_opened, 1)

    def test_timeout_after_send_never_replays_even_on_reused_connection(self):
        release = threading.Event()

        def respond(conn, rid, body):
            if body == b"warmup":
                conn.sendall(packet(rid, b"ok"))
            else:
                release.wait(1)

        server, client = self.loopback(respond)
        self.addCleanup(release.set)
        client.command("warmup")
        with self.assertRaisesRegex(rcon.RconError, "Befehl evtl. ausgeführt") as error:
            client.command("give player diamond")
        self.assertTrue(error.exception.sent)
        self.assertEqual(server.commands, ["warmup", "give player diamond"])
        self.assertEqual(client.connections_opened, 1)
        self.assertIsNone(client._sock)

    def test_dead_reused_socket_reconnects_once_before_any_bytes_sent(self):
        for failure in (BrokenPipeError, ConnectionResetError):
            with self.subTest(failure=failure):
                client, first, second, connector = self.memory()
                client.command("warmup")
                first.fail_kind, first.send_error = rcon.COMMAND, failure
                self.assertEqual(client.command("give player diamond"), "ok")
                self.assertEqual(first.commands, ["warmup"])
                self.assertEqual(second.commands, ["give player diamond"])
                self.assertEqual(connector.call_count, 2)
                self.assertTrue(first.closed)

    def test_partial_send_and_send_timeout_are_not_retried(self):
        for partial in (False, True):
            with self.subTest(partial=partial):
                client, first, _, connector = self.memory()
                client.command("warmup")
                first.send = Mock(side_effect=[4, BrokenPipeError()] if partial else socket.timeout())
                with self.assertRaises(rcon.RconError) as error:
                    client.command("give player diamond")
                self.assertTrue(error.exception.sent)
                self.assertEqual(connector.call_count, 1)

    def test_sentinel_send_failure_does_not_replay_command(self):
        client, first, _, connector = self.memory()
        client.command("warmup")
        first.fail_kind = rcon.RESPONSE_VALUE
        with self.assertRaises(rcon.RconError) as error:
            client.command("give player diamond")
        self.assertTrue(error.exception.sent)
        self.assertEqual(first.commands, ["warmup", "give player diamond"])
        self.assertEqual(connector.call_count, 1)

    def test_retry_is_bounded_and_reports_unsent(self):
        client, first, second, connector = self.memory()
        client.command("warmup")
        first.fail_kind = second.fail_kind = rcon.COMMAND
        with self.assertRaises(rcon.RconError) as error:
            client.command("give player diamond")
        self.assertFalse(error.exception.sent)
        self.assertEqual(connector.call_count, 2)
        self.assertIsNone(client._sock)

    def test_close_waits_for_command_without_deadlock(self):
        client, first, _, _ = self.memory()
        client.command("warmup")
        entered, release, closing, closed = (threading.Event() for _ in range(4))
        original_recv = first.recv
        results = []

        def delayed_recv(size):
            entered.set()
            if not release.wait(1):
                raise socket.timeout()
            return original_recv(size)

        def command():
            try:
                results.append(client.command("say hello"))
            except Exception as exc:
                results.append(exc)

        def close():
            closing.set()
            client.close()
            closed.set()

        first.recv = delayed_recv
        worker = threading.Thread(target=command, daemon=True)
        closer = threading.Thread(target=close, daemon=True)
        worker.start()
        self.assertTrue(entered.wait(1))
        closer.start()
        try:
            self.assertTrue(closing.wait(1))
            self.assertFalse(closed.wait(0.05))
            self.assertFalse(first.closed)
        finally:
            release.set()
            worker.join(2)
            closer.join(2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(closer.is_alive())
        self.assertEqual(results, ["ok"])
        self.assertTrue(first.closed)

    def test_invalid_length_and_truncated_read_close_without_replay(self):
        for wire in (struct.pack("<i", -1), struct.pack("<i", 9),
                     struct.pack("<i", 8193), b"\x0a\x00", struct.pack("<i", 10) + b"short",
                     packet(2)[:-2] + b"xx"):
            with self.subTest(wire=wire):
                client, first, _, connector = self.memory()
                client.command("warmup")
                first.incoming.extend(wire)
                first.send = Mock(side_effect=lambda data: len(data))
                with self.assertRaises(rcon.RconError) as error:
                    client.command("give player diamond")
                self.assertTrue(error.exception.sent)
                self.assertTrue(first.closed)
                self.assertEqual(connector.call_count, 1)

    def test_total_response_size_limit(self):
        client, first, _, _ = self.memory()
        client.command("warmup")
        rid = client._request_id + 1
        first.incoming.extend(packet(rid, b"x" * 4096) * 257)
        first.send = Mock(side_effect=lambda data: len(data))
        with self.assertRaisesRegex(rcon.RconError, "1 MiB") as error:
            client.command("long")
        self.assertTrue(error.exception.sent)
        self.assertTrue(first.closed)


class CliTests(unittest.TestCase):
    def invoke(self, client, commands="say first\nsay second\n"):
        with patch.object(rcon, "settings_from_env", return_value={}), \
                patch.object(rcon, "RconClient", return_value=client), \
                patch.object(sys, "stdin", io.StringIO(commands)):
            return rcon.main(["batch"])

    def test_cli_codes_and_stop_at_first_error(self):
        cases = [(["ok", "ok"], 0, 2),
                 ([rcon.RconError("read timeout", sent=True)], 1, 1),
                 (["ok", rcon.RconError("connection refused")], 1, 2),
                 ([rcon.RconError("connection refused")], 3, 1)]
        for outcomes, expected, calls in cases:
            with self.subTest(expected=expected, outcomes=outcomes):
                client = Mock()
                client.command.side_effect = outcomes
                self.assertEqual(self.invoke(client), expected)
                self.assertEqual(client.command.call_count, calls)
                client.close.assert_called_once()

    def test_cli_actual_connect_auth_and_first_command_read_failures(self):
        sock = MemorySocket()
        client = rcon.RconClient(connector=Mock(side_effect=ConnectionRefusedError()))
        self.assertEqual(self.invoke(client), 3)
        sock.send = Mock(side_effect=lambda data: sock.incoming.extend(packet(-1, kind=2)) or len(data))
        self.assertEqual(self.invoke(rcon.RconClient(connector=lambda *a, **kw: sock)), 3)
        for fail_kind, expected in ((rcon.COMMAND, 3), (rcon.RESPONSE_VALUE, 1)):
            sock = MemorySocket()
            sock.fail_kind = fail_kind
            self.assertEqual(self.invoke(rcon.RconClient(connector=lambda *a, **kw: sock)), expected)
        sock = MemorySocket()
        client = rcon.RconClient(connector=lambda *a, **kw: sock)
        client._connect()
        sock.recv = Mock(side_effect=socket.timeout())
        self.assertEqual(self.invoke(client), 1)
        self.assertEqual(sock.commands, ["say first"])

    def test_shell_bridge_only_replays_exit_three(self):
        bash = os.environ.get("HA_TEST_BASH")
        if not bash:
            self.skipTest("HA_TEST_BASH not configured")
        source = (ROOT / "minecraft-java/rootfs/usr/local/bin/ha-minecraft").read_text(encoding="utf-8")
        function = re.search(r"^challenge_bridge_loop\(\) \{\n.*?^\}", source, re.M | re.S).group(0)
        stubs = r'''
STOPPING=FALSE
MC_DATA_DIR=unused
LIB_DIR=unused
loops=0
sleep() { loops=$((loops + 1)); (( loops == 1 )); }
server_is_running() { return 0; }
python3() {
  case "$1" in
    */challenge_bridge.py) printf 'say first\nsay second\n' ;;
    *) return "$BATCH_RC" ;;
  esac
}
rcon_cmd() { printf 'fallback: %s\n' "$1"; }
'''
        for code in (0, 1, 2, 3, 137):
            with self.subTest(code=code):
                result = subprocess.run([bash, "-c", stubs + function + "\nchallenge_bridge_loop"],
                                        env={**os.environ, "BATCH_RC": str(code)},
                                        text=True, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = ["fallback: say first", "fallback: say second"] if code == 3 else []
                self.assertEqual(result.stdout.splitlines(), expected)


if __name__ == "__main__":
    unittest.main()
