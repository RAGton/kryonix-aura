"""Tests determinísticos para kryonix-mission-manager (CLI dry-run).

Cobertura (mapa da spec):
  1. Parser — comandos status/allowed/plan, --target obrigatório,
     comando desconhecido.
  2. Status — cada um dos 5 lifecycles.
  3. Allowed — ordem determinística para cada estado.
  4. Plan — 6 cenários (incluindo SAME_STATE e TERMINAL_STATE).
  5. Parsing estrito de --target (rejeita lowercase, whitespace, etc.).
  6. Delegação real via monkeypatch em MissionModel.
  7. Loader — chamado uma vez; exceções mapeadas para exit codes.
  8. stdout/stderr separados — sucesso JSON puro, erro stderr puro.
  9. Pureza — auditoria AST (zero open/subprocess/rede/imports proibidos).
 10. Imutabilidade — missão intacta após build_*, model intacto.
 11. Dry-run — nenhum arquivo criado em workspace real.

A CLI é carregada via importlib.util.spec_from_file_location (mesmo
padrão usado nos outros 4 arquivos de teste do projeto), porque o
script tem nome com hífen e não é importável via `import` direto.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
WORKSPACE_REAL = Path("/home/rocha/Proyectos/kryonix-dev")


def _load_module(name: str, file: Path):
    spec = importlib.util.spec_from_file_location(name, file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# Carrega o adapter e suas dependências (kryonix_state precisa estar
# em sys.modules ANTES do adapter, que faz `from kryonix_state import ...`).
_state = _load_module("kryonix_state", SCRIPTS / "kryonix_state.py")
_model = _load_module("kryonix_mission_model", SCRIPTS / "kryonix_mission_model.py")
mm = _load_module("kryonix_mission_manager", SCRIPTS / "kryonix-mission-manager.py")

EXAMPLE_MISSION: dict = json.loads(
    (ROOT / "examples" / "state.example.json").read_text()
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_workspace(tmp_path: Path,
                    mission: dict | None = EXAMPLE_MISSION,
                    yaml_only: bool = False,
                    broken_json: bool = False) -> Path:
    ws = tmp_path / "ws"
    kdir = ws / ".kryonix"
    kdir.mkdir(parents=True, exist_ok=True)
    if yaml_only:
        (kdir / "mission.yaml").write_text(
            "schema_version: 1\nfocus:\n  project: x\n",
            encoding="utf-8",
        )
    elif broken_json:
        (kdir / "mission.json").write_text(
            "{ NOT VALID JSON", encoding="utf-8"
        )
    elif mission is not None:
        (kdir / "mission.json").write_text(
            json.dumps(mission, indent=2), encoding="utf-8"
        )
    return ws


def _model_with(state: str) -> dict:
    """Retorna uma cópia do exemplo com lifecycle.state alterado."""
    m = json.loads(json.dumps(EXAMPLE_MISSION))
    m["lifecycle"]["state"] = state
    return m


# ---------------------------------------------------------------------------
# 1. Parser
# ---------------------------------------------------------------------------


def test_parser_status_no_args(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    rc = mm.run(["--workspace", str(ws), "status"])
    assert rc == mm.EXIT_OK


def test_parser_allowed(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    rc = mm.run(["--workspace", str(ws), "allowed"])
    assert rc == mm.EXIT_OK


def test_parser_plan_with_target(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    rc = mm.run(["--workspace", str(ws), "plan", "--target", "ACTIVE"])
    assert rc == mm.EXIT_OK


def test_parser_plan_without_target_returns_usage_error(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    rc = mm.run(["--workspace", str(ws), "plan"])
    # argparse usa SystemExit com código 2 em erro de uso.
    assert rc == mm.EXIT_USAGE


def test_parser_unknown_command_returns_usage_error(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    rc = mm.run(["--workspace", str(ws), "nope"])
    assert rc == mm.EXIT_USAGE


def test_parser_unknown_argument_returns_usage_error(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    rc = mm.run(["--workspace", str(ws), "--foo"])
    assert rc == mm.EXIT_USAGE


# ---------------------------------------------------------------------------
# 2. Status para cada lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["NEW", "ACTIVE", "PAUSED",
                                    "COMPLETED", "CANCELLED"])
def test_status_for_each_lifecycle(tmp_path: Path, state: str):
    ws = _make_workspace(tmp_path, mission=_model_with(state))
    # Captura stdout via print interception.
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mm.run(["--workspace", str(ws), "status"])
    assert rc == mm.EXIT_OK
    payload = json.loads(buf.getvalue())
    assert payload == {
        "command": "status",
        "current_state": state,
        "dry_run": True,
        "terminal": state in ("COMPLETED", "CANCELLED"),
    }


# ---------------------------------------------------------------------------
# 3. Allowed: ordem determinística
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state,expected", [
    ("NEW", ["ACTIVE"]),
    ("ACTIVE", ["PAUSED", "COMPLETED", "CANCELLED"]),
    ("PAUSED", ["ACTIVE", "CANCELLED"]),
    ("COMPLETED", []),
    ("CANCELLED", []),
])
def test_allowed_for_each_state(tmp_path: Path, state: str,
                                expected: list[str]):
    ws = _make_workspace(tmp_path, mission=_model_with(state))
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mm.run(["--workspace", str(ws), "allowed"])
    assert rc == mm.EXIT_OK
    payload = json.loads(buf.getvalue())
    assert payload["command"] == "allowed"
    assert payload["current_state"] == state
    assert payload["dry_run"] is True
    assert payload["allowed_transitions"] == expected


def test_allowed_order_matches_model(tmp_path: Path):
    """A ordem do payload vem diretamente de MissionModel.allowed_transitions()."""
    ws = _make_workspace(tmp_path)
    # ACTIVE: 3 transições.
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mm.run(["--workspace", str(ws), "allowed"])
    payload = json.loads(buf.getvalue())
    expected = [s.value for s in mm.MissionModel.from_mapping(
        EXAMPLE_MISSION
    ).allowed_transitions()]
    assert payload["allowed_transitions"] == expected


# ---------------------------------------------------------------------------
# 4. Plan: 6 cenários da spec
# ---------------------------------------------------------------------------


PLAN_CASES = [
    # (current, target, decision, reason, would_change)
    ("ACTIVE",    "PAUSED",    "TRANSITION_ALLOWED", "transition_allowed",   True),
    ("ACTIVE",    "ACTIVE",    "INVALID_TRANSITION", "same_state",            False),
    ("COMPLETED", "ACTIVE",    "INVALID_TRANSITION", "terminal_state",        False),
    ("COMPLETED", "COMPLETED", "INVALID_TRANSITION", "same_state",            False),
    ("NEW",       "PAUSED",    "INVALID_TRANSITION", "transition_not_allowed", False),
    ("PAUSED",    "CANCELLED", "TRANSITION_ALLOWED", "transition_allowed",   True),
]


@pytest.mark.parametrize("src,tgt,decision,reason,would_change", PLAN_CASES)
def test_plan_scenarios(tmp_path: Path, src: str, tgt: str,
                        decision: str, reason: str, would_change: bool):
    ws = _make_workspace(tmp_path, mission=_model_with(src))
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mm.run(["--workspace", str(ws), "plan", "--target", tgt])
    assert rc == mm.EXIT_OK  # transição recusada ainda é execução OK (dry-run)
    payload = json.loads(buf.getvalue())
    assert payload == {
        "command": "plan",
        "current_state": src,
        "requested_state": tgt,
        "decision": decision,
        "reason": reason,
        "would_change": would_change,
        "dry_run": True,
    }


# ---------------------------------------------------------------------------
# 5. Parsing estrito de --target
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    "active", "Active", "ACTIVE ", " NEW",
    "UNKNOWN", "", "paused",
])
def test_plan_strict_rejects_non_canonical_targets(tmp_path: Path, bad: str):
    ws = _make_workspace(tmp_path)
    import io, contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = mm.run(["--workspace", str(ws), "plan", "--target", bad])
    assert rc == mm.EXIT_INVALID_STATE
    assert out.getvalue() == ""  # stdout vazio em erro
    assert "INVALID_STATE" in err.getvalue()


# ---------------------------------------------------------------------------
# 6. Delegação real via monkeypatch
# ---------------------------------------------------------------------------


def test_status_delegates_to_mission_model(tmp_path: Path, monkeypatch):
    ws = _make_workspace(tmp_path)
    calls = {"from_mapping": 0, "is_terminal": 0}

    real_from = mm.MissionModel.from_mapping
    real_terminal = mm.MissionModel.is_terminal

    def spy_from(mission):
        calls["from_mapping"] += 1
        return real_from(mission)

    def spy_terminal(self):
        calls["is_terminal"] += 1
        return real_terminal(self)

    monkeypatch.setattr(mm.MissionModel, "from_mapping", staticmethod(spy_from))
    monkeypatch.setattr(mm.MissionModel, "is_terminal", spy_terminal)

    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mm.run(["--workspace", str(ws), "status"])

    assert calls["from_mapping"] == 1
    assert calls["is_terminal"] == 1


def test_allowed_delegates_to_mission_model(tmp_path: Path, monkeypatch):
    ws = _make_workspace(tmp_path)
    calls = {"from_mapping": 0, "allowed_transitions": 0}

    real_from = mm.MissionModel.from_mapping
    real_allowed = mm.MissionModel.allowed_transitions

    def spy_from(mission):
        calls["from_mapping"] += 1
        return real_from(mission)

    def spy_allowed(self):
        calls["allowed_transitions"] += 1
        return real_allowed(self)

    monkeypatch.setattr(mm.MissionModel, "from_mapping", staticmethod(spy_from))
    monkeypatch.setattr(mm.MissionModel, "allowed_transitions", spy_allowed)

    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mm.run(["--workspace", str(ws), "allowed"])

    assert calls["from_mapping"] == 1
    assert calls["allowed_transitions"] == 1


def test_plan_delegates_to_plan_transition(tmp_path: Path, monkeypatch):
    ws = _make_workspace(tmp_path)
    calls = {"from_mapping": 0, "plan_transition": 0}

    real_from = mm.MissionModel.from_mapping
    real_plan = mm.MissionModel.plan_transition

    def spy_from(mission):
        calls["from_mapping"] += 1
        return real_from(mission)

    def spy_plan(self, target):
        calls["plan_transition"] += 1
        return real_plan(self, target)

    monkeypatch.setattr(mm.MissionModel, "from_mapping", staticmethod(spy_from))
    monkeypatch.setattr(mm.MissionModel, "plan_transition", spy_plan)

    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mm.run(["--workspace", str(ws), "plan", "--target", "PAUSED"])

    assert calls["from_mapping"] == 1
    assert calls["plan_transition"] == 1


# ---------------------------------------------------------------------------
# 7. Loader: chamado uma vez; exceções mapeadas
# ---------------------------------------------------------------------------


def test_loader_called_once_per_run(tmp_path: Path, monkeypatch):
    ws = _make_workspace(tmp_path)
    calls = {"load_mission": 0}
    real_load = mm.load_mission

    def spy_load(workspace):
        calls["load_mission"] += 1
        return real_load(workspace)

    monkeypatch.setattr(mm, "load_mission", spy_load)

    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mm.run(["--workspace", str(ws), "status"])

    assert calls["load_mission"] == 1


def test_loader_file_not_found_returns_4(tmp_path: Path):
    ws = tmp_path / "empty"  # sem .kryonix
    import io, contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = mm.run(["--workspace", str(ws), "status"])
    assert rc == mm.EXIT_MISSION_MISSING
    assert out.getvalue() == ""
    assert "MISSION_MISSING" in err.getvalue()


def test_loader_yaml_legacy_returns_6(tmp_path: Path):
    ws = _make_workspace(tmp_path, yaml_only=True)
    import io, contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = mm.run(["--workspace", str(ws), "status"])
    assert rc == mm.EXIT_LOAD_ERROR
    assert out.getvalue() == ""
    assert err.getvalue().strip() == "LOAD_ERROR: legacy mission.yaml is not supported"


def test_loader_broken_json_returns_6(tmp_path: Path):
    ws = _make_workspace(tmp_path, broken_json=True)
    import io, contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = mm.run(["--workspace", str(ws), "status"])
    assert rc == mm.EXIT_LOAD_ERROR
    assert out.getvalue() == ""
    assert err.getvalue().strip() == "LOAD_ERROR: mission.json contains invalid JSON"


def test_loader_invalid_lifecycle_returns_5(tmp_path: Path):
    bad = json.loads(json.dumps(EXAMPLE_MISSION))
    del bad["lifecycle"]
    ws = _make_workspace(tmp_path, mission=bad)
    import io, contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = mm.run(["--workspace", str(ws), "status"])
    assert rc == mm.EXIT_INVALID_STATE
    assert out.getvalue() == ""
    assert "INVALID_STATE" in err.getvalue()


def test_no_direct_open_in_script():
    """Auditoria estática: zero `open()` direto no script."""
    src_path = SCRIPTS / "kryonix-mission-manager.py"
    src = src_path.read_text(encoding="utf-8")
    # Remove comentários e docstrings antes de checar.
    import ast
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "open":
                # Pode ser só menção em docstring; ast não filtra.
                # Linha real onde open() aparece.
                src_line = src.splitlines()[node.lineno - 1].strip()
                if src_line.startswith("#") or '"""' in src_line:
                    continue
                pytest.fail(f"open() direto no script: linha {node.lineno}: "
                            f"{src_line}")
    # Também checa string literal 'open(' fora de docstring:
    for lineno, line in enumerate(src.splitlines(), 1):
        if "open(" in line and not line.strip().startswith("#"):
            # Permite apenas se for parte de string/docstring (heurística simples).
            if '"""' in line or "'''" in line:
                continue
            pytest.fail(f"open( literal encontrado no script: linha {lineno}")


