// @vitest-environment jsdom
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { TaskView } from "./TaskView";
import { props, record } from "../../tests/taskViewFixtures";

const draw = (over: Partial<Parameters<typeof TaskView>[0]> = {}) =>
  renderToStaticMarkup(<TaskView {...props(over)} />);
const leftOf = (html: string) => html.slice(0, html.indexOf('class="tvcol tvrail"'));

describe("task dialog body", () => {
  it("draws a GFM table, a fenced block and a TASK-N link that opens that task", () => {
    const description =
      "| Field | Size |\n| --- | ---: |\n| Lane | 2 |\n\n```yaml\na: 1\n```\n\nSee TASK-1 for the rest.";
    const html = draw({ record: { ...record, description } });

    expect(html).toContain("<table>");
    expect(html).toContain('<th class="r">Size</th>');
    expect(html).toContain("<td>Lane</td>");
    expect(html).toContain("<pre>a: 1</pre>");
    expect(html).toMatch(/<a [^>]*data-task="TASK-1"[^>]*>TASK-1<\/a>/);
  });

  it("draws a PROP-N proposal id as a link that opens that task", () => {
    const html = draw({ record: { ...record, description: "Promoted from PROP-7." } });

    expect(html).toMatch(/<a [^>]*href="\?view=kanban&amp;task=PROP-7"[^>]*data-task="PROP-7"[^>]*>PROP-7<\/a>/);
  });

  it("draws inline code, bold and links in the description, plan, notes and a criterion", () => {
    const line = "Run `make lint` with **care** and read [the guide](https://example.com).";
    const html = draw({
      record: {
        ...record,
        description: line,
        plan: line,
        notes: line,
        acceptanceCriteria: [{ n: 1, text: line, checked: false }],
      },
    });

    expect(html.match(/<code>make lint<\/code>/g)).toHaveLength(4);
    expect(html.match(/<strong>care<\/strong>/g)).toHaveLength(4);
    expect(html.match(/<a href="https:\/\/example.com" target="_blank" rel="noopener">the guide/g)).toHaveLength(4);
    expect(html).not.toMatch(/`|\*\*/);
  });

  it("drops the creation signals: Duplicate Search, Duplicate Resolution and ADR Needed", () => {
    const description =
      "Intro.\n\n## Duplicate Search\n\nnone found\n\n## Background\n\nKept text.\n\n## ADR Needed\n\nNo\n\n## Duplicate Resolution\n\ndupes resolved\n\n```md\n## ADR Needed\n```";
    const html = draw({ record: { ...record, description } });

    for (const gone of ["Duplicate Search", "none found", "ADR Needed", "Duplicate Resolution", "dupes resolved"])
      expect(html, gone).not.toContain(gone);
    expect(html).toContain('<span class="ht">Background</span>');
    expect(html).toContain("Kept text.");
  });

  it("body sections: hides an empty plan, drops the Assignee line from Notes", () => {
    const blank = draw({ record: { ...record, plan: " \n " } });
    expect(blank).not.toContain("Implementation plan");

    const html = draw({
      record: {
        ...record,
        notes: "**Assignee:** bfd2745a-fede-456b-ab79-895a15a03de2\nChecked against the live config",
      },
    });
    const left = leftOf(html);
    expect(left).not.toContain("Definition of done");
    expect(left).toContain("Checked against the live config");
    expect(left).not.toContain("bfd2745a-fede-456b-ab79-895a15a03de2");
  });
});
