// The task view's Docs: the rail rows for a task's milestone, spec and linked docs, and the reader that draws one in the dialog's place.
import { useEffect, useEffectEvent, useState, type RefObject } from "react";
import { Md } from "./Markdown";
import { docLinks, fetchDoc, fetchDocs, fetchMilestone, linkedDocIds, type DocLink, type DocSummary, type MilestoneDoc, type TaskRecord } from "./taskViewModel";

type Loaded = { of: string; milestone: MilestoneDoc | null; docs: DocSummary[] };
const NOTHING: Loaded = { of: "", milestone: null, docs: [] };

type Linked = Pick<TaskRecord, "milestone" | "documentation">;
/** A read of a record's milestone and docs already sent, `of` naming what it was sent for. */
export interface DocsRead { of: string; read: Promise<Loaded> }

/** What a record's Docs read reads, empty when it names no milestone and links no doc. */
const wantedOf = ({ milestone, documentation }: Linked): string => (milestone || documentation?.length ? `${milestone}\n${(documentation ?? []).join("\n")}` : "");

/** Send the Docs read of `record`, or null when it names nothing to read. */
export function readDocs(record: Linked): DocsRead | null {
  const of = wantedOf(record);
  if (!of) return null;
  const read = async (): Promise<Loaded> => {
    const milestone = record.milestone ? await fetchMilestone(record.milestone) : null; // its specs are among the docs to name
    return { of, milestone, docs: await fetchDocs(linkedDocIds(record, milestone)) };
  };
  return { of, read: read() };
}

/**
 * The Docs rows for `record` and the milestone they open, read once `settled` says its own record has arrived, so the docs read
 * never shares the connection with the record read a click is waiting on; `sentRef` holds a read already sent as that record
 * arrived. A read the board refuses leaves its rows closed. `pending` is true until the read has answered.
 */
export function useDocs(record: Linked, settled: boolean, sentRef?: RefObject<DocsRead | null>): { links: DocLink[]; milestone: MilestoneDoc | null; pending: boolean } {
  const [loaded, setLoaded] = useState<Loaded>(NOTHING);
  const wanted = wantedOf(record); // a new record with the same links reads nothing again
  const shown = wanted ? loaded : NOTHING; // with nothing to load, what an earlier record loaded is not this one's
  // a read sent here is left in `sentRef`, so a record that opened the view already held is not read a second time
  const read = useEffectEvent(() => {
    const next = sentRef?.current?.of === wanted ? sentRef.current : readDocs(record);
    if (sentRef) sentRef.current = next;
    return next?.read;
  });
  useEffect(() => {
    if (!settled || !wanted) return;
    let live = true;
    void read()?.then((got) => { if (live) setLoaded(got); });
    return () => { live = false; };
  }, [wanted, settled]);
  return { links: docLinks(record, shown.milestone, shown.docs), milestone: shown.milestone, pending: wanted !== "" && loaded.of !== wanted };
}

/** One row per link; an openable row opens its doc in the reader and the open one is marked current. */
export function DocRows({ links, reading, open }: { links: DocLink[]; reading: string | null; open: (link: DocLink) => void }) {
  return <div className="docs">{links.map((link) => {
    const label = <><span className="kd">{link.kind}</span><span className="tt">{link.id && <b>{link.id}</b>}{link.title !== link.id && link.title}</span></>;
    return link.openable ? (
      <a key={`${link.kind} ${link.id}`} className="doc" href="#" aria-current={reading === link.id ? "true" : undefined}
        onClick={(e) => { e.preventDefault(); open(link); }}>{label}</a>
    ) : <div key={`${link.kind} ${link.id} ${link.title}`} className="doc">{label}</div>;
  })}</div>;
}

/** The text of `link`'s doc: the milestone's description, else the doc's body read from the board; null while it loads, "" when it cannot be read. */
function useBody(link: DocLink, milestone: MilestoneDoc | null): string | null {
  const [read, setRead] = useState<{ id: string; body: string } | null>(null);
  const own = link.kind === "Milestone";
  useEffect(() => {
    if (own) return;
    let live = true;
    void fetchDoc(link.id).then((doc) => live && setRead({ id: link.id, body: doc?.body ?? "" }));
    return () => { live = false; };
  }, [own, link.id]);
  if (own) return milestone?.description ?? "";
  return read?.id === link.id ? read.body : null;
}

/** A doc in the dialog's place, drawn by the same Markdown as a task's body; Back returns to the task. */
export function DocReader({ link, milestone, back, open }: { link: DocLink; milestone: MilestoneDoc | null; back: () => void; open: (id: string) => void }) {
  const body = useBody(link, milestone)?.replace(/^# .*\n+/, ""); // the title bar already names the doc
  return (
    <>
      <div className="docbar"><button className="cancelbtn" onClick={back}>← Back to task</button><span className="kd">{link.kind}</span><b>{link.id}</b></div>
      <div className="doctitle">{link.title}</div>
      {body === null ? <span className="none">Loading…</span> : body ? <Md text={body} open={open} /> : <span className="none">This doc has no text to show.</span>}
    </>
  );
}
