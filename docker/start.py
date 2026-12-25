"""Run the three services together; stop the whole container if one exits."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def main():
    # The output bind mount hides directories created in the Docker image.
    Path("/app/output/logs").mkdir(parents=True, exist_ok=True)
    stopping = False
    children = []

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    services = [
        ("backend", [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--no-access-log"], "/app", None),
        ("frontend", ["node", "server.js"], "/app/frontend", {**os.environ, "HOSTNAME": "127.0.0.1", "PORT": "3000"}),
        ("proxy", ["nginx", "-c", "/app/docker/nginx.conf", "-g", "daemon off;"], "/app", None),
    ]
    code = 0
    try:
        for name, command, cwd, env in services:
            process = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True)
            children.append((name, process))
            print(f"service.start name={name} pid={process.pid}", flush=True)
        while not stopping:
            for name, process in children:
                if process.poll() is not None:
                    print(f"service.exit name={name} code={process.returncode}; stopping container", flush=True)
                    code = process.returncode or 1
                    stopping = True
                    break
            time.sleep(0.25)
    finally:
        for name, process in reversed(children):
            if process.poll() is None:
                print(f"service.stop name={name}", flush=True)
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        deadline = time.monotonic() + 25
        for _, process in children:
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
    return code


if __name__ == "__main__":
    sys.exit(main())
