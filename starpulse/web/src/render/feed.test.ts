import { describe, expect, it } from "vitest";
import { rowName } from "./feed";

describe("a machine row's name", () => {
  const LOCAL = "92ead411-c78b-4454-a63e-fcae6a3d6259";

  it("names a machine row keyed by a session UUID for its machine, and a task row for its task", () => {
    expect(rowName({ task: LOCAL, title: LOCAL }, "harness")).toBe("harness");
    expect(rowName({ task: "TASK-7", title: "TASK-7" }, "delivery")).toBe("TASK-7");
  });
});
