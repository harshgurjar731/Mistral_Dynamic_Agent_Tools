/** Try a use case: the rules a plan for it would be given, found the way planning finds them. */
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Loader2, Search } from "lucide-react";
import { businessRulesApi, errorMessage } from "@/api";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { BusinessRulesCard } from "./BusinessRulesCard";

export function RulesPreview() {
  const [goal, setGoal] = useState("");
  const preview = useMutation({ mutationFn: () => businessRulesApi.preview(goal.trim()) });
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">
        Describe an agent or workflow as you would on the planning page. You see the approved rules
        its plan would be given; nothing is built.
      </p>
      <Textarea
        rows={3}
        value={goal}
        onChange={(e) => setGoal(e.target.value)}
        placeholder="Approve residential mortgage applications and flag the ones that need a senior underwriter"
        aria-label="Use case"
      />
      <Button onClick={() => preview.mutate()} disabled={!goal.trim() || preview.isPending}>
        {preview.isPending ? (
          <Loader2 className="size-4 animate-spin" />
        ) : (
          <Search className="size-4" />
        )}
        Find its rules
      </Button>
      {preview.isError ? (
        <p className="text-xs text-red">{errorMessage(preview.error)}</p>
      ) : preview.data ? (
        <BusinessRulesCard fetched={preview.data} />
      ) : null}
    </div>
  );
}
