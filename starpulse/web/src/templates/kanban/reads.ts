// The Kanban Template's fetch list: every path it reads is in the OpenAPI document (`src/tests/templateReads.test.ts`).
import { KANBAN_READS } from "../../host/kanban";

export const READS: string[] = [
  ...Object.values(KANBAN_READS),
  // the task modal's, the new task form's and the start confirm's
  "/api/v1/docs/{id}",
  "/api/v1/harnesses",
  "/api/v1/taskKinds",
];
