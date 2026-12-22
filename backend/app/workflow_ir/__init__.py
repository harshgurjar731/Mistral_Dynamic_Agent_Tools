"""
The typed workflow graph and its compiler (design §8).

    from app.workflow_ir import lift, check, lower
    ir = lift.from_context(ctx)
    ir, diagnostics = check.compile_ir(ir)
    definition = lower.lower(ir, bindings=…)
"""
