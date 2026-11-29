"""The default networks a board write may come from, a leaf both the guard and the root config read."""

#: Loopback and the RFC 1918 ranges.
DEFAULT_WRITERS = ("127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
