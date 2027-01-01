import { spelled } from "../../tests/spelled";
import type { ClusterCell, ClusterPlace, ClustersModel } from "../../api";
import { v1Tasks } from "../../tests/v1Answers";
import type { ClusterTask } from "./foldClusters";

type P = [number, number];
const rect = (x0: number, y0: number, x1: number, y1: number): P[] => [
  [x0, y0],
  [x1, y0],
  [x1, y1],
  [x0, y1],
];

/** Where a drill draws a task: `polygon` and `own` as a cell has them. */
const place = (id: string, polygon: P[], own: P[] | null = null): ClusterPlace => ({ id, polygon, own });
const cell = (id: string, over: Partial<ClusterCell>): ClusterCell => ({
  id,
  title: `title ${id}`,
  state: "ready",
  lane: "Ready",
  type: "story",
  milestone: null,
  count: 1,
  held: 0,
  heldDirect: 0,
  waitsOn: [],
  drawnUnder: null,
  alternates: [],
  upstream: [],
  downstream: [],
  blockers: [],
  polygon: rect(0, 0, 1, 1),
  own: null,
  drill: [],
  children: [],
  ...over,
});

/** Two sectors the model draws as it sends them: TASK-10 holds 11 (which holds 12) and 13; TASK-20 holds 21, and its sector is an incident's. A task
 * holding others has its own cell inside its group, and the cells of what it holds tile the rest. Each sector and each task holding others carries
 * its drill, the same tasks laid out again on the whole circle: TASK-13 is a five-sided cell there, and TASK-12 six-sided in TASK-11's drill, so a
 * test can tell a drill's outline from the board's. `open` and `linked` are the model's own, not these cells' sum. */
