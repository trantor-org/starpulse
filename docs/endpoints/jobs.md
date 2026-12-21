# Jobs endpoints

```text
GET /api/jobs      {position, items, total, workflows, tied, domains, cues, pools, error}; the query is `offset` and `limit` (0 and 50 by default;
                   any other parameter, or a value out of range, is 422). It answers a page of the jobs, the runs workflows with a run in flight or in the last 24 hours, `total` counting them all, each with its latest run and its runner's `startUrl` (empty when the instance sets none) and none of its runs; `workflows` names every workflow, listed or not, with the config's domains and cues, the concurrency pools (`<instance>/<pool>`), and what a runs instance reported, beside the page. `tied` holds `{name, status, finishedAt}` of each unlisted job that the Board's writers or cues name, whatever `offset` and `limit` say; the Star Map draws its Board link from it. `starpulse doctor` reads every listed job, asking again with `limit` set to `total`
                   With `Accept: text/event-stream` and `from=<position>`: a `next` event for each change to the runs after it, a `JobsChange` holding its stream
                   `position`, the `rows` of the jobs it changed (each with its `name`, `domain`, `process`, `phase`, `group`, `note`, `steps`, times, `step`, `facts` and, in `job`, the list item) and the `pools` and `error` as they are now; a `runs:events` entry the Run History takes is one such change, for the job it names; 422 for no usable `from`, 410 `{error, code: "REREAD"}` when the
                   position is no longer held, and 503 when the runs' changes are unavailable
                   Each job also holds `phase` (`running` for a job with a run in flight, `queued`, `failed`, an aborted job included, `idle`
                   before any run, else `ok`); `note`, the line of the run the job is in, else of its newest failed run, empty when neither has
                   one to tell; `stepStatus`, each step's status in the first run in flight, else as the latest run left it; `step`, the step
                   that run is in; `runStartedAt`; `runCount`, the runs that began in the last 24 hours; and `failureShare`, of those
                   over, the share that failed (null when none is). A stream row's `job` holds the same
GET /api/jobs/<name>  one job, listed or not: the list item with its `active`, `failed` and `closed` runs, `runs`, the runs in flight
                   then the closed ones newest first, each `{key, status, line, url, live, startedAt, endedAt}`, and `p95Seconds`, the
                   95th percentile duration of the runs that began in the last 24 hours and ended; 404 for a name no instance serves
```
