# Intake endpoints

```text
POST /intake/temporal-completion?workflow=<type>  Temporal's close callback (`Nexus-Operation-State`, `Nexus-Link` headers) with the `[[producers]]` bearer of a producer
                   named `temporal`; writes the run's close to `runs:events`. 201 {accepted}; 400 for a missing state, link or workflow, 401 for a wrong token
POST /intake/grafana  a Grafana notice, with the `webhook_token_env` bearer; saved as one `alert-notice` event under `webhook_producer`, answered 202 with no command run, 503 when the log took nothing; 404 where none is configured
```
