#!/usr/bin/env python3
"""Expose one host Unix-socket HTTP endpoint as an in-sandbox loopback listener."""

from __future__ import annotations

import argparse
import os
import select
import socket
import socketserver
import subprocess
import threading


class BridgeHandler(socketserver.BaseRequestHandler):
    socket_path: str

    def handle(self) -> None:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.connect(self.socket_path)
        except OSError:
            return
        sources = (self.request, upstream)
        try:
            while True:
                readable, _, _ = select.select(sources, (), (), 5)
                if not readable:
                    continue
                for source in readable:
                    data = source.recv(65536)
                    if not data:
                        return
                    destination = upstream if source is self.request else self.request
                    destination.sendall(data)
        except OSError:
            pass
        finally:
            upstream.close()


class ThreadingBridge(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--socket", required=True)
    result.add_argument("--port", type=int, required=True)
    result.add_argument("--listen-fd", type=int, help="An open listener on --port, inherited from the caller")
    result.add_argument("command", nargs=argparse.REMAINDER)
    return result


def main() -> int:
    args = parser().parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser().error("a command after -- is required")

    class Handler(BridgeHandler):
        socket_path = args.socket

    server = ThreadingBridge(("127.0.0.1", args.port), Handler, bind_and_activate=args.listen_fd is None)
    if args.listen_fd is not None:
        server.socket.close()
        server.socket = socket.socket(fileno=args.listen_fd)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    inherited_fd = os.environ.get("PI_BENCH_TOKEN_FD")
    pass_fds = (int(inherited_fd),) if inherited_fd is not None else ()
    try:
        child = subprocess.Popen(command, pass_fds=pass_fds)
        return child.wait()
    except KeyboardInterrupt:
        return 130
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


if __name__ == "__main__":
    raise SystemExit(main())
