// The prefix of the board's task keys (`CAP` in `CAP-12`), as the board's read last answered it: what text names a task by.
let held = "TASK";

// A read from a server that predates the prefix names none: text then names tasks by `TASK`, as a board does by default.
export const setTaskPrefix = (prefix: string) => {
  held = prefix || "TASK";
};

/** The pattern that matches a task id in text: the board's prefix, or a proposal's `PROP`, then a number. */
export const taskIdPattern = (flags = "") =>
  new RegExp(`(?:${held.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}|PROP)-\\d+`, flags);
