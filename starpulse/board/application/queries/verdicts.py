"""The qa verdicts a lens gave a task, read from `task:verdicts` into the feed's `verdict` event."""

from starpulse.board.model.board_feed import BoardFeed


class Verdicts:
    """Publishes each `task:verdicts` entry its consumer is given as a `verdict` event.

    The consumer holds what arrived since the feed last acked, never the history, which the history store keeps.
    """

    def __init__(self, feed: BoardFeed) -> None:
        self._feed = feed

    def await_stream(self) -> None:
        """Nothing to say before the stream is reached: no verdicts is a correct view."""

    def handle_entry(self, entry_id: str, fields: dict) -> None:
        """Take one stream entry; one that is not a whole verdict is dropped."""
        try:
            verdict = {
                "task": fields["task"],
                "lens": fields["lens"],
                "round": fields["round"],
                "outcome": fields["outcome"],
                "reason": fields["reason"],
                "at": float(fields["time"]),
            }
        except KeyError, TypeError, ValueError:
            return
        self._feed.publish("verdict", verdict)