export const clustersModel = (): ClustersModel => {
  const tenDrill = [
    place("TASK-10", rect(-0.7, -0.7, 0.7, 0.7), rect(-0.7, -0.7, 0.7, -0.3)),
    place("TASK-11", rect(-0.7, -0.3, 0, 0.7), rect(-0.7, -0.3, 0, 0.2)),
    place("TASK-12", rect(-0.7, 0.2, 0, 0.7)),
    place("TASK-13", [
      [0, -0.3],
      [0.35, -0.3],
      [0.7, -0.3],
      [0.7, 0.7],
      [0, 0.7],
    ]),
  ];
  const twentyDrill = [
    place("TASK-20", rect(-0.7, -0.7, 0.7, 0.7), rect(-0.7, -0.7, 0.7, 0)),
    place("TASK-21", rect(-0.7, 0, 0.7, 0.7)),
  ];
  const twelve = cell("TASK-12", {
    title: "The leaf",
    lane: "In progress",
    state: "working",
    milestone: "m-500",
    waitsOn: ["TASK-11"],
    drawnUnder: "TASK-11",
    upstream: ["TASK-10", "TASK-11"],
    polygon: rect(-0.9, 0.1, -0.5, 0.5),
  });
  const eleven = cell("TASK-11", {
    state: "waiting",
    lane: "Waiting",
    count: 2,
    held: 1,
    heldDirect: 1,
    waitsOn: ["TASK-10", "TASK-20"],
    drawnUnder: "TASK-10",
    alternates: ["TASK-20"],
    upstream: ["TASK-10", "TASK-20"],
    downstream: ["TASK-12"],
    blockers: [{ id: "TASK-11", held: 1 }],
    polygon: rect(-0.9, -0.25, -0.5, 0.5),
    own: rect(-0.9, -0.25, -0.5, 0.1),
    children: [twelve],
    drill: [
      place("TASK-11", rect(-0.7, -0.7, 0.7, 0.7), rect(-0.7, -0.7, 0.7, 0)),
      place("TASK-12", [
        [-0.7, 0],
        [0, 0],
        [0.7, 0],
        [0.7, 0.7],
        [0, 0.7],
        [-0.7, 0.7],
      ]),
    ],
  });
  const thirteen = cell("TASK-13", {
    waitsOn: ["TASK-10"],
    drawnUnder: "TASK-10",
    upstream: ["TASK-10"],
    polygon: rect(-0.5, -0.25, -0.1, 0.5),
  });
  const ten = cell("TASK-10", {
    state: "waiting",
    lane: "Waiting",
    count: 4,
    held: 3,
    heldDirect: 2,
    downstream: ["TASK-11", "TASK-12", "TASK-13"],
    blockers: [
      { id: "TASK-10", held: 3 },
      { id: "TASK-11", held: 1 },
    ],
    polygon: rect(-0.9, -0.5, -0.1, 0.5),
    own: rect(-0.9, -0.5, -0.1, -0.25),
    children: [eleven, thirteen],
    drill: tenDrill,
  });
  const twentyOne = cell("TASK-21", {
    state: "attention",
    lane: "Needs attention",
    waitsOn: ["TASK-20"],
    drawnUnder: "TASK-20",
    upstream: ["TASK-20"],
    polygon: rect(0.1, 0, 0.9, 0.5),
  });
  const twenty = cell("TASK-20", {
    state: "review",
    lane: "Review",
    count: 2,
    held: 1,
    heldDirect: 1,
    downstream: ["TASK-21"],
    blockers: [{ id: "TASK-20", held: 1 }],
    polygon: rect(0.1, -0.5, 0.9, 0.5),
    own: rect(0.1, -0.5, 0.9, 0),
    children: [twentyOne],
    drill: twentyDrill,
  });
  return {
    open: 9,
    linked: 6,
    blockers: [
      { id: "TASK-10", held: 3 },
      { id: "TASK-11", held: 1 },
      { id: "TASK-20", held: 1 },
    ],
    sectors: [
      {
        id: "TASK-10",
        name: "m-500",
        count: 4,
        incident: false,
        blockers: [
          { id: "TASK-10", held: 3 },
          { id: "TASK-11", held: 1 },
        ],
        polygon: rect(-0.9, -0.5, -0.1, 0.5),
        drill: tenDrill,
        roots: [ten],
      },
      {
        id: "TASK-20",
        name: "TASK-20",
        count: 2,
        incident: true,
        blockers: [{ id: "TASK-20", held: 1 }],
        polygon: rect(0.1, -0.5, 0.9, 0.5),
        drill: twentyDrill,
        roots: [twenty],
      },
    ],
  };
};

/** What a listed task or a stream card holds that the chart reads: a ready story that waits on nothing, `over` naming what differs. */
export const listed = (id: string, over: Partial<ClusterTask> = {}): ClusterTask => ({
  id,
  title: `title ${id}`,
  state: "ready",
  type: "story",
  milestone: null,
  dependencies: [],
  ...over,
});
export const waitsOn = (...ids: string[]) =>
  ids.map((id) => ({ kind: "TASK" as const, task: { id, key: id }, done: false }));

/** A Board's tasks: TASK-10 holds 11 (which holds 12) and 13, TASK-20 holds 21, which is parked on its incident; three tasks link to nothing and TASK-40 is Done. */
export const boardTasks = (): ClusterTask[] => [
  listed("TASK-10", { state: "waiting", milestone: "m-500" }),
  listed("TASK-11", { state: "waiting", dependencies: waitsOn("TASK-10") }),
  listed("TASK-12", { state: "working", milestone: "m-500", dependencies: waitsOn("TASK-11") }),
  listed("TASK-13", { milestone: "m-500", dependencies: waitsOn("TASK-10", "TASK-40") }),
  listed("TASK-20", { state: "review" }),
  listed("TASK-21", {
    state: "attention",
    dependencies: waitsOn("TASK-20").map((d) => ({ ...d, kind: "INCIDENT" })),
  }),
  listed("TASK-30"),
  listed("TASK-31"),
  listed("TASK-32"),
  listed("TASK-40", { state: "done" }),
];

/** `tasks` as one page of `GET /api/v1/tasks` answers them. */
export const tasksPage = (tasks = boardTasks(), position = 1) => spelled(v1Tasks(position, tasks));

