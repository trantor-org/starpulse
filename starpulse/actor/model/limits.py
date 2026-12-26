"""The times and counts the task actor holds a session to, which the `[session]` table sets."""

from typing import NamedTuple


class SessionLimits(NamedTuple):
    """`silence_s`, how long a working session may send no OTel record before its nudge; `attach_s`, how long a
    launched or resumed session has to report its start; `phase_s`, how long a working task may stay in one phase with
    no phase-final event before it is parked; `phase_resumes`, how often a holder is resumed in one phase."""

    #: Twice `liveness.CALL_BOUND_S`, so a call at its bound still leaves the session as long again to be heard.
    silence_s: float = 600.0
    #: A healthy dispatch reports within seconds.
    attach_s: float = 300.0
    phase_s: float = 6 * 3600.0
    phase_resumes: int = 3


#: The values of a board whose `[session]` table sets none.
DEFAULT_LIMITS = SessionLimits()
