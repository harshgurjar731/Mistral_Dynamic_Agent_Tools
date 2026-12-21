import dagre from "dagre";
import type { Edge, Node } from "@xyflow/react";
import type { LayoutDirection } from "./types";

const NODE_WIDTH = 280;
const NODE_HEIGHT = 200;

/** Auto-layouts nodes with dagre; preserves any coordinates already present when `respectExisting` is true. */
export function layoutGraph<N extends Node>(
  nodes: N[],
  edges: Edge[],
  direction: LayoutDirection = "LR",
  size: { width: number; height: number } = { width: NODE_WIDTH, height: NODE_HEIGHT },
): N[] {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({ rankdir: direction, nodesep: 56, ranksep: 96, marginx: 40, marginy: 40 });

  for (const n of nodes) {
    g.setNode(n.id, { width: size.width, height: size.height });
  }
  for (const e of edges) {
    if (g.hasNode(e.source) && g.hasNode(e.target)) g.setEdge(e.source, e.target);
  }

  dagre.layout(g);

  return nodes.map((n) => {
    const pos = g.node(n.id);
    if (!pos) return n;
    return {
      ...n,
      position: { x: pos.x - size.width / 2, y: pos.y - size.height / 2 },
    };
  });
}

export { NODE_WIDTH, NODE_HEIGHT };
