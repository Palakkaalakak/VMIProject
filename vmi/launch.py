"""One-click launcher shared by Start VMI.bat and Start VMI.command.

  1. installs the dependencies once (and again only when requirements.txt changes)
  2. if the app already answers on the port, just opens the browser
  3. otherwise starts the server, waits until it is ready, opens http://localhost:PORT and stays in the foreground
     showing the server log; Ctrl+C or closing the window stops it.

Options: --no-browser, --no-install, --install-only, --port N
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import ssl
import subprocess
import sys
import time
import urllib.request
import webbrowser
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WAIT_SECS = 60


def say(msg: str) -> None:
    print(f"[VMI] {msg}", flush=True)


# --------------------------------------------------------------------------------------------- dependencies
def deps_hash(root: Path = ROOT) -> str:
    return hashlib.sha256((root / "requirements.txt").read_bytes()).hexdigest()


def ensure_deps(root: Path = ROOT, run=subprocess.call) -> bool:
    """Install requirements once; returns True when something was installed (or nothing was needed)."""
    # Keep the stamp in the environment, not alongside the portable account data.
    # A deleted/recreated venv must always install its own packages.
    marker = Path(sys.prefix) / ".vmi-deps-hash" if sys.prefix != sys.base_prefix else None
    want = deps_hash(root)
    if marker is not None and marker.exists() and marker.read_text().strip() == want:
        return True
    say("Installing the required packages (one time only, a few minutes)...")
    code = run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r",
                str(root / "requirements.txt")])
    if code != 0:
        say("Installing failed (see the messages above). Check the internet connection and run this again.")
        return False
    if marker is not None:
        marker.write_text(want)
    return True


# ------------------------------------------------------------------------------------------------- server
def health(port: int, timeout: float = 1.5, *, legacy: bool = True) -> dict | None:
    """The running app's readiness answer, or None when nothing (or something else) answers."""
    # /health recognizes old VMI versions, but requires sign-in on current versions.
    for path in (("ready", "health") if legacy else ("ready",)):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/{path}", timeout=timeout) as r:
                if r.status == 200:
                    result = json.loads(r.read())
                    if (isinstance(result, dict) and result.get("ok") is True
                            and ("version" in result or "ib" in result)):
                        return result
        except Exception:
            continue
    return None


def is_up(port: int, timeout: float = 1.5) -> bool:
    return health(port, timeout) is not None


def stop_listener(port: int, root: Path = ROOT) -> bool:
    """Stop a verified VMI server in this checkout (no system-wide socket access needed on Mac)."""
    import psutil

    for proc in psutil.process_iter():
        try:
            if "vmi.api.app:app" not in proc.cmdline() or Path(proc.cwd()).resolve() != root.resolve():
                continue
            if not any(c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
                       for c in proc.net_connections(kind="tcp")):
                continue
            proc.terminate()
            try:
                proc.wait(10)
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(5)
            return port_free(port)
        except (OSError, psutil.Error):
            continue
    return port_free(port)


def wait_until_up(port: int, proc, secs: float = WAIT_SECS, sleep=time.sleep) -> bool:
    deadline = time.monotonic() + secs
    while time.monotonic() < deadline:
        if health(port, legacy=False) is not None:
            return True
        if proc.poll() is not None:
            return False
        sleep(0.5)
    return False


def port_free(port: int) -> bool:
    import socket
    with socket.socket() as s:
        # Match Uvicorn's Unix bind when a previous connection is in TIME_WAIT.
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def serve(port: int, open_browser: bool = True, root: Path = ROOT) -> int:
    from vmi.version import version

    chosen = port
    for candidate in range(port, min(port + 50, 65536)):
        h = health(candidate)
        if h is not None or port_free(candidate):
            port = candidate
            break
    else:
        say(f"Port {port} is in use and no free port was found nearby. Close the other program and try again.")
        return 1
    if port != chosen:
        say(f"Port {chosen} is in use: using port {port} instead.")
    if h is not None:
        theirs, ours = h.get("version"), version()
        if theirs == ours:
            say(f"The app is already running (version {ours[:40]}): opening http://localhost:{port}")
            if open_browser:
                webbrowser.open(f"http://localhost:{port}/?sign-in=1")
            return 0
        say(f"An OLD copy of the app is still running on port {port} (version: {theirs or 'older than version tracking'}; "
            f"this folder is at: {ours}). Stopping it and starting the new one...")
        if not stop_listener(port, root):
            say("Could not stop it safely. Close the other VMI window and try again.")
            return 1
    log_path = root / "data" / "launcher.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-u", "-m", "uvicorn", "vmi.api.app:app", "--host", "127.0.0.1", "--port", str(port)]
    say("Starting the app...")
    import threading

    def interrupt(*_):
        raise KeyboardInterrupt

    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    # python.org's Mac installer may not have populated OpenSSL's CA file yet.
    # Use the same bundled roots as httpx if the user has not supplied their own.
    if sys.platform == "darwin" and "SSL_CERT_FILE" not in env and ssl.get_default_verify_paths().cafile is None:
        import certifi
        env["SSL_CERT_FILE"] = certifi.where()
    proc = subprocess.Popen(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            encoding="utf-8", errors="replace", bufsize=1, env=env,
                            start_new_session=os.name != "nt")
    tail: deque[str] = deque(maxlen=25)

    def pump() -> None:
        with open(log_path, "a", encoding="utf-8") as log:
            for line in proc.stdout:               # type: ignore[union-attr]
                print(line, end="", flush=True)
                log.write(line)
                log.flush()
                tail.append(line)

    signals = (signal.SIGTERM, signal.SIGHUP) if hasattr(signal, "SIGHUP") else (signal.SIGTERM,)
    handlers = {sig: signal.signal(sig, interrupt) for sig in signals}
    threading.Thread(target=pump, daemon=True).start()
    try:
        if not wait_until_up(port, proc):
            say(f"The app did not start. Last messages:\n{''.join(tail)}")
            return 1
        say(f"Ready: http://localhost:{port}   (close this window or press Ctrl+C to stop the app)")
        if open_browser:
            webbrowser.open(f"http://localhost:{port}/?sign-in=1")
        return proc.wait()
    except KeyboardInterrupt:
        say("Stopping...")
        return 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        for sig, previous in handlers.items():
            signal.signal(sig, previous)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int)
    ap.add_argument("--no-browser", action="store_true")
    install = ap.add_mutually_exclusive_group()
    install.add_argument("--no-install", action="store_true")
    install.add_argument("--install-only", action="store_true")
    a = ap.parse_args(argv)
    if sys.version_info < (3, 11):
        say(f"Python 3.11 or newer is needed (this is {sys.version.split()[0]}).")
        return 1
    if not a.no_install and not ensure_deps():
        return 1
    if a.install_only:
        return 0
    port = a.port
    if port is None:
        from vmi.config import get_settings
        port = get_settings().port
    if not 1 <= port <= 65535:
        ap.error("port must be between 1 and 65535")
    return serve(port, open_browser=not a.no_browser)


if __name__ == "__main__":
    sys.exit(main())
