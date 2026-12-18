const ID = /^(.*?)(\d+(?:\.\d+)*)$/;
/** Task ids by prefix then number, subtask numbers part by part (`TASK-2`, `TASK-2.1`, `TASK-10`): a plain compare, as `localeCompare` builds a collator on its first call and on each call that passes options. */
export const byId = (a: string, b: string) => {
  const [x, y] = [ID.exec(a), ID.exec(b)];
  if (!x || !y || x[1] !== y[1]) return a < b ? -1 : a > b ? 1 : 0;
  const [m, n] = [x[2].split("."), y[2].split(".")];
  const i = m.findIndex((part, at) => Number(part) !== Number(n[at]));
  return i < 0 ? m.length - n.length : Number(m[i]) - Number(n[i] ?? -1);
};
