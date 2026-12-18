// The Kanban Template's fetch list: every path it reads is in the OpenAPI document (`src/tests/templateReads.test.ts`).
import { KANBAN_READS } from "../../host/kanban";

export const READS: string[] = [
  ...Object.values(KANBAN_READS),
  // the task modal's and the start confirm's
  "/api/milestones/{id}", "/api/docs", "/api/docs/{id}", "/api/harnesses",
];