/** The unmet waits of `tasks` as one page of `GET /api/v1/taskRelations` answers them. */
export const relationsPage = (tasks = boardTasks(), position = 1) => ({
  position,
  nextPageToken: "",
  taskRelations: tasks.flatMap((t) =>
    t.dependencies.map((d) => ({
      type: "WAITS_ON",
      taskKey: t.id,
      relatedTaskKey: d.task!.id,
      criterion: null,
      source: d.kind === "INCIDENT" ? { producer: "incident", key: "x" } : null,
      done: false,
    })),
  ),
});

/** A board of eleven sectors, 48 tasks in the first and 2 in the last, whose sixth, m-509 of three tasks, does not reach the rim. Each entry is
 * `id@milestone:the tasks it waits on`, `!` marking an incident's owner. */
const INNER_SECTOR_BOARD = `
10001@m-501: 10002@m-501:10001 10003@m-501:10002 10004@m-501:10002 10005@m-501:10003 10006@m-502: 10007@m-502:
10008@m-502: 10009@m-502:10007,10008 10010@m-502:10009 10011@m-502:10010 10012@m-503:10009 10013@m-503:10009
10014@m-503:10006 10015@m-503:10014 10016@m-503:10015 10017@m-503:10016 10018@m-503:10010,10014
10019@m-503:10007 10020@m-503:10015,10019,10010 10021@m-503:10012,10017 10022@m-503:10013,10018,10020
10023@m-503:10022,10021 10024@m-503:10007 10025@m-503:10006 10026@m-503:10024 10027@m-503:10024,10025
10028@m-503:10026,10027 10029@m-503:10028 10030@m-504:10019 10031@m-504:10030 10032@m-504:10009
10033@m-504:10005 10034@m-504:10018,10019 10035@m-504:10023,10033,10034 10036@m-505:10012 10037@m-505:10020
10038@m-505:10036 10039@m-506: 10040@m-506:10007,10039 10046@m-508: 10047@m-508: 10048@m-508:10095
10049@m-508:10046 10050@m-508:10010,10046,10047 10051@m-508:10050 10052@m-508:10047,10048,10049 10095@m-508:
10065@m-512: 10066@m-512: 10067@m-512:10065,10066 10068@m-512: 10069@m-512:10067,10068 10070@m-512:
10071@m-512:10067,10070 10072@m-512: 10073@m-512:10067,10072 10074@m-512:10067 10075@m-512:10067
10076@m-512:10069,10071,10073,10074,10075
10041@m-502: 10042@m-507: 10043@m-507:10042,10053,10078 10044@m-507:10043 10053@m-507: 10077@m-507:
10078@m-507:10077,10090 10079@m-507:10078 10090@m-507: 10092:10041 10094:10041,10042
10045:10062 10054:10062 10058@m-511:10062 10062@m-511: 10063@m-511:10062 10064@m-511:10058,10063
10055@m-508: 10056@m-508:10055 10057@m-508:10055
10080@m-509: 10081@m-509:10080 10082@m-509:10080,10081
10083@m-513: 10084@m-513:10083 10085@m-513:10084
10059@m-510:10093 10060@m-510:10059 10093@m-510:
10061: 10089:10061
10086: 10087:10086!
10088:10091 10091:`;
export const innerSectorTasks = (): ClusterTask[] =>
  INNER_SECTOR_BOARD.trim()
    .split(/\s+/)
    .map((entry) => {
      const [, id, milestone, waits] = /^(\d+)(?:@([^:]+))?:(.*)$/.exec(entry)!;
      return listed(`TASK-${id}`, {
        milestone: milestone ?? null,
        dependencies: waits
          .split(",")
          .filter(Boolean)
          .map((w) => ({
            ...waitsOn(`TASK-${w.replace("!", "")}`)[0],
            kind: w.endsWith("!") ? "INCIDENT" : "TASK",
          })),
      });
    });
