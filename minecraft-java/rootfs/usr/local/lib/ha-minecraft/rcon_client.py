#!/usr/bin/env python3
"""Shared RCON helpers that keep the add-on log quiet.

* ``RconClient``: one long-lived, thread-safe RCON connection with reconnect.
* ``batch`` (CLI): send many commands over ONE connection (used by the /challenge responder).
* ``read_snapshot`` / ``store_snapshot``: short-lived cross-process cache of the ``list``
  output so several pollers share one query. Only active when HA_MINECRAFT_RUNTIME_CACHE_DIR
  is set (the add-on start script sets it); without it every helper is a no-op.
* ``allow_log``: rate limit for repeating status lines (same opt-in directory).
"""
import json
import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

CACHE_ENV = "HA_MINECRAFT_RUNTIME_CACHE_DIR"
LIST_SNAPSHOT_TTL = 15.0
AUTH, COMMAND, RESPONSE_VALUE = 3, 2, 0
MAX_RESPONSE_BYTES = 1024 * 1024


class RconError(OSError):
    """RCON failure; sent=True means the command may already have executed."""

    def __init__(self, message, *, sent=False):
        self.sent = sent
        if sent:
            message += "; Befehl evtl. ausgeführt (nicht wiederholen)"
        super().__init__(message)


def _recv_exact(sock, size):
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise RconError("RCON connection closed")
        data += chunk
    return data


class RconClient:
    def __init__(self, host="127.0.0.1", port=25575, password="", timeout=5.0, connector=None):
        self.host, self.port, self.password, self.timeout = host, int(port), str(password), timeout
        self._connector = connector or socket.create_connection
        self._sock = None
        self._request_id = 0
        self._lock = threading.RLock()
        self.connections_opened = 0

    def _send(self, kind, body):
        self._request_id = (self._request_id % 0x7FFFFFF0) + 1
        payload = struct.pack("<ii", self._request_id, kind) + body.encode("utf-8") + b"\x00\x00"
        packet = struct.pack("<i", len(payload)) + payload
        offset = 0
        # Unlike sendall(), send() exposes partial progress. Only a dead socket
        # rejecting the very first write proves that no command bytes were sent.
        while offset < len(packet):
            try:
                count = self._sock.send(packet[offset:])
                if count == 0:
                    raise BrokenPipeError("RCON connection closed before send")
            except OSError as exc:
                definitely_unsent = offset == 0 and isinstance(exc, (BrokenPipeError, ConnectionResetError))
                # Auth bytes never count as a possibly executed command.
                raise RconError(f"RCON send: {exc.__class__.__name__}",
                                sent=kind != AUTH and not definitely_unsent) from exc
            offset += count
        return self._request_id

    def _read(self):
        size = struct.unpack("<i", _recv_exact(self._sock, 4))[0]
        if size < 10 or size > 8192:
            raise RconError("RCON: ungueltige Antwortlaenge")
        data = _recv_exact(self._sock, size)
        request_id, kind = struct.unpack("<ii", data[:8])
        if data[-2:] != b"\x00\x00":
            raise RconError("RCON: ungueltiger Paketabschluss")
        return request_id, kind, data[8:-2]

    def _connect(self):
        self.close()
        try:
            self._sock = self._connector((self.host, self.port), timeout=self.timeout)
            self._sock.settimeout(self.timeout)
            self.connections_opened += 1
            request_id = self._send(AUTH, self.password)
            while True:
                answer_id, kind, _ = self._read()
                if kind == COMMAND or answer_id in (request_id, -1):
                    break
            if answer_id == -1:
                raise RconError("RCON: Anmeldung abgelehnt")
        except RconError:
            self.close()
            raise
        except (OSError, struct.error) as exc:
            self.close()
            raise RconError(f"RCON: {exc.__class__.__name__}") from exc

    def close(self):
        """Wait for any command to finish before closing the shared connection."""
        with self._lock:
            sock, self._sock = self._sock, None
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def command(self, text):
        """Collect all response packets up to the sentinel (at most 1 MiB).

        Reconnect once only when a reused socket rejects the command before any
        bytes are sent. After any possible send, fail with RconError(sent=True)
        and never replay the command, including when sending the sentinel fails.
        """
        with self._lock:
            reused = self._sock is not None
            for attempt in (0, 1):
                sent = False
                sending_command = False
                try:
                    if self._sock is None:
                        self._connect()
                    sending_command = True
                    request_id = self._send(COMMAND, str(text))
                    sent = True
                    sending_command = False
                    # Minecraft replies to this non-command packet with its ID.
                    # It follows all command response fragments on the TCP stream.
                    sentinel_id = self._send(RESPONSE_VALUE, "")
                    response = bytearray()
                    while True:
                        answer_id, _kind, body = self._read()
                        if answer_id == sentinel_id:
                            return response.decode("utf-8", errors="replace")
                        if answer_id == request_id:
                            if len(response) + len(body) > MAX_RESPONSE_BYTES:
                                raise RconError("RCON: Antwort groesser als 1 MiB")
                            response.extend(body)
                except (OSError, struct.error) as exc:
                    self.close()
                    possibly_sent = sent or getattr(exc, "sent", False)
                    if (attempt == 0 and reused and sending_command
                            and isinstance(exc, RconError) and not possibly_sent):
                        continue
                    if isinstance(exc, RconError) and exc.sent == possibly_sent:
                        raise
                    raise RconError(f"RCON: {exc}", sent=possibly_sent) from exc


