# `starpulse.pulls` public modules

- `starpulse.pulls.adapters.outbound.pulls`: `PullStore`, the store the webhook deliveries and lifecycle events save to.
- `starpulse.pulls.adapters.outbound.card_prs`: `restater(changes, model, pulls, cited, delivered)`, `restate_all(model, restate)` and `saved(model, restate)`, which set the pull requests each task's card row holds from the store, so a test of a served board restates the rows it seeds.