# ---------------------------------------------------------------------------
# 8. stdout/stderr separados
# ---------------------------------------------------------------------------


def test_success_stdout_is_only_json_and_stderr_empty(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    import io, contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = mm.run(["--workspace", str(ws), "status"])
    assert rc == mm.EXIT_OK
    payload = json.loads(out.getvalue())
    assert payload["command"] == "status"
    assert err.getvalue() == ""


def test_error_stdout_empty_stderr_has_message(tmp_path: Path):
    ws = tmp_path / "empty"
    import io, contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = mm.run(["--workspace", str(ws), "status"])
    assert rc != mm.EXIT_OK
    assert out.getvalue() == ""
    assert "MISSION_MISSING" in err.getvalue()


# ---------------------------------------------------------------------------
# 9. Pureza: auditoria AST
# ---------------------------------------------------------------------------


def test_script_does_not_import_forbidden_symbols():
    """Imports proibidos no script — incluindo símbolos privados do
    modelo e qualquer biblioteca de I/O/rede/subprocess.

    Note: `print(...)` é PERMITIDO porque é a única forma de emitir o
    JSON de saída em stdout (não escrevemos arquivos). `open(...)` é
    proibido (loader deve ser o único caminho de leitura)."""
    import ast
    src_path = SCRIPTS / "kryonix-mission-manager.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))

    forbidden_imports = {
        # Símbolos privados do modelo (proibidos pela spec)
        "_TRANSITION_TARGETS", "ALLOWED_TRANSITIONS", "TERMINAL_STATES",
        "_parse_state", "_parse_lifecycle_state",
        # Bibliotecas de I/O / rede / subprocess
        "subprocess", "urllib", "urllib3", "requests", "socket",
        "ssl", "ftplib", "smtplib", "asyncio", "http",
        # argparse é PERMITIDO (a CLI precisa); outros stdlib NÃO.
        "shutil", "uuid", "random", "time", "datetime",
    }
    forbidden_calls = {
        "open",  # zero abertura de arquivo
    }

    found_imports: list[str] = []
    found_calls: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in forbidden_imports:
                    found_imports.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                full = f"{mod}.{alias.name}" if mod else alias.name
                if (mod.split(".")[0] if mod else "") in forbidden_imports \
                        or alias.name in forbidden_imports \
                        or full in forbidden_imports:
                    found_imports.append(f"from {mod} import {alias.name}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in forbidden_calls:
                found_calls.append(f"{node.func.id} at line {node.lineno}")

    assert not found_imports, (
        f"imports proibidos: {found_imports}"
    )
    assert not found_calls, (
        f"chamadas proibidas: {found_calls}"
    )


# ---------------------------------------------------------------------------
# 10. Imutabilidade
# ---------------------------------------------------------------------------


def test_build_payloads_do_not_mutate_mission():
    mission = json.loads(json.dumps(EXAMPLE_MISSION))
    snapshot = json.loads(json.dumps(mission))
    model = mm.MissionModel.from_mapping(mission)
    mm.build_status_payload(model)
    mm.build_allowed_payload(model)
    mm.build_plan_payload(model, "PAUSED")
    assert mission == snapshot


def test_run_does_not_mutate_mission(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    # Recarrega a missão dentro do tmp_path (cópia serializada).
    mission_path = ws / ".kryonix" / "mission.json"
    before = mission_path.read_bytes()
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mm.run(["--workspace", str(ws), "status"])
        mm.run(["--workspace", str(ws), "allowed"])
        mm.run(["--workspace", str(ws), "plan", "--target", "PAUSED"])
    after = mission_path.read_bytes()
    assert before == after


# ---------------------------------------------------------------------------
# 11. Dry-run: workspace real continua sem .kryonix/
# ---------------------------------------------------------------------------


def test_real_workspace_unchanged(tmp_path: Path):
    """Anti-regressão: workspace real continua sem .kryonix/."""
    assert not WORKSPACE_REAL.exists() or not (WORKSPACE_REAL / ".kryonix").exists(), (
        "workspace real já tem .kryonix/ — verifique manualmente."
    )
    # Não passa workspace real (não há mission lá); usa fixture.
    ws = _make_workspace(tmp_path)
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mm.run(["--workspace", str(ws), "status"])
    assert not (WORKSPACE_REAL / ".kryonix").exists()


def test_no_files_created_in_real_workspace_after_full_run():
    """Varre o diretório de trabalho por novos arquivos e confirma que
    o tmp_path usado como fixture não vazou para o real workspace."""
    real_kryonix = WORKSPACE_REAL / ".kryonix"
    assert not real_kryonix.exists(), (
        f"Mission Manager tocou workspace real: {real_kryonix}. "
        f"Remova antes de rodar testes."
    )


# ---------------------------------------------------------------------------
# 12. CLI subprocess: smoke test fim-a-fim
# ---------------------------------------------------------------------------


def test_cli_subprocess_status(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    res = subprocess.run(
        [sys.executable, str(SCRIPTS / "kryonix-mission-manager.py"),
         "--workspace", str(ws), "status"],
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 0
    payload = json.loads(res.stdout)
    assert payload["current_state"] == "ACTIVE"
    assert res.stderr == ""


def test_cli_subprocess_plan_not_allowed(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    res = subprocess.run(
        [sys.executable, str(SCRIPTS / "kryonix-mission-manager.py"),
         "--workspace", str(ws), "plan", "--target", "NEW"],
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 0  # dry-run, transição recusada ainda é OK
    payload = json.loads(res.stdout)
    assert payload["decision"] == "INVALID_TRANSITION"


def test_cli_subprocess_missing_mission(tmp_path: Path):
    ws = tmp_path / "empty"
    ws.mkdir()
    res = subprocess.run(
        [sys.executable, str(SCRIPTS / "kryonix-mission-manager.py"),
         "--workspace", str(ws), "status"],
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 4
    assert res.stdout == ""
    assert "MISSION_MISSING" in res.stderr


def test_cli_subprocess_yaml_legacy(tmp_path: Path):
    ws = _make_workspace(tmp_path, yaml_only=True)
    res = subprocess.run(
        [sys.executable, str(SCRIPTS / "kryonix-mission-manager.py"),
         "--workspace", str(ws), "status"],
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 6
    assert res.stdout == ""
    assert res.stderr.strip() == "LOAD_ERROR: legacy mission.yaml is not supported"


def test_cli_subprocess_broken_json(tmp_path: Path):
    ws = _make_workspace(tmp_path, broken_json=True)
    res = subprocess.run(
        [sys.executable, str(SCRIPTS / "kryonix-mission-manager.py"),
         "--workspace", str(ws), "status"],
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 6
    assert res.stdout == ""
    assert res.stderr.strip() == "LOAD_ERROR: mission.json contains invalid JSON"


def test_cli_subprocess_bad_target(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    res = subprocess.run(
        [sys.executable, str(SCRIPTS / "kryonix-mission-manager.py"),
         "--workspace", str(ws), "plan", "--target", "active"],
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 5
    assert res.stdout == ""
    assert "INVALID_STATE" in res.stderr


# ---------------------------------------------------------------------------
# 13. Determinismo: duas execuções produzem o mesmo JSON
# ---------------------------------------------------------------------------


def test_two_runs_produce_identical_output(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    import io, contextlib
    out1, out2 = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out1):
        mm.run(["--workspace", str(ws), "status"])
    with contextlib.redirect_stdout(out2):
        mm.run(["--workspace", str(ws), "status"])
    assert out1.getvalue() == out2.getvalue()


# ---------------------------------------------------------------------------
# 14. exit codes documentados
# ---------------------------------------------------------------------------


def test_exit_codes_constants():
    """Documenta a tabela de exit codes implementada."""
    assert mm.EXIT_OK == 0
    assert mm.EXIT_USAGE == 2
    assert mm.EXIT_MISSION_MISSING == 4
    assert mm.EXIT_INVALID_STATE == 5
    assert mm.EXIT_LOAD_ERROR == 6