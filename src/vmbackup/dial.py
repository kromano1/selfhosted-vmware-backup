"""Opens the connection for ssh, set up for long lines, and hands it over. Run by ssh itself as its ProxyCommand.

Linux normally takes a lost packet for a full line and slows down. Over the internet packets get lost now and then, and
one connection then stays far below what the line can do. BBR goes by the speed that it measures instead.
"""

import contextlib
import socket
import sys


def main() -> None:
    s = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=20)
    s.settimeout(None)
    with contextlib.suppress(OSError):  # not offered by this Linux, so go on without it
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_CONGESTION, b"bbr")
    with contextlib.suppress(OSError):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    socket.send_fds(socket.socket(fileno=1), [b"\0"], [s.fileno()])


if __name__ == "__main__":
    try:
        main()
    except OSError as e:
        sys.exit(f"{sys.argv[1]} port {sys.argv[2]}: {e.strerror or e}")
