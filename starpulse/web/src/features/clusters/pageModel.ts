// The Clusters chart's model, derived in the page from the task list.
import type { ClustersModel } from "../../api";
import { foldClusters, type ClusterTask } from "./foldClusters";
import { keptTiles, outline } from "./treemap";

/** A derivation that keeps the layout of its last call, so a change that moves no cell (a lane move) lays nothing out again. */
export function pageModels() {
  const kept = keptTiles();
  return (
    tasks: readonly ClusterTask[],
    names: Readonly<Record<string, string>>,
    closed: readonly string[],
  ): ClustersModel => {
    const model = foldClusters(tasks, names, closed);
    kept.turn();
    outline(model, kept.tile);
    return model;
  };
}
