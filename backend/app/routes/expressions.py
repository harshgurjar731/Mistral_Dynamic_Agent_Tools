"""
Expression-language routes (design §9.5–9.6): check and try transforms and
decision tables while editing them at plan review or in a saved workflow.
Nothing is saved here: an edited step is saved with its workflow, whose
validation compiles it again.

    GET  /expressions/functions   the functions and macros the language offers
    POST /expressions/check       compile a transform or table; a table's coverage problems
    POST /expressions/evaluate    run one on given inputs
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/expressions", tags=["Expressions"])


class StepBody(BaseModel):
    kind: Literal["transform", "decision"]
    definition: dict
    input_schemas: dict = Field(default_factory=dict)
    output_schema: dict = Field(default_factory=dict)
    examples: list = Field(default_factory=list, max_length=50)


class EvaluateBody(StepBody):
    inputs: dict = Field(default_factory=dict)


def _config(body: StepBody) -> dict:
    key = "expression_program" if body.kind == "transform" else "decision_table"
    return {key: body.definition, "input_schemas": body.input_schemas, "output_schema": body.output_schema}


@router.get("/functions")
async def functions() -> dict:
    from app.expressions import SIGNATURES
    from app.expressions.syntax import MACROS

    return {"functions": SIGNATURES, "macros": sorted(MACROS)}


@router.post("/check")
async def check(body: StepBody) -> dict:
    from app.step_makers import expression

    def work():
        problems, reproduced = expression.check(body.kind, body.definition, body.input_schemas,
                                                body.output_schema, body.examples)
        warnings: list = []
        if body.kind == "decision" and not problems:
            _, table = expression.compiled_for(_config(body))
            warnings = [p["message"] for p in table.check() if p.get("severity") == "warning"]
        return {"ok": not problems, "problems": problems, "warnings": warnings,
                "examples_reproduced": reproduced}

    return await asyncio.to_thread(work)


@router.post("/evaluate")
async def evaluate(body: EvaluateBody) -> dict:
    from app.expressions import ExpressionError
    from app.step_makers import expression

    try:
        output: Optional[Any] = await asyncio.to_thread(expression.run, _config(body), body.inputs)
    except ExpressionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"output": output}
