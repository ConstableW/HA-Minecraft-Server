#!/usr/bin/env python3
"""Line-by-line filter for the Minecraft console that is forwarded to the add-on log.

Only the forwarding to stdout is filtered; the server still writes logs/latest.log unchanged.
Lines with WARN/ERROR/Exception/stack traces are never dropped.
"""
import re
import sys

NEVER_FILTER = re.compile(
    r"\b(WARN|WARNING|ERROR|FATAL|SEVERE)\b|Exception|Caused by:|^\s+at [\w.$]+\(|Traceback|Stacktrace|stack trace",
    re.IGNORECASE,
)
NOISE = (
    re.compile(r"Thread RCON Client \S+ (?:started|shutting down)\s*$"),
    # pure poll commands of the add-on (not admin commands such as "stop" or "op")
    re.compile(r"Rcon issued server command: /(?:list|save-all(?: flush)?)\s*$", re.IGNORECASE),
    re.compile(r"\[Rcon: Saved the game\]\s*$"),
    re.compile(r"\]: Saved the game\s*$"),
)


def is_noise(line):
    text = line.rstrip("\r\n")
    if NEVER_FILTER.search(text):
        return False
    return any(pattern.search(text) for pattern in NOISE)


def filter_lines(lines, enabled=True):
    for line in lines:
        if not enabled or not is_noise(line):
            yield line


def main():
    enabled = str(sys.argv[1] if len(sys.argv) > 1 else "TRUE").upper() != "FALSE"
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while True:
        raw = stdin.readline()  # line-buffered: forward each line immediately
        if not raw:
            break
        if enabled and is_noise(raw.decode("utf-8", errors="replace")):
            continue
        stdout.write(raw)
        stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
