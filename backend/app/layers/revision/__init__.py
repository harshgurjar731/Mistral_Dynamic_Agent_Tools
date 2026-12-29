"""
Workflow revision layers — change a saved workflow from an instruction.

Chain, as assembled in ``app.layers``:

    RevisionContextLayer     load the workflow and what is wrong with it      (no LLM)
    RevisionDiagnosisLayer   read the failed run, and what steps can bind      (no LLM)
    RevisionIntentLayer      what edits and code fixes does the instruction mean
    RevisionPlanLayer        publish the plan                                  (no LLM)
    RevisionApplyLayer       carry the edits out on a copy                    (no LLM)
    RevisionNormaliseLayer   repair what the edits left inconsistent          (no LLM)
    RevisionValidationLayer  is the result runnable, and does it follow its rules (no LLM)
    RevisionRepairLayer      correct edits that failed or broke something
    RevisionCodeFixLayer     rebuild activity code, or correct a SQL query
    RevisionProofLayer       run the failed step again on the changed workflow
    RevisionDiffLayer        what exactly would change                        (no LLM)
    RevisionProposalLayer    record the proposal for the user to review       (no LLM)

The model is asked one thing — which edit operations the instruction means —
and never to produce a definition. Everything after that is deterministic, so
the same operations always produce the same workflow (see
``app.workflow_revisions.operations``).

An edit chosen directly in the UI (remove this step, make these parallel)
arrives with its operations already given; the intent layer then skips, and
the edit gets the same validation, diff and review as one said in words.

Nothing here writes to the stored workflow. Applying a proposal is a separate,
explicit step (``workflow_revision_service.apply``).

Once ``ctx.error`` is set, or the instruction needs clarifying, every layer
up to the proposal passes straight through to the proposal layer, which records
the turn. When the chain ends before it — a refused model, a crash, a stop —
``workflow_revision_service.propose`` records the turn itself, so there is always
an answer in the chat.
"""

from app.layers.revision.apply_layers import RevisionApplyLayer, RevisionNormaliseLayer
from app.layers.revision.context_layer import RevisionContextLayer
from app.layers.revision.fix_layers import (
    RevisionCodeFixLayer,
    RevisionDiagnosisLayer,
    RevisionPlanLayer,
)
from app.layers.revision.intent_layer import RevisionIntentLayer
from app.layers.revision.proof_layer import RevisionProofLayer
from app.layers.revision.repair_layer import RevisionRepairLayer
from app.layers.revision.review_layers import (
    RevisionDiffLayer,
    RevisionProposalLayer,
    RevisionValidationLayer,
)

__all__ = [
    "RevisionCodeFixLayer",
    "RevisionDiagnosisLayer",
    "RevisionPlanLayer",
    "RevisionContextLayer",
    "RevisionIntentLayer",
    "RevisionApplyLayer",
    "RevisionNormaliseLayer",
    "RevisionValidationLayer",
    "RevisionRepairLayer",
    "RevisionProofLayer",
    "RevisionDiffLayer",
    "RevisionProposalLayer",
]
