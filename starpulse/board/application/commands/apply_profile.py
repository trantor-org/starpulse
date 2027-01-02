"""Apply the validation profile a config names to the store, at a start and at each reload."""

import logging
from pathlib import Path

from sqlalchemy import Engine

from starpulse.board.model.validation_profile import ProfileRefused, read_profile_file
from starpulse.event_log.state.validation_profile import KeptProfile, keep_refusal, keep_rules

logger = logging.getLogger(__name__)


def apply_profile(engine: Engine, file: Path | None) -> KeptProfile:
    """Keep the rules of `file`, none without one. A refused file is logged and noted, and the applied rules stay."""
    try:
        rules = read_profile_file(file) if file else {}
    except ProfileRefused as refused:
        # either may hold a lone surrogate, which neither the store nor a log takes
        named, why = (text.encode(errors="backslashreplace").decode() for text in (str(file), str(refused)))
        logger.error("validation profile %s is refused: %s; the applied one stays", named, why)
        return keep_refusal(engine, named, why)
    return keep_rules(engine, rules)
