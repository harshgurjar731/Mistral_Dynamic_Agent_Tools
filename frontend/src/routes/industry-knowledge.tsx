import { createFileRoute, redirect } from "@tanstack/react-router";
import { z } from "zod";

const searchSchema = z.object({
  node: z.string().optional(),
  tab: z.string().optional(),
});

/** Industry knowledge is a view of the Catalog page; its old address leads there. */
export const Route = createFileRoute("/industry-knowledge")({
  validateSearch: searchSchema,
  beforeLoad: ({ search }) => {
    throw redirect({ to: "/ontology", search: { view: "industry", ...search }, replace: true });
  },
});
