// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubWrites } from "../../tests/taskViewFixtures";
import { NewTaskAction } from "./NewTask";

describe("the New task form's keys", () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  afterEach(() => {
    act(() => root.unmount());
    vi.unstubAllGlobals();
  });
  const dialog = () => host.querySelector('[role="dialog"]');
  const button = (text: string) => [...host.querySelectorAll("button")].find((b) => b.textContent!.startsWith(text))!;

  it("closes on Escape after a refused create that had dropped the focus out of the form", async () => {
    stubWrites(
      vi.fn<typeof fetch>(
        async () => new Response(JSON.stringify({ error: "the board is read-only" }), { status: 409 }),
      ),
    );
    act(() => root.render(<NewTaskAction lane="To Do" milestones={[]} created={() => {}} />));
    act(() => button("+ New task").click());
    const type = (label: string, value: string) => {
      const input = host.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`)!;
      act(() => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
    };
    type("Title", "Write the docs");
    type("Acceptance criterion #1", "Names every lane");
    for (const [label, value] of [
      ["Kind", "execute"],
      ["Size", "2"],
    ]) {
      const select = host.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!;
      act(() => {
        select.value = value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      });
    }
    // a browser drops the focus to the body when the pressed Create button is disabled; jsdom keeps it, so drop it here
    act(() => (document.activeElement as HTMLElement).blur());
    act(() => button("Create").click());
    // the form hears Escape only once its effect has taken the focus back, which can be after the alert shows
    await vi.waitFor(() => expect(document.activeElement).toBe(dialog()));

    act(
      () =>
        void document.activeElement!.dispatchEvent(
          new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
        ),
    );

    expect(dialog()).toBeNull();
  });
});
