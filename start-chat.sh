#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

for command in uv npm; do
  command -v "$command" >/dev/null 2>&1 || {
    echo "Error: install $command before starting the chat application." >&2
    exit 1
  }
done

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: ./start-chat.sh [--backend-port 8000] [--frontend-port 5173]"
  echo "Starts both services locally. Press Ctrl+C to stop both."
  exit 0
fi

uv sync
if [[ ! -x "$ROOT/chat-ui/node_modules/.bin/vite" ]]; then
  npm --prefix "$ROOT/chat-ui" ci
fi

exec uv run python - "$@" <<'PY'
import argparse
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen


def port_number(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return number


parser = argparse.ArgumentParser(description="Start the chat backend and frontend")
parser.add_argument("--backend-port", type=port_number, default=8000)
parser.add_argument("--frontend-port", type=port_number, default=5173)
args = parser.parse_args()
if args.backend_port == args.frontend_port:
    parser.error("backend and frontend must use different ports")
for port in (args.backend_port, args.frontend_port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as error:
            parser.error(f"port {port} is unavailable: {error}")

processes: list[subprocess.Popen[bytes]] = []
stopping = False


def stop(signum: int, frame: object) -> None:
    global stopping
    stopping = True


signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGTERM, stop)
status = 0
backend_url = f"http://127.0.0.1:{args.backend_port}"
try:
    backend = subprocess.Popen(
        [sys.executable, "-m", "chat_backend", "--port", str(args.backend_port)],
        start_new_session=True,
    )
    processes.append(backend)
    deadline = time.monotonic() + 30
    while not stopping:
        if backend.poll() is not None:
            raise RuntimeError(f"Backend exited during startup ({backend.returncode})")
        try:
            with urlopen(f"{backend_url}/openapi.json", timeout=1):
                break
        except (URLError, TimeoutError):
            if time.monotonic() >= deadline:
                raise RuntimeError("Backend did not become ready within 30 seconds")
            time.sleep(0.2)
    if not stopping:
        processes.append(subprocess.Popen(
            ["npm", "run", "dev", "--", "--port", str(args.frontend_port), "--strictPort"],
            cwd=Path("chat-ui"),
            env={**os.environ, "PEACH_API_URL": backend_url},
            start_new_session=True,
        ))
        print(f"\nBackend:  {backend_url}\nFrontend: http://127.0.0.1:{args.frontend_port}\n"
              "Press Ctrl+C to stop both services.\n", flush=True)
    while not stopping:
        for process in processes:
            if process.poll() is not None:
                raise RuntimeError(f"A service exited ({process.returncode}); stopping both services")
        time.sleep(0.2)
except (OSError, RuntimeError) as error:
    print(f"Error: {error}", file=sys.stderr)
    status = 1
finally:
    # Signal whole groups so npm's Vite child exits along with its launcher.
    for process in reversed(processes):
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 15
    for process in processes:
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
sys.exit(status)
PY
