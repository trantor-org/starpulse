import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type Dispatch,
  type HTMLAttributes,
  type ReactNode,
  type SetStateAction,
} from "react";
import { useViewActive } from "./Kept";

type Show = Dispatch<SetStateAction<boolean>>;
type Register = (node: HTMLElement, show: Show) => () => void;
const Rows = createContext<Register | null>(null);

/** A scrolling box that mounts a row's contents only while its placeholder is in the viewport or its overscan. */
export function Viewport({
  rootMargin = "320px 0px",
  children,
  ...props
}: HTMLAttributes<HTMLDivElement> & { rootMargin?: string }) {
  const active = useViewActive();
  const root = useRef<HTMLDivElement>(null);
  const rows = useRef(new Map<HTMLElement, Show>());
  const observer = useRef<IntersectionObserver | null>(null);
  const register = useCallback<Register>((node, show) => {
    rows.current.set(node, show);
    observer.current?.observe(node);
    return () => {
      observer.current?.unobserve(node);
      rows.current.delete(node);
    };
  }, []);
  useEffect(() => {
    if (!active || typeof IntersectionObserver === "undefined") return;
    const watching = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          // a box that is not displayed reports every row gone: emptying them would move its scroll place on its return
          if (entry.rootBounds?.height === 0) continue;
          rows.current.get(entry.target as HTMLElement)?.(entry.isIntersecting);
        }
      },
      { root: root.current, rootMargin },
    );
    observer.current = watching;
    for (const node of rows.current.keys()) watching.observe(node);
    return () => {
      observer.current = null;
      watching.disconnect();
    };
  }, [active, rootMargin]);
  return (
    <Rows value={register}>
      <div ref={root} {...props}>
        {children}
      </div>
    </Rows>
  );
}

/** The light placeholder retained for an unmounted row keeps the scroll range stable at its last measured height, else the estimate. */
export function ViewportRow({
  initial,
  estimate,
  children,
}: {
  initial: boolean;
  estimate: number;
  children: ReactNode;
}) {
  const register = useContext(Rows);
  const row = useRef<HTMLDivElement>(null);
  const [shown, setShown] = useState(initial);
  useEffect(() => {
    const node = row.current;
    return node && register ? register(node, setShown) : undefined;
  }, [register]);
  // the height is read when the observer reports it, after layout, and kept in a ref: a shown row draws no different for it, so it is no render
  const measured = useRef(0);
  useEffect(() => {
    const node = row.current;
    if (!node || !shown || typeof ResizeObserver === "undefined") return;
    const watching = new ResizeObserver(() => void (measured.current = node.offsetHeight || measured.current));
    watching.observe(node);
    return () => watching.disconnect();
  }, [shown]);
  // the placeholder takes the last measured height as it replaces the contents, before paint: a write to the node, not a render
  useLayoutEffect(() => {
    if (!shown && measured.current && row.current) row.current.style.minBlockSize = `${measured.current}px`;
  }, [shown]);
  return (
    <div
      ref={row}
      className="viewport-row"
      data-viewport-row=""
      style={shown ? undefined : ({ minBlockSize: estimate } as CSSProperties)}
    >
      {shown ? children : null}
    </div>
  );
}
