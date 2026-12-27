# Intake endpoints

```text
POST /intake/temporal-completion?workflow=<type>&source=<name>  Temporal's close callback (`Nexus-Operation-State`, `Nexus-Link` headers) with a sender adapter's
                   password as bearer; `source` names the runs instance (`temporal` when left out); writes the run's close to `runs:events`. 201 {accepted}; 400 for a missing state, link or workflow, 401 for a wrong token
POST /intake/grafana  a Grafana notice, with the `webhook_token_env` bearer; saved as one `alert-notice` event under the `grafana` adapter, answered 202 with no command run, 503 when the log took nothing; 404 where none is configured
```