def settings_from_env(environ=None):
    environ = os.environ if environ is None else environ
    if str(environ.get("ENABLE_RCON") or "").upper() != "TRUE" or not environ.get("RCON_PASSWORD"):
        return None
    port = str(environ.get("RCON_PORT") or "25575")
    if not port.isdigit():
        return None
    return {"host": "127.0.0.1", "port": int(port), "password": str(environ["RCON_PASSWORD"])}


# ---- cross-process helpers -------------------------------------------------

def cache_dir(environ=None):
    value = (os.environ if environ is None else environ).get(CACHE_ENV)
    return Path(value) if value else None


def _write_atomic(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)


def read_snapshot(name="list", ttl=LIST_SNAPSHOT_TTL, now=None, environ=None):
    """Return the cached output if younger than ttl, else None."""
    directory = cache_dir(environ)
    if directory is None:
        return None
    try:
        data = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
        age = (time.time() if now is None else now) - float(data["ts"])
        if 0 <= age < ttl and isinstance(data.get("output"), str):
            return data["output"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def store_snapshot(output, name="list", now=None, environ=None):
    directory = cache_dir(environ)
    if directory is None:
        return
    try:
        _write_atomic(directory / f"{name}.json", {"ts": time.time() if now is None else now, "output": str(output)})
    except OSError:
        pass


def allow_log(key, interval=300.0, now=None, environ=None):
    """True at most once per interval for this key (always True when the cache dir is not configured)."""
    directory = cache_dir(environ)
    if directory is None:
        return True
    now = time.time() if now is None else now
    path = directory / f"logthrottle-{key}.json"
    try:
        last = float(json.loads(path.read_text(encoding="utf-8"))["ts"])
    except (OSError, ValueError, TypeError, KeyError):
        last = None
    if last is not None and 0 <= now - last < interval:
        return False
    try:
        _write_atomic(path, {"ts": now})
    except OSError:
        pass
    return True


def run_batch(commands, client):
    """Send all commands over one connection. Returns [(ok, output)]; stops at the first connection failure."""
    results = []
    for command in commands:
        try:
            results.append((True, client.command(command)))
        except RconError as exc:
            results.append((False, str(exc)))
            break
    return results


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] != ["batch"]:
        print("usage: rcon_client.py batch  (commands on stdin, RCON settings from ENABLE_RCON/RCON_PASSWORD/RCON_PORT)", file=sys.stderr)
        return 2
    settings = settings_from_env()
    if settings is None:
        return 0
    commands = [line.rstrip("\r\n") for line in sys.stdin if line.strip()]
    if not commands:
        return 0
    client = RconClient(**settings)
    completed = 0
    try:
        for command in commands:
            try:
                client.command(command)
            except RconError as exc:
                # Exit 3 permits replay of the entire batch, so it requires
                # proof that no application command (even the first) was sent.
                return 1 if completed or exc.sent else 3
            completed += 1
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
