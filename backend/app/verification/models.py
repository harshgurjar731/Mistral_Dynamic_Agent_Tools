"""
Verification tables (design §15.2).

``verification_runs``      one verification of one workflow version, or one
                           shadow run; the report is JSON (no secret, no row
                           beyond the masked values a copy holds)
``verification_scenarios`` the scenarios of a workflow, generated or written by
                           a person, and who approved their expectations
"""

from sqlalchemy import Column, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class VerificationRunRecord(Base):
    __tablename__ = "verification_runs"

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    workflow = Column(String, nullable=False, index=True)
    version = Column(Integer, nullable=True)
    #: verification | shadow
    kind = Column(String, nullable=False, default="verification")
    #: running | passed | failed | error
    status = Column(String, nullable=False, default="running")
    #: The runner's isolation for code steps in this run (process | docker | gvisor | firecracker).
    isolation = Column(String, nullable=True)
    #: The live run a shadow run ran beside.
    live_execution_id = Column(String, nullable=True, index=True)
    report = Column(Text, nullable=False, default="{}")
    started_at = Column(DateTime, server_default=func.now())
    finished_at = Column(DateTime, nullable=True)


class ScenarioRecord(Base):
    __tablename__ = "verification_scenarios"
    __table_args__ = (UniqueConstraint("workspace_id", "workflow", "scenario_id", name="uq_verification_scenario"),)

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    workflow = Column(String, nullable=False, index=True)
    scenario_id = Column(String, nullable=False)
    #: The scenario (scenarios.normalise), JSON.
    definition = Column(Text, nullable=False, default="{}")
    #: decision:<step>:<rule> | exception:<name> | effect:<step> | typical | user | model
    source = Column(String, nullable=False, default="user")
    approved_by = Column(String, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    #: active | retired
    status = Column(String, nullable=False, default="active")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
