import type { Edge, MarkerType, Node } from "@xyflow/react";
import type { PlanBlueprint, PlanStep } from "@/types";
import { layoutGraph } from "./layout";
import type { StepDiffKind } from "./types";

export const PLAN_NODE_WIDTH = 230;
export const PLAN_NODE_HEIGHT = 96;

export interface PlanNodeData extends Record<string, unknown> {
  step: PlanStep;
  isEntry: boolean;
  /** How this round changed the step. A removed step is drawn faded. */
  diff?: StepDiffKind | undefined;
  /** Requirements of the user's this step carries out. */
  requirementCount: number;
  selected: boolean;
}

export type PlanFlowNode = Node<PlanNodeData, "plan">;

/** The planned workflow as React Flow nodes and edges, laid out left to right.
 *
 * Steps removed since the previous round are kept (faded, without edges) so
 * the user sees what went; added and modified steps carry a diff ring. */
export function blueprintToGraph(
  blueprint: PlanBlueprint,
  {
    previous,
    selectedId,
  }: { previous?: PlanBlueprint | undefined; selectedId?: string | null | undefined } = {},
): { nodes: PlanFlowNode[]; edges: Edge[] } {
  const diff = blueprint.diff ?? {};
  const added = new Set(diff.added ?? []);
  const modified = new Set(diff.modified ?? []);
  const removedSteps = (previous?.steps ?? []).filter((s) => (diff.removed ?? []).includes(s.id));

  const toNode = (step: PlanStep, kind?: StepDiffKind): PlanFlowNode => ({
    id: step.id,
    type: "plan",
    position: { x: 0, y: 0 },
    data: {
      step,
      isEntry: step.id === blueprint.entry_step,
      diff: kind ?? (added.has(step.id) ? "added" : modified.has(step.id) ? "modified" : undefined),
      requirementCount: step.requirements.length,
      selected: step.id === selectedId,
    },
  });

  const nodes = [
    ...blueprint.steps.map((s) => toNode(s)),
    ...removedSteps.map((s) => toNode(s, "removed")),
  ];
  const known = new Set(blueprint.steps.map((s) => s.id));
  const edges: Edge[] = blueprint.edges
    .filter((e) => known.has(e.from) && known.has(e.to))
    .map((e) => ({
      id: `${e.from}->${e.to}${e.label ? `:${e.label}` : ""}`,
      source: e.from,
      target: e.to,
      type: "smoothstep",
      markerEnd: { type: "arrowclosed" as MarkerType },
      style: { stroke: "var(--color-border)" },
      ...(e.label ? { label: e.label, labelStyle: { fontSize: 10 } } : {}),
    }));

  return {
    nodes: layoutGraph(nodes, edges, "LR", { width: PLAN_NODE_WIDTH, height: PLAN_NODE_HEIGHT }),
    edges,
  };
}
