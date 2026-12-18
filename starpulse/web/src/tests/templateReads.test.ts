// Each built-in Template lists the paths it reads (`reads.ts`); a path the OpenAPI document lacks is one the page would 404 on.
import { describe, expect, it } from "vitest";
import openapi from "../../../schemas/openapi.json";

const lists = import.meta.glob<{ READS: string[] }>("/src/templates/*/reads.ts", { eager: true });
const folderOf = (path: string) => path.slice(0, path.lastIndexOf("/"));
const templates = [...new Set(Object.keys(import.meta.glob("/src/templates/*/*.tsx")).map(folderOf))];

/** Each path of a Template's fetch list the OpenAPI document does not hold, and each `/api/views` one; a Template with no list is named too. */
function offenders(folders: string[], fetched: Record<string, { READS: string[] }>): string[] {
  return folders.flatMap((folder) => {
    const reads = fetched[`${folder}/reads.ts`]?.READS;
    if (!reads?.length) return [`${folder} lists no reads`];
    return reads.filter((path) => !(path in openapi.paths) || path.startsWith("/api/views")).map((path) => `${folder} fetches ${path}`);
  });
}

/** The files whose `/api` literals a Template's page fetches. */
const sources = import.meta.glob<string>(["/src/{templates,features/kanban}/**/*.{ts,tsx}", "/src/api/kanbanReads.ts", "!/src/**/*.test.*"], { eager: true, query: "?raw", import: "default" });

/** Each `/api` path a source writes that no listed path matches, an interpolated or `{…}` segment matching any. */
function unlisted(code: Record<string, string>, listed: string[]): string[] {
  const patterns = listed.map((path) => new RegExp(`^${path.replace(/\{[^}]*\}/g, "[^/]+")}$`));
  return Object.entries(code).flatMap(([file, text]) =>
    [...text.matchAll(/["'`](\/api\/(?:\$\{[^}]*\}|[\w/{}.-])*)/g)]
      .map(([, path]) => path!.replace(/\$\{[^}]*\}/g, "x"))
      .filter((path) => !patterns.some((p) => p.test(path)))
      .map((path) => `${file} fetches ${path}`),
  );
}

describe("each Template's fetch list", () => {
  const listed = Object.values(lists).flatMap((list) => list.READS);
  // the task modal's writes, which a fetch list of reads does not hold
  const writes = ["/api/tasks/{id}/start"];

  it("holds every path the Templates' sources fetch", () => {
    expect(Object.keys(sources)).toContain("/src/features/kanban/taskViewModel.ts");
    expect(unlisted(sources, [...listed, ...writes])).toEqual([]);
    expect(unlisted({ "/own.tsx": 'fetch(`/api/cards/${id}`); fetch(`/api/tasks/${id}?x=1`)' }, listed)).toEqual(["/own.tsx fetches /api/cards/x"]);
  });

  it("names only list and detail paths of the OpenAPI document", () => {
    expect(templates).not.toEqual([]);
    expect(offenders(templates, lists)).toEqual([]);
  });

  it("is refused a path the document lacks, a View model read, and no list at all", () => {
    const folder = "/src/templates/own";
    const fed = { [`${folder}/reads.ts`]: { READS: ["/api/tasks", "/api/cards", "/api/views/{key}/model"] } };

    expect(offenders([folder, "/src/templates/bare"], fed)).toEqual([
      `${folder} fetches /api/cards`, `${folder} fetches /api/views/{key}/model`, "/src/templates/bare lists no reads",
    ]);
  });
});
