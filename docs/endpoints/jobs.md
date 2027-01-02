# Jobs endpoints

```text
GET /api/v1/jobs   {jobs, nextPageToken, totalSize, position, workflows, tied, error, domains, cues, pools}; it takes `view`
                   (`BASIC` by default), `pageSize` (default 50; at most 250, or 25 in `FULL`) and `pageToken`, and `filter`
                   has no field. It answers a page of the jobs, the runs workflows with a run in flight or in the last 24
                   hours, `totalSize` counting them all, each with its latest run and its runner's `startUrl` (empty when
                   the instance sets none) and none of its runs; `workflows` names every workflow, listed or not, with the
                   config's domains and cues, the concurrency pools (`<instance>/<pool>`), and what a runs instance reported,
                   beside the page. `tied` holds `{id, name, status, finishedAt}` of each unlisted job that the Board's writers or
                   cues name, whatever page is asked for; the Star Map draws its Board link from it. `starpulse doctor` reads
                   every listed job, page by page. A job, a run and a row each have `id`, their row's UUID
                   With `Accept: text/event-stream` and `from=<position>`: a `next` event for each change to the runs after
                   it, `{position, rows, pools, error}`: the `rows` of the jobs it changed (each with its `name`, `domain`,
                   `process`, `phase`, `group`, `note`, `steps`, times, `step`, `facts` and, in `job`, the list item) and the
                   `pools` and `error` as they are now; a `runs:events` entry the Run History takes is one such change, for
                   the job it names; 422 for no usable `from`, 410 (reason `REREAD`) when the position is no longer held, and
                   503 when the runs' changes are unavailable
                   Each job also holds `phase` (`RUNNING` for a job with a run in flight, `QUEUED`, `FAILED`, an aborted job
                   included, `IDLE` before any run, else `OK`); `note`, the line of the run the job is in, else of its newest
                   failed run, empty when neither has one to tell; `stepStatus`, each step's status in the first run in
                   flight, else as the latest run left it; `step`, the step that run is in; `runStartedAt`; `runCount`, the
                   runs that began in the last 24 hours; and `failureShare`, of those over, the share that failed (null when
                   none is). A stream row's `job` holds the same
GET /api/v1/jobs/<name>
                   One job by `<instance>/<workflow>`, listed or not: the list item with its `active`, `failed` and `closed`
                   runs, `runs`, the runs in flight then the closed ones newest first, each
                   `{id, key, status, line, url, live, startedAt, endedAt}`, and `p95Seconds`, the 95th percentile duration of
                   the runs that began in the last 24 hours and ended; 404 for a name no instance serves
```
