"""Tests determinísticos para kryonix-checkup e hermes-kanban-adapter.

Não invocam git nem hermes reais. Usam apenas stdlib + pytest.
Cobertura:
  - load_mission: presente, ausente, legado yaml.
  - safe_write: aceita dentro, recusa fora.
  - derive_observed_state: detecta divergences sem git real (mocks).
  - derive_kanban_candidates: cobre cada kind.
  - render_panel: inclui todos os campos.
  - parse do adapter: erro de arquivo, plano, idempotency-key estável.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def _load_module(name: str, file: Path):
    spec = importlib.util.spec_from_file_location(name, file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# Ordem importa: kryonix_state precisa estar em sys.modules ANTES do checkup
# ser executado, porque o checkup faz `from kryonix_state import ...` no
# momento do carregamento. Sem isso, spec_from_file_location não consegue
# resolver o import.
state_mod = _load_module("kryonix_state", SCRIPTS / "kryonix_state.py")
checkup = _load_module("kryonix_checkup", SCRIPTS / "kryonix-checkup.py")
adapter = _load_module("hermes_kanban_adapter", SCRIPTS / "hermes-kanban-adapter.py")


# ------------------------------ fixtures ------------------------------


@pytest.fixture
def example_mission() -> dict[str, Any]:
    return json.loads((ROOT / "examples" / "state.example.json").read_text())


@pytest.fixture
def fake_workspace(tmp_path: Path, example_mission: dict[str, Any]) -> Path:
    """Workspace sintético com .kryonix/mission.json e repos vazios."""
    ws = tmp_path / "ws"
    (ws / ".kryonix" / "checkups").mkdir(parents=True)
    (ws / ".kryonix" / "mission.json").write_text(
        json.dumps(example_mission, indent=2), encoding="utf-8"
    )
    for slug in ("kryonix", "kryonixos", "kryonix-vault"):
        (ws / "repos" / slug).mkdir(parents=True)
    return ws


# ------------------------------ load_mission ------------------------------


def test_load_mission_present(fake_workspace: Path, example_mission: dict[str, Any]):
    got = checkup.load_mission(fake_workspace)
    assert got["focus"]["mission_id"] == example_mission["focus"]["mission_id"]
    assert got["location"]["branch"] == "main"


def test_load_mission_missing(tmp_path: Path):
    ws = tmp_path / "empty"
    ws.mkdir()
    with pytest.raises(FileNotFoundError, match="missing mission.json"):
        checkup.load_mission(ws)


def test_load_mission_yaml_legacy_rejected(tmp_path: Path):
    ws = tmp_path / "legacy"
    (ws / ".kryonix").mkdir(parents=True)
    (ws / ".kryonix" / "mission.yaml").write_text(
        "schema_version: 1\nfocus:\n  project: x\n", encoding="utf-8"
    )
    with pytest.raises(NotImplementedError, match="mission.yaml detectado"):
        checkup.load_mission(ws)


# ------------------------------ safe_write ------------------------------


def test_safe_write_inside(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / ".kryonix").mkdir(parents=True)
    target = ws / ".kryonix" / "out.json"
    checkup.safe_write(ws, target, '{"ok": true}')
    assert target.read_text() == '{"ok": true}'


def test_safe_write_refuses_escape(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / ".kryonix").mkdir(parents=True)
    evil = tmp_path / "evil.txt"
    with pytest.raises(checkup.ScopeError):
        checkup.safe_write(ws, evil, "x")


def test_safe_write_refuses_inside_but_outside(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / ".kryonix").mkdir(parents=True)
    other = tmp_path / "ws" / "not-kryonix.txt"
    with pytest.raises(checkup.ScopeError):
        checkup.safe_write(ws, other, "x")


# ------------------------------ derive_observed_state ------------------------------


def test_derive_observed_state_no_git(monkeypatch, fake_workspace: Path, example_mission: dict[str, Any]):
    # Host real pode ter unidades systemd falhadas que poluem o teste.
    # Mockamos systemd para isolar a verificação.
    monkeypatch.setattr(checkup, "systemd_failed_local", lambda: {"available": False, "failed": []})
    observed = checkup.derive_observed_state(fake_workspace, example_mission)
    assert observed["schema_version"] == 1
    assert observed["mission_id"] == "KRY-001"
    assert "kryonixos" in observed["repos"]
    # Sem .git, present=False; não há divergência de branch (repo ausente).
    assert observed["divergence_count"] == 0


def test_derive_observed_state_branch_mismatch(monkeypatch, tmp_path: Path, example_mission: dict[str, Any]):
    ws = tmp_path / "ws"
    (ws / ".kryonix" / "checkups").mkdir(parents=True)
    (ws / ".kryonix" / "mission.json").write_text(
        json.dumps(example_mission, indent=2), encoding="utf-8"
    )
    repo = ws / "repos" / "kryonixos"
    repo.mkdir(parents=True)
    (repo / ".git").mkdir()  # apenas para passar a checagem de presence

    # Mocka git_status para simular branch divergente.
    def fake_git_status(repo_path: Path) -> dict[str, Any]:
        if repo_path.name == "kryonixos":
            return {"present": True, "path": str(repo_path), "branch": "feat/wrong",
                    "clean": True, "ahead": 0, "behind": 0, "untracked": 0,
                    "modified": 0, "detached": False}
        return {"present": False, "path": str(repo_path)}
    monkeypatch.setattr(checkup, "git_status", fake_git_status)
    monkeypatch.setattr(checkup, "systemd_failed_local", lambda: {"available": False, "failed": []})

    observed = checkup.derive_observed_state(ws, example_mission)
    kinds = [d["kind"] for d in observed["divergences"]]
    assert "branch_mismatch" in kinds


def test_derive_observed_state_detached_head(monkeypatch, tmp_path: Path, example_mission: dict[str, Any]):
    ws = tmp_path / "ws"
    (ws / ".kryonix" / "checkups").mkdir(parents=True)
    (ws / ".kryonix" / "mission.json").write_text(
        json.dumps(example_mission, indent=2), encoding="utf-8"
    )
    repo = ws / "repos" / "kryonixos"
    repo.mkdir(parents=True)
    (repo / ".git").mkdir()

    def fake(repo_path: Path) -> dict[str, Any]:
        if repo_path.name == "kryonixos":
            return {"present": True, "path": str(repo_path), "branch": "HEAD",
                    "clean": True, "ahead": 0, "behind": 0, "untracked": 0,
                    "modified": 0, "detached": True}
        return {"present": False, "path": str(repo_path)}
    monkeypatch.setattr(checkup, "git_status", fake)
    monkeypatch.setattr(checkup, "systemd_failed_local", lambda: {"available": False, "failed": []})

    observed = checkup.derive_observed_state(ws, example_mission)
    kinds = [d["kind"] for d in observed["divergences"]]
    assert "branch_mismatch" in kinds  # expected main, got HEAD
    assert "detached_head" in kinds


# ------------------------------ derive_kanban_candidates ------------------------------


def test_kanban_candidates_for_each_kind():
    base_observed = {
        "checked_at": "2026-07-28T00:00:00+00:00",
        "divergences": [
            {"kind": "systemd_failed", "scope": "user", "unit": "x.service", "since": ""},
            {"kind": "branch_mismatch", "repo": "kryonixos", "expected": "main", "actual": "feat/x"},
            {"kind": "working_tree_dirty", "repo": "kryonixos", "modified": 3, "untracked": 1},
            {"kind": "ahead_behind", "repo": "kryonixos", "ahead": 1, "behind": 0},
            {"kind": "detached_head", "repo": "kryonixos"},
        ],
    }
    cards = checkup.derive_kanban_candidates(base_observed)
    assert len(cards) == 5
    # Todos em triage.
    assert all(c["target_status"] == "triage" for c in cards)
    # detached_head deve ter prioridade P0.
    detached = next(c for c in cards if c["source_kind"] == "detached_head")
    assert detached["priority"] == "P0"


# ------------------------------ render_panel ------------------------------


def test_render_panel_includes_critical_fields(example_mission: dict[str, Any]):
    observed = {
        "checked_at": "2026-07-28T00:00:00+00:00",
        "divergence_count": 0,
    }
    panel = checkup.render_panel(example_mission, observed, [])
    assert "KRY-001" in panel
    assert "Restaurar Hermes no Glacier" in panel
    assert "2/7" in panel
    assert "kryonixos" in panel
    assert "glacier" in panel
    assert "duplicate-backup-mount" in panel
    assert "vault push" in panel  # focus_guard prohibited_topics


def test_render_panel_handles_missing_blocks():
    mission = {"focus": {}, "location": {}, "blockers": [], "next_action": {}, "focus_guard": {}}
    panel = checkup.render_panel(mission, {"checked_at": "x", "divergence_count": 0}, [])
    assert "VOCÊ ESTÁ AQUI" in panel
    assert "nenhum registrado" in panel


# ------------------------------ systemd parser ------------------------------


def test_systemd_parser_with_failed_units(monkeypatch):
    payload = json.dumps([
        {"unit": "a.service", "active": "failed", "sub": "failed", "description": "A"},
        {"unit": "b.service", "active": "active", "sub": "running", "description": "B"},
    ])
    monkeypatch.setattr(checkup.shutil, "which", lambda _: "/bin/systemctl")
    fake = subprocess.CompletedProcess(args=[], returncode=0, stdout=payload, stderr="")
    monkeypatch.setattr(checkup.subprocess, "run", lambda *a, **kw: fake)
    res = checkup.systemd_failed_local()
    assert res["available"] is True
    assert len(res["failed"]) == 1
    assert res["failed"][0]["unit"] == "a.service"


def test_systemd_parser_handles_garbage(monkeypatch):
    monkeypatch.setattr(checkup.shutil, "which", lambda _: "/bin/systemctl")
    fake = subprocess.CompletedProcess(args=[], returncode=0, stdout="not json", stderr="")
    monkeypatch.setattr(checkup.subprocess, "run", lambda *a, **kw: fake)
    res = checkup.systemd_failed_local()
    assert res["available"] is False
    assert res["failed"] == []


def test_systemd_parser_handles_missing_binary(monkeypatch):
    monkeypatch.setattr(checkup.shutil, "which", lambda _: None)
    res = checkup.systemd_failed_local()
    assert res["available"] is False
    assert res["failed"] == []


# ------------------------------ adapter ------------------------------


def test_adapter_dry_run_prints_commands(tmp_path: Path):
    cand = tmp_path / "cands.json"
    cand.write_text(json.dumps([
        {"title": "T1", "body": "B", "priority": "P1",
         "target_status": "triage", "source_kind": "branch_mismatch",
         "evidence": {"k": "v"}},
    ]))
    # adapter plan() deve produzir comando hermes correto.
    plan = adapter.plan(json.loads(cand.read_text()), board="kryonix")
    assert len(plan) == 1
    args = plan[0]["hermes_args"]
    assert args[0:2] == ["kanban", "create"]
    assert "--triage" in args
    assert "--board" in args and "kryonix" in args
    assert "--idempotency-key" in args


def test_adapter_idempotency_key_stable():
    c = {"title": "X", "body": "Y", "source_kind": "z"}
    k1 = adapter.idempotency_key(c)
    k2 = adapter.idempotency_key(c)
    assert k1 == k2
    assert len(k1) == 16


def test_adapter_idempotency_key_changes_with_payload():
    c1 = {"title": "X", "body": "Y"}
    c2 = {"title": "X", "body": "Z"}
    assert adapter.idempotency_key(c1) != adapter.idempotency_key(c2)


def test_adapter_board_exists_handles_hermes_failure(monkeypatch):
    def fake_hermes(args, bin_path, timeout=15):
        from subprocess import CompletedProcess
        return CompletedProcess(args, returncode=1, stdout="", stderr="hermes not found")
    monkeypatch.setattr(adapter, "hermes", fake_hermes)
    assert adapter.board_exists("/bin/hermes", "kryonix") is False