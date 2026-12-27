"""The log of which client, at which version, called each API route.

One line, `api caller: client=... version=... route=...`, at most once an hour for each combination. A name or version
the request does not send reads `unnamed`, and one that is not a short plain token reads `other`, so no header adds a
line or a field. At most `cap` combinations are held for an hour; further ones read `overflow` for their route. Nothing
else the request sent reaches the line.
"""

import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable

logger = logging.getLogger(__name__)

_HOUR_S = 3600.0
_PLAIN = re.compile(r"[A-Za-z0-9._+-]{1,64}")


def _token(sent: str) -> str:
    if not sent:
        return "unnamed"
    return sent if _PLAIN.fullmatch(sent) else "other"


class CallerLog:
    """Not thread-safe: the event loop alone records."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, cap: int = 10_000) -> None:
        self._clock, self._cap = clock, cap
        self._logged: OrderedDict[tuple[str, str, str], float] = OrderedDict()  # oldest first

    def record(self, route: str, client: str, version: str) -> None:
        """Log that `client` at `version`, as the request's headers name them, called `route`."""
        now = self._clock()
        while self._logged and now - next(iter(self._logged.values())) >= _HOUR_S:
            self._logged.popitem(last=False)
        called = (route, _token(client), _token(version))
        if called not in self._logged and len(self._logged) >= self._cap:
            called = (route, "overflow", "overflow")
        if called not in self._logged:
            self._logged[called] = now
            logger.info("api caller: client=%s version=%s route=%s", called[1], called[2], route)
