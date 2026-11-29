"""Run the integration tests with only numeric loopback network addresses allowed."""

import ipaddress
import os
import sys
from pathlib import Path


def guard(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event in {"socket.connect", "socket.sendto", "socket.bind"}:
        address = args[1]
        if not isinstance(address, tuple):
            return
        host = address[0]
    elif event in {"socket.gethostbyname", "socket.gethostbyaddr"}:
        host = args[0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode("ascii")
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise AssertionError(f"Offline test blocked {event}: {host!r}")


if __name__ == "__main__":
    sys.addaudithook(guard)
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sys.path.insert(0, str(root))
    import pytest

    sys.exit(pytest.main(sys.argv[1:]))
