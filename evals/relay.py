"""Sits between a client and the server, and writes down which tools the client called.

Every client reports its tool calls differently. This sees them all in the same way.
Usage: python relay.py <log file> <command> [arguments]
"""

import json
import subprocess
import sys
import threading
from pathlib import Path


def main() -> int:
    log = Path(sys.argv[1])
    server = subprocess.Popen(sys.argv[2:], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert server.stdin and server.stdout  # noqa: S101

    def answers() -> None:
        assert server.stdout  # noqa: S101
        for line in server.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()

    thread = threading.Thread(target=answers, daemon=True)
    thread.start()
    for line in sys.stdin.buffer:
        message = json.loads(line)
        if message.get("method") == "tools/call":
            with log.open("a", encoding="utf-8") as file:
                call = {"arguments": {}, **message["params"]}
                file.write(json.dumps({"name": call["name"], "arguments": call["arguments"]}) + "\n")
        server.stdin.write(line)
        server.stdin.flush()
    server.stdin.close()
    server.wait(timeout=30)
    thread.join(timeout=5)
    return server.returncode


if __name__ == "__main__":
    sys.exit(main())
