# `starpulse.board` public modules

- `starpulse.board`: the board the server calls directly (`NativeBoard`, whose methods are the writes and reads of tasks, milestones and docs, `Written`, `COMMENT_CAP`, the most characters a comment holds, and the `NativeScan` scan), the feed the board places tasks on (`BoardFeed`, `BoardStore`, `Followed`, `Resumable`) and `CommitKeys`.
- `starpulse.board.model.markdown`: `render(record)`, a task record as markdown.
- `starpulse.board.model.plain_text`: `render(record, *, done)`, a task record as the plain-text page `task show --text` prints.
- `starpulse.board.model.view`: `read_lane(state, phase=None, *, archived=False, done=None, working=None, waiting=None, final=None, phases=None)`, the lane a task reads in.
