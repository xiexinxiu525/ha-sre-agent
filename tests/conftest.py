from pathlib import Path

import pytest

from sre_agent.audit import AuditLog
from sre_agent.policy import Policy
from sre_agent.store import ChangeStore
from tests.fakes import FakeHA

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def policy() -> Policy:
    return Policy.load(ROOT / "config/policy.yaml")


@pytest.fixture
def ha() -> FakeHA:
    return FakeHA()


@pytest.fixture
def store(tmp_path) -> ChangeStore:
    return ChangeStore(tmp_path / "changes.db")


@pytest.fixture
def audit(tmp_path) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl")
