"""Supervise two dedicated local model servers and one shadow learner on Linux."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path


def ready(port, alias):
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/v1/models")
        reply = conn.getresponse()
        return reply.status == 200 and any(row["id"] == alias for row in json.loads(reply.read())["data"])
    except (OSError, HTTPException, KeyError, ValueError, TypeError):
        return False
    finally:
        conn.close()


def stop(children):
    for proc in reversed(children):
        if proc.poll() is None:
            proc.terminate()
    deadline = time.monotonic() + 45
    for proc in reversed(children):
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main():
    ports = [int(os.environ.get("BASE_PORT", "8000")) + i for i in range(2)]
    for key in ("MODEL_ID", "MODEL_DIR", "SLO_MS", "SPEED"):
        if not os.environ.get(key):
            sys.exit(f"set {key} before launching")
    if not Path(os.environ["MODEL_DIR"]).is_dir():
        sys.exit("MODEL_DIR must point to a local model directory")
    for port in ports:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))  # do not attach to an existing service
    children = []
    script = str(Path(__file__).with_name("a100.sh"))
    try:
        for action in ("serve0", "serve1"):
            children.append(subprocess.Popen(["bash", script, action]))
        deadline = time.monotonic() + 1200
        while True:
            if any(p.poll() is not None for p in children):
                sys.exit("vLLM exited before readiness")
            if all(ready(port, os.environ["MODEL_ID"]) for port in ports):
                break
            if time.monotonic() >= deadline:
                sys.exit("vLLM model readiness timed out")
            time.sleep(5)
        worker = subprocess.Popen(["bash", script, "auto"])
        children.append(worker)
        while worker.poll() is None:
            if any(p.poll() is not None for p in children[:2]):
                sys.exit("server exited during collection")
            time.sleep(1)
        return worker.returncode
    finally:
        stop(children)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
