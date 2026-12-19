import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Queues } from "./Fanout";
import type { Pool } from "../../api";

const pools: Pool[] = [
  { name: "temporal/deliver", cap: 32, running: 5, queued: 0 },
  { name: "temporal/models", cap: 1, running: 1, queued: 2 },
  { name: "temporal/gpu-1", cap: 1, running: 0, queued: 0 },
];

describe("the navigator's Queues section", () => {
  it("draws a row per pool with running/cap, the queued runs and a meter", () => {
    const html = renderToStaticMarkup(<Queues pools={pools} />);

    expect(html).toContain("<h3>Queues</h3>");
    expect(html).toContain("<span>deliver</span>");
    expect(html).toContain(">5/32</b>");
    expect(html).toContain(">1/1 +2</b>");
    expect(html).toContain(">0/1</b>");
    expect(html).toContain("width:15.625%");
  });

  it("colours a busy pool amber, a full one red, and leaves an idle one uncoloured", () => {
    const html = renderToStaticMarkup(<Queues pools={pools} />);

    expect(html).toContain('class="q busy"');
    expect(html).toContain('class="q full"');
    expect(html).toContain('class="q"');
    expect(html.match(/class="q full"/g)).toHaveLength(1);
  });

  it("says there are no pools when the adapter reports none, and still draws the card", () => {
    for (const pools of [[], undefined]) {
      const html = renderToStaticMarkup(<Queues pools={pools} />);
      expect(html).toContain("<h3>Queues</h3>");
      expect(html).toContain("no pools");
    }
  });
});
