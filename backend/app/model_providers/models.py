"""Connections to other model providers. Never workspace-scoped: a row says itself who gets it."""

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text
from sqlalchemy.sql import func

from app.database import Base


class ModelProvider(Base):
    __tablename__ = "model_providers"

    id = Column(String, primary_key=True)                        # uuid4 hex
    #: The prefix of its models' names ("openai" in "openai:gpt-5"). Never changes:
    #: settings and agents hold it.
    slug = Column(String, nullable=False, unique=True)
    kind = Column(String, nullable=False)                        # see kinds.KINDS
    name = Column(String, nullable=False)
    base_url = Column(String, nullable=False)
    #: Encrypted with the vault's master key. None: the service needs none,
    #: or signs in as the VM's service account (kind "vertex").
    key_ciphertext = Column(Text, nullable=True)
    key_version = Column(Integer, nullable=False, default=1)
    key_hint = Column(String, nullable=True)                     # "••••3f9a"
    models_json = Column(Text, nullable=False, default="[]")
    all_workspaces = Column(Boolean, nullable=False, default=False)
    workspace_ids_json = Column(Text, nullable=False, default="[]")
    enabled = Column(Boolean, nullable=False, default=True)
    checked_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
