# Harnesses endpoints

```text
GET /api/harnesses  {tiers, harnesses} as the last PUT set them, else from the config's `harnesses_file`; both empty with no file
PUT /api/harnesses  {tiers} and/or {harnesses: [each harness that changes, whole, as GET answers it]}, kept in the history
                   store, which `POST /api/tasks/{id}/start` checks too; 400 for a body that leaves a harness without every tier,
                   404 with no `harnesses_file`. A client that reads `harnesses_file` itself sees no PUT
```
