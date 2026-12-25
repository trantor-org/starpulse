// The Grafana Faro SDK, loaded by `timings.ts` once the Board has drawn: the web vitals and the page's own timings, and
// nothing else the SDK can gather (no console, error or resource capture).
import { WebVitalsInstrumentation, genShortID, initializeFaro } from "@grafana/faro-web-sdk";
import { sendThrough } from "./timings";

export function startFaro(url: string) {
  // the page id is what tells one load's values from another's
  const load = genShortID();
  const { api } = initializeFaro({
    url,
    app: { name: "starpulse" },
    isolate: true,
    pageTracking: { generatePageId: () => load },
    instrumentations: [new WebVitalsInstrumentation()],
  });
  // two equal timings in a row are two samples, not one
  sendThrough((name, ms, also) =>
    api.pushMeasurement({ type: "board", values: { [name]: ms, ...also } }, { skipDedupe: true }),
  );
}
