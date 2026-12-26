"""Whose request it is behind a loopback proxy, for each process that judges a caller by its address."""

import ipaddress


def loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def source(peer: str, forwarded: str) -> str:
    """The address a request is judged by: behind a loopback proxy, the last `X-Forwarded-For` entry, the address the
    proxy itself saw; else the peer's own. A header from any other peer is the client's word, never read."""
    return forwarded.rpartition(",")[2].strip() if forwarded and loopback(peer) else peer
