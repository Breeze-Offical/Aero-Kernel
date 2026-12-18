#!/usr/bin/env python3
"""Verify BusyBox keeps HTTP available and rejects HTTPS without validation."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import socket
import subprocess
import tempfile
import threading


class _HTTPHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"KiT HTTP test\n")

    def log_message(self, _format, *_args):
        pass


class _ConnectionProbe:
    def __init__(self):
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.listener.settimeout(4)
        self.port = self.listener.getsockname()[1]
        self.connection_received = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            connection, _ = self.listener.accept()
            self.connection_received = True
            connection.close()
        except TimeoutError:
            pass
        finally:
            self.listener.close()

    def close(self):
        self.listener.close()
        self.thread.join(timeout=5)


def _run_wget(binary: str, url: str, timeout: int = 3) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as empty_path:
        environment = os.environ.copy()
        environment["PATH"] = empty_path
        for name in (
            "http_proxy",
            "https_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "all_proxy",
            "ALL_PROXY",
        ):
            environment.pop(name, None)
        return subprocess.run(
            [binary, "wget", "-T", str(timeout), "-O", os.devnull, url],
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout + 5,
            check=False,
        )


def assert_http_still_works(binary: str) -> None:
    server = HTTPServer(("127.0.0.1", 0), _HTTPHandler)
    server.timeout = 4
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    try:
        result = _run_wget(binary, f"http://127.0.0.1:{server.server_port}/")
        if result.returncode:
            raise AssertionError(
                f"plain HTTP unexpectedly failed ({result.returncode}):\n"
                f"{result.stdout}{result.stderr}"
            )
    finally:
        server.server_close()
        thread.join(timeout=5)
    if thread.is_alive():
        raise AssertionError("local HTTP server did not finish")


def assert_https_fails_before_network_io(binary: str) -> None:
    probe = _ConnectionProbe()
    try:
        result = _run_wget(binary, f"https://127.0.0.1:{probe.port}/")
    finally:
        probe.close()
    output = result.stdout + result.stderr
    if result.returncode == 0:
        raise AssertionError("BusyBox wget accepted an HTTPS URL without certificate validation")
    if probe.connection_received:
        raise AssertionError(
            "BusyBox wget attempted HTTPS network I/O although HTTPS is disabled"
        )
    if "TLS certificate validation not implemented" in output:
        raise AssertionError("insecure TLS warning path is still reachable")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--busybox", required=True)
    args = parser.parse_args()
    assert_http_still_works(args.busybox)
    assert_https_fails_before_network_io(args.busybox)
    print("BusyBox HTTP works; HTTPS is rejected before network I/O.")


if __name__ == "__main__":
    main()
