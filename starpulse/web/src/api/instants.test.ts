import { afterEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "./apiFetch";
import { epochResponse, epochs, instant } from "./instants";
import { spelled } from "../tests/spelled";

describe("instants", () => {
  it("reads each ISO 8601 time of a document as epoch seconds, however deep, and leaves the rest", () => {
    const wire = {
      at: "2026-09-21T14:15:50Z",
      steps: [{ at: "2026-09-21T14:15:50.250000Z", id: "2026-09-21" }],
      title: "2026-09-21T14:15:50Z",
      n: 3,
      none: null,
      until: "2026-09-21T07:15:50-07:00",
      pauses: { "claude-code": "2026-09-21T14:15:50Z" },
    };

    expect(epochs(wire)).toEqual({
      at: 1790000150,
      steps: [{ at: 1790000150.25, id: "2026-09-21" }],
      title: "2026-09-21T14:15:50Z",
      n: 3,
      none: null,
      until: 1790000150,
      pauses: { "claude-code": 1790000150 },
    });
    // the Clusters view and the stream read one parsed body, so a conversion must not write into it
    expect(wire.steps[0]!.at).toBe("2026-09-21T14:15:50.250000Z");
  });

  it("leaves a list under a map's name a list", () => {
    expect(epochs({ pauses: [{ harness: "claude-code", until: "2026-09-21T14:15:50Z" }] })).toEqual({
      pauses: [{ harness: "claude-code", until: 1790000150 }],
    });
  });

  it("walks neither a drawing's levels nor a record's copy of its drawing, which hold no time and are the largest part of the first reads", () => {
    const drawing = { levels: [{ states: [{ id: "ready", x: 1 }] }] };
    const record = { geometry: drawing, archivedOn: "2026-09-21T14:15:50Z" };

    expect(epochs(drawing).levels).toBe(drawing.levels);
    expect(epochs(record).geometry).toBe(drawing);
    expect(epochs(record).archivedOn).toBe(1790000150);
  });

  it("holds a time that is already epoch seconds", () => {
    expect(epochs({ at: 1790000150.5 })).toEqual({ at: 1790000150.5 });
  });

  it("writes epoch seconds as the ISO 8601 time with a Z an argument holds", () => {
    expect(instant(1790000150.25)).toBe("2026-09-21T14:15:50.250Z");
    expect(epochs({ at: instant(1790000150.25) })).toEqual({ at: 1790000150.25 });
  });

  it("reads a response's JSON as epoch seconds", async () => {
    const response = epochResponse(new Response(JSON.stringify(spelled({ data: { at: "2026-09-21T14:15:50Z" } }))));

    expect(await response.json()).toEqual({ data: { at: 1790000150 } });
  });

  describe("the page's fetch", () => {
    afterEach(() => vi.unstubAllGlobals());

    it("hands the page the times of a /graphql answer as the epoch seconds it drew before the wire held them as text", async () => {
      const wire = {
        data: {
          tasks: {
            items: [
              {
                id: "PROJ-1",
                created: "2026-09-21T14:13:20Z",
                entered: "2026-09-21T14:15:50.500000Z",
                updatedOn: "2026-09-21T14:16:00Z",
              },
            ],
          },
        },
      };
      vi.stubGlobal("fetch", async () => new Response(JSON.stringify(spelled(wire))));

      const answer = await (await apiFetch("/graphql", { method: "POST" })).json();

      expect(answer.data.tasks.items).toEqual([
        { id: "PROJ-1", created: 1790000000, entered: 1790000150.5, updatedOn: 1790000160 },
      ]);
    });
  });
});
