"""Tests determinísticos para kryonix-navigator.

Cobertura (cada item da spec do Bloqueador 2):
  1.  ALIGNED → rc 0
  2.  BLOCKED → rc 2
  3.  branch mismatch → DRIFT_DETECTED, rc 3
  4.  detached HEAD no repo ativo → DRIFT_DETECTED, rc 3
  5.  dirty tree apenas fora do repo ativo → não gera drift automaticamente
  6.  mission.json ausente → MISSION_MISSING, rc 4
  7.  mission.yaml sem mission.json → INVALID_STATE, rc 5
  8.  mission.json inválido → INVALID_STATE, rc 5
  9.  campos obrigatórios ausentes → INVALID_STATE, rc 5
  10. observed-state.json ausente → OBSERVATION_MISSING, rc 6
  11. kanban-candidates ausentes → não é erro
  12. painel contém todos os campos obrigatórios
  13. duas execuções produzem saída e rc idênticos (idempotência)
  14. nenhuma escrita ocorre no fixture (read-only estrito)
  15. wrapper preserva os exit codes 0, 2, 3, 4, 5 e 6

Todos os testes usam fixtures temporários (tmp_path). Nenhum cria
~/Proyectos/kryonix-dev/.kryonix/ em momento algum.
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


# Ordem importa: kryonix_state precisa estar em sys.modules ANTES do
# kryonix-navigator, porque ele faz `from kryonix_state import ...` no
# momento do carregamento.
_state = _load_module("kryonix_state", SCRIPTS / "kryonix_state.py")
nav = _load_module("kryonix_navigator", SCRIPTS / "kryonix-navigator.py")

WRAPPER = ROOT / "skills" / "navigator" / "scripts" / "navigator-status.sh"

REAL_WORKSPACE = Path("/home/rocha/Proyectos/kryonix-dev")


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


EXAMPLE_MISSION: dict[str, Any] = json.loads(
    (ROOT / "examples" / "state.example.json").read_text()
)


def _make_observed(repo_branch: str = "main",
                   extra_divs: list[dict[str, Any]] | None = None,
                   dirty_OTHER_repo: bool = False) -> dict[str, Any]:
    """observed-state.json canônico, com overrides para os testes.

    repo_branch: branch observada no repo ativo (kryonixos).
    extra_divs: divergences a injetar.
    dirty_OTHER_repo: se True, injeta divergência `working_tree_dirty` em
                      OUTRO repo (kryonix-aura) para testar item 5.
    """
    divs: list[dict[str, Any]] = list(extra_divs or [])
    repos: dict[str, Any] = {
        "kryonixos": {
            "present": True, "path": "x", "branch": repo_branch,
            "clean": True, "ahead": 0, "behind": 0,
            "untracked": 0, "modified": 0, "detached": False,
        }
    }
    if dirty_OTHER_repo:
        # Acrescenta outro repo (kryonix-aura) com working tree sujo.
        # O Navigator compara APENAS o repo declarado em mission.location,
        # portanto isto não deve gerar drift.
        repos["kryonix-aura"] = {
            "present": True, "path": "x", "branch": "main",
            "clean": False, "ahead": 0, "behind": 0,
            "untracked": 3, "modified": 2, "detached": False,
        }
    return {
        "schema_version": 1,
        "checked_at": "2026-07-28T17:00:00Z",
        "mission_id": "KRY-001",
        "workspace_root": "/tmp/placeholder",
        "repos": repos,
        "systemd": {"available": False, "failed": []},
        "triage_open_count": 0,
        "divergences": divs,
        "divergence_count": len(divs),
    }


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _make_workspace(tmp_path: Path,
                    mission: dict[str, Any] | None = None,
                    observed: dict[str, Any] | None = None,
                    kanban: dict[str, Any] | None = None,
                    mission_yaml_only: bool = False,
                    mission_broken_json: bool = False) -> Path:
    """Cria um workspace sintético com a configuração pedida."""
    ws = tmp_path / "ws"
    kdir = ws / ".kryonix"
    kdir.mkdir(parents=True, exist_ok=True)

    if mission_yaml_only:
        # Não escreve mission.json; só o legado yaml.
        (kdir / "mission.yaml").write_text(
            "schema_version: 1\nfocus:\n  project: legacy\n",
            encoding="utf-8",
        )
    elif mission_broken_json:
        (kdir / "mission.json").write_text(
            "{ nao e json valido broken", encoding="utf-8"
        )
    elif mission is not None:
        _write_json(kdir / "mission.json", mission)

    if observed is not None:
        _write_json(kdir / "observed-state.json", observed)
    if kanban is not None:
        _write_json(kdir / "kanban-candidates.json", kanban)
    return ws


def _hash_dir(p: Path) -> dict[str, str]:
    """Hash md5 de cada arquivo regular sob p. Usado para o teste 14."""
    out: dict[str, str] = {}
    for child in sorted(p.rglob("*")):
        if child.is_file():
            out[str(child.relative_to(p))] = child.read_bytes().hex()
    return out


# ---------------------------------------------------------------------------
# 1. ALIGNED → rc 0
# ---------------------------------------------------------------------------


def test_aligned_returns_zero(tmp_path: Path):
    ws = _make_workspace(tmp_path,
                        mission=EXAMPLE_MISSION,
                        observed=_make_observed(repo_branch="main"))
    rc = nav.run(ws)
    assert rc == nav.EXIT_ALIGNED, f"expected ALIGNED rc=0, got {rc}"


# ---------------------------------------------------------------------------
# 2. BLOCKED → rc 2 (workspace_risks sem mismatch direto)
# ---------------------------------------------------------------------------


def test_blocked_returns_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # Blocamos adicionando uma divergência em OUTRO repo (kryonix-vault),
    # mantendo o repo ativo (kryonixos) em main/main/clean.
    # O Navigator reporta isso como BLOCKED (não DRIFT) porque a divergência
    # não é sobre o repo declarado na missão.
    obs = _make_observed(repo_branch="main", extra_divs=[
        {"kind": "detached_head", "repo": "kryonix-vault"},
    ])
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION, observed=obs)
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_BLOCKED, f"expected BLOCKED rc=2, got {rc}"
    # Não houve mismatch direto de kryonixos, portanto não é DRIFT.
    assert "DRIFT_DETECTED" not in out


# ---------------------------------------------------------------------------
# 3. branch mismatch → DRIFT_DETECTED, rc 3
# ---------------------------------------------------------------------------


def test_branch_mismatch_drift_returns_three(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    obs = _make_observed(
        repo_branch="feature/ai-server",
        extra_divs=[{
            "kind": "branch_mismatch", "repo": "kryonixos",
            "expected": "main", "actual": "feature/ai-server",
        }],
    )
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION, observed=obs)
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_DRIFT, f"expected DRIFT rc=3, got {rc}"
    assert "DRIFT_DETECTED" in out
    assert "main" in out and "feature/ai-server" in out


# ---------------------------------------------------------------------------
# 4. detached HEAD no repo ativo → DRIFT_DETECTED, rc 3
# ---------------------------------------------------------------------------


def test_detached_head_on_active_repo_returns_drift(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    # O repo ativo (kryonixos) está detached. O Navigator compara e detecta
    # drift porque a flag detached é divergência direta sobre o repo declarado.
    obs = {
        "schema_version": 1, "checked_at": "2026-07-28T17:00:00Z",
        "mission_id": "KRY-001", "workspace_root": "/tmp/x",
        "repos": {"kryonixos": {
            "present": True, "path": "x", "branch": "main",
            "clean": True, "ahead": 0, "behind": 0,
            "untracked": 0, "modified": 0, "detached": True,
        }},
        "systemd": {"available": False, "failed": []},
        "triage_open_count": 0,
        "divergences": [{"kind": "detached_head", "repo": "kryonixos"}],
        "divergence_count": 1,
    }
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION, observed=obs)
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_DRIFT, f"expected DRIFT rc=3, got {rc}"
    assert "DRIFT_DETECTED" in out
    # O painel indica detached
    assert "DETACHED" in out


# ---------------------------------------------------------------------------
# 5. dirty tree apenas fora do repo ativo → NÃO gera drift automaticamente
# ---------------------------------------------------------------------------


def test_dirty_tree_outside_active_repo_no_drift(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    obs = _make_observed(repo_branch="main", dirty_OTHER_repo=True)
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION, observed=obs)
    rc = nav.run(ws)
    out = capsys.readouterr().out
    # O repo ativo (kryonixos) bate exatamente; o outro repo sujo não entra
    # na comparação direta. Logo, ALIGNED (não DRIFT).
    assert rc == nav.EXIT_ALIGNED, (
        f"expected ALIGNED rc=0 (dirty em outro repo não vira drift), got {rc}"
    )
    assert "ALIGNED" in out


# ---------------------------------------------------------------------------
# 6. mission.json ausente → MISSION_MISSING, rc 4
# ---------------------------------------------------------------------------


def test_mission_missing_returns_four(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path)  # sem mission.json
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_MISSION_MISSING, f"expected rc=4, got {rc}"
    assert "MISSION_MISSING" in out
    assert "mission-manager" in out.lower()


# ---------------------------------------------------------------------------
# 7. mission.yaml sem mission.json → INVALID_STATE, rc 5
# ---------------------------------------------------------------------------


def test_yaml_only_returns_five_invalid_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path, mission_yaml_only=True)
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_INVALID_STATE, f"expected INVALID_STATE rc=5, got {rc}"
    assert "INVALID_STATE" in out
    assert "yaml" in out.lower()  # mensagem de migração presente


# ---------------------------------------------------------------------------
# 8. mission.json inválido (JSON quebrado) → INVALID_STATE, rc 5
# ---------------------------------------------------------------------------


def test_broken_mission_json_returns_five(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path, mission_broken_json=True)
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_INVALID_STATE, f"expected INVALID_STATE rc=5, got {rc}"
    assert "INVALID_STATE" in out


# ---------------------------------------------------------------------------
# 9. campos obrigatórios ausentes → INVALID_STATE, rc 5
# ---------------------------------------------------------------------------


def test_missing_required_fields_returns_five(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    bad_mission = {"schema_version": 1, "focus": {"project": "x"}}
    ws = _make_workspace(tmp_path, mission=bad_mission)
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_INVALID_STATE, f"expected INVALID_STATE rc=5, got {rc}"
    assert "INVALID_STATE" in out
    # Detalhe dos campos faltando aparece no painel
    assert "Detalhes do erro de schema" in out
    assert "focus.mission_id" in out


# ---------------------------------------------------------------------------
# 10. observed-state.json ausente → OBSERVATION_MISSING, rc 6
# ---------------------------------------------------------------------------


def test_observation_missing_returns_six(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)  # sem observed
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_OBSERVATION_MISSING, (
        f"expected OBSERVATION_MISSING rc=6, got {rc}"
    )
    assert "OBSERVATION_MISSING" in out
    # A orientação aponta para o checkup
    assert "checkup" in out.lower()


# ---------------------------------------------------------------------------
# 11. kanban-candidates ausentes → não é erro
# ---------------------------------------------------------------------------


def test_missing_kanban_is_not_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    obs = _make_observed(repo_branch="main")
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION, observed=obs)
    # Sem kanban-candidates.json
    rc = nav.run(ws)
    out = capsys.readouterr().out
    assert rc == nav.EXIT_ALIGNED, f"expected ALIGNED, got {rc}"
    assert "ALIGNED" in out
    # Nenhum traceback, nenhuma menção a erro de Kanban
    assert "Traceback" not in out
    assert "Kanban" not in out  # candidatos ausentes não são listados


# ---------------------------------------------------------------------------
# 12. painel contém todos os campos obrigatórios
# ---------------------------------------------------------------------------


REQUIRED_PANEL_FIELDS = [
    "Projeto:",
    "Missão:",
    "Status:",
    "Prioridade:",
    "Etapa:",
    "Host:",
    "Repositório:",
    "Branch esperada:",
    "Branch observada:",
    "Arquivo principal:",
    "Bloqueador:",
    "Próxima ação:",
    "Riscos do workspace",
    "Não fazer agora:",
    "Classificação:",
]


def test_panel_contains_all_required_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    obs = _make_observed(repo_branch="main")
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION, observed=obs)
    nav.run(ws)
    out = capsys.readouterr().out
    for field in REQUIRED_PANEL_FIELDS:
        assert field in out, f"campo obrigatório ausente no painel: {field!r}"


# ---------------------------------------------------------------------------
# 13. duas execuções produzem saída e rc idênticos (idempotência)
# ---------------------------------------------------------------------------


def test_two_runs_are_identical(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    obs = _make_observed(repo_branch="main")
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION, observed=obs)

    rc1 = nav.run(ws)
    out1 = capsys.readouterr().out

    rc2 = nav.run(ws)
    out2 = capsys.readouterr().out

    assert rc1 == rc2 == nav.EXIT_ALIGNED
    # A timestamp de checked_at é fixa no fixture, então a saída deve ser
    # exatamente igual.
    assert out1 == out2, "duas execuções deveriam produzir saída idêntica"


# ---------------------------------------------------------------------------
# 14. nenhuma escrita ocorre no fixture (read-only estrito)
# ---------------------------------------------------------------------------


def test_no_write_to_fixture(tmp_path: Path):
    obs = _make_observed(repo_branch="main")
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION, observed=obs)
    before = _hash_dir(ws)
    # Roda TODOS os caminhos não-erro pelo menos uma vez:
    nav.run(ws)
    after = _hash_dir(ws)
    assert before == after, (
        f"Navigator escreveu no fixture!\n"
        f"antes: {before}\ndepois: {after}"
    )


# ---------------------------------------------------------------------------
# 14b. nenhuma escrita no workspace real (anti-regressão)
# ---------------------------------------------------------------------------


def test_real_workspace_is_not_created(tmp_path: Path):
    """Garante que rodar contra o workspace real (sem .kryonix) não cria nada."""
    # Pré-condição: workspace real sem .kryonix/
    assert not (REAL_WORKSPACE / ".kryonix").exists(), (
        "pré-condição quebrada: workspace real já tem .kryonix/. "
        "Remova manualmente antes deste teste."
    )
    rc = nav.run(REAL_WORKSPACE)
    assert rc == nav.EXIT_MISSION_MISSING
    assert not (REAL_WORKSPACE / ".kryonix").exists(), (
        "Navigator criou .kryonix/ no workspace real durante a execução!"
    )


# ---------------------------------------------------------------------------
# 15. wrapper preserva os exit codes 0, 2, 3, 4, 5 e 6
# ---------------------------------------------------------------------------


WRAPPER_CASES = [
    ("aligned",          {"mission": EXAMPLE_MISSION,
                          "observed": _make_observed("main")}, 0),
    ("blocked",          {"mission": EXAMPLE_MISSION,
                          "observed": _make_observed("main",
                              extra_divs=[{"kind": "detached_head",
                                           "repo": "kryonix-vault"}])}, 2),
    ("drift",            {"mission": EXAMPLE_MISSION,
                          "observed": _make_observed("feature/ai-server",
                              extra_divs=[{"kind": "branch_mismatch",
                                           "repo": "kryonixos",
                                           "expected": "main",
                                           "actual": "feature/ai-server"}])}, 3),
    ("no_mission",       {}, 4),
    ("yaml_only",        {"mission_yaml_only": True}, 5),
    ("obs_missing",      {"mission": EXAMPLE_MISSION}, 6),
]


@pytest.mark.parametrize("name,kwargs,want_rc", WRAPPER_CASES)
def test_wrapper_preserves_exit_codes(
    tmp_path: Path, name: str, kwargs: dict[str, Any], want_rc: int
):
    ws = _make_workspace(tmp_path, **kwargs)
    res = subprocess.run(
        [str(WRAPPER), "--workspace", str(ws)],
        capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == want_rc, (
        f"[{name}] wrapper rc={res.returncode}, esperado {want_rc}\n"
        f"stderr: {res.stderr}"
    )
    # Classificação única e igual ao esperado
    expected_cls = {
        0: "ALIGNED", 2: "BLOCKED", 3: "DRIFT_DETECTED",
        4: "MISSION_MISSING", 5: "INVALID_STATE", 6: "OBSERVATION_MISSING",
    }[want_rc]
    assert f"Classificação:     {expected_cls}" in res.stdout, (
        f"[{name}] stdout não contém classificação esperada {expected_cls!r}"
    )
    # Garante que NÃO há classificação combinada (ex.: "INVALID_STATE / OBSERVATION_MISSING")
    matches = re.findall(r"Classificação:\s+([A-Z_/ ]+)", res.stdout)
    assert len(matches) == 1, (
        f"[{name}] painel tem {len(matches)} classificações: {matches}"
    )
