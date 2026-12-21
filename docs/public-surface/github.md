# `starpulse.github` public modules

- `starpulse.github.model.keeps`: `KEEPS`, the payload paths the GitHub adapter keeps for each event type it accepts, for a consumer that checks the paths it reads against them.
- `starpulse.github.adapters.outbound.github`: `GitHubAdapter`, whose `change_ref(url)` names a GitHub pull request URL as the `change:<adapter>:<id>` reference a task link stores.
