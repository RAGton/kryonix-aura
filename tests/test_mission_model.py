"""Tests determinísticos para kryonix_mission_model.

Esta biblioteca é PURA: zero I/O, zero subprocess, zero argparse.
Os testes também são puros (não tocam filesystem fora de tmp_path
quando necessário) e exercitam:

  1. enum MissionLifecycleState tem 5 valores canônicos;
  2. cada estado é válido;
  3. todas as 6 transições aprovadas são válidas;
  4. todas as combinações proibidas retornam False;
  5. auto-transição nunca é válida;
  6. estados terminais não têm saída;
  7. classify_lifecycle_state extrai corretamente;
  8. classify_lifecycle_state lança InvalidMissionModel em entradas ruins;
  9. validate_lifecycle coleta erros sem lançar;
 10. determinismo e imutabilidade;
 11. a biblioteca não toca o filesystem.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def _load(name: str, file: Path):
    spec = importlib.util.spec_from_file_location(name, file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


mm = _load("kryonix_mission_model", SCRIPTS / "kryonix_mission_model.py")


State = mm.MissionLifecycleState
Transition = mm.MissionLifecycleTransition


# ---------------------------------------------------------------------------
# 1. Enum tem exatamente os 5 valores canônicos
# ---------------------------------------------------------------------------


def test_state_enum_has_five_members():
    assert {s.name for s in State} == {
        "NEW", "ACTIVE", "PAUSED", "COMPLETED", "CANCELLED"
    }


def test_state_enum_values_are_uppercase_strings():
    for s in State:
        assert s.value == s.name
        assert s.value.isupper()


# ---------------------------------------------------------------------------
# 2. Cada estado é válido (enum membership)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state_name", ["NEW", "ACTIVE", "PAUSED", "COMPLETED", "CANCELLED"])
def test_each_canonical_state_is_a_valid_enum_member(state_name: str):
    assert State(state_name).name == state_name


# ---------------------------------------------------------------------------
# 3. Todas as 6 transições aprovadas retornam True
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("src,tgt", [
    ("NEW", "ACTIVE"),
    ("ACTIVE", "PAUSED"),
    ("PAUSED", "ACTIVE"),
    ("ACTIVE", "COMPLETED"),
    ("ACTIVE", "CANCELLED"),
    ("PAUSED", "CANCELLED"),
])
def test_allowed_transitions_return_true(src: str, tgt: str):
    assert mm.is_valid_transition(src, tgt) is True


# ---------------------------------------------------------------------------
# 4. Transições proibidas
# ---------------------------------------------------------------------------


# Origens: todas as combinações (origem, destino) que NÃO estão em (3).
ALL_STATES = [s.value for s in State]
ALLOWED_PAIRS = {
    ("NEW", "ACTIVE"),
    ("ACTIVE", "PAUSED"),
    ("PAUSED", "ACTIVE"),
    ("ACTIVE", "COMPLETED"),
    ("ACTIVE", "CANCELLED"),
    ("PAUSED", "CANCELLED"),
}


@pytest.mark.parametrize("src,tgt", [
    (s, t) for s in ALL_STATES for t in ALL_STATES
    if (s, t) not in ALLOWED_PAIRS
])
def test_disallowed_transitions_return_false(src: str, tgt: str):
    assert mm.is_valid_transition(src, tgt) is False, (
        f"transição {src} → {tgt} deveria ser proibida"
    )


# Casos específicos pedidos na spec
def test_complete_to_active_is_prohibited():
    assert mm.is_valid_transition("COMPLETED", "ACTIVE") is False


def test_complete_to_paused_is_prohibited():
    assert mm.is_valid_transition("COMPLETED", "PAUSED") is False


def test_cancelled_to_active_is_prohibited():
    assert mm.is_valid_transition("CANCELLED", "ACTIVE") is False


def test_new_to_completed_is_prohibited():
    assert mm.is_valid_transition("NEW", "COMPLETED") is False


def test_new_to_cancelled_is_prohibited():
    assert mm.is_valid_transition("NEW", "CANCELLED") is False


def test_new_to_paused_is_prohibited():
    # Implícito: NEW só pode ir para ACTIVE.
    assert mm.is_valid_transition("NEW", "PAUSED") is False


# ---------------------------------------------------------------------------
# 5. Auto-transição nunca é válida
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state_name", ALL_STATES)
def test_self_transition_is_never_valid(state_name: str):
    assert mm.is_valid_transition(state_name, state_name) is False


# ---------------------------------------------------------------------------
# 6. Estados terminais não têm saída
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state_name", ["COMPLETED", "CANCELLED"])
def test_terminal_state_has_no_available_transitions(state_name: str):
    assert mm.available_transitions(state_name) == frozenset()
    assert mm.is_terminal(state_name) is True


@pytest.mark.parametrize("state_name", ["NEW", "ACTIVE", "PAUSED"])
def test_non_terminal_states_are_not_terminal(state_name: str):
    assert mm.is_terminal(state_name) is False


# ---------------------------------------------------------------------------
# 7. available_transitions tem o conjunto esperado por estado
# ---------------------------------------------------------------------------


def test_available_transitions_new_is_only_active():
    assert mm.available_transitions("NEW") == frozenset({State.ACTIVE})


def test_available_transitions_active_has_three():
    assert mm.available_transitions("ACTIVE") == frozenset({
        State.PAUSED, State.COMPLETED, State.CANCELLED,
    })


def test_available_transitions_paused_has_two():
    assert mm.available_transitions("PAUSED") == frozenset({
        State.ACTIVE, State.CANCELLED,
    })


def test_available_transitions_unknown_returns_empty():
    """Entrada inválida → frozenset vazio, não exceção."""
    assert mm.available_transitions("BOGUS") == frozenset()
    assert mm.available_transitions(None) == frozenset()
    assert mm.available_transitions(42) == frozenset()


# ---------------------------------------------------------------------------
# 8. classify_lifecycle_state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state_name", ALL_STATES)
def test_classify_extracts_each_canonical_state(state_name: str):
    mission = {"lifecycle": {"state": state_name}}
    assert mm.classify_lifecycle_state(mission) == State(state_name)


def test_classify_against_example_mission():
    example = {
        "lifecycle": {"state": "ACTIVE"},
        "focus": {"status": "blocked"},
    }
    assert mm.classify_lifecycle_state(example) == State.ACTIVE


def test_classify_raises_when_lifecycle_missing():
    with pytest.raises(mm.InvalidMissionModel, match="lifecycle"):
        mm.classify_lifecycle_state({"focus": {}})


def test_classify_raises_when_lifecycle_not_mapping():
    with pytest.raises(mm.InvalidMissionModel, match="mapping"):
        mm.classify_lifecycle_state({"lifecycle": "ACTIVE"})


def test_classify_raises_when_state_missing():
    with pytest.raises(mm.InvalidMissionModel, match="state"):
        mm.classify_lifecycle_state({"lifecycle": {}})


def test_classify_raises_for_unknown_state():
    with pytest.raises(mm.InvalidMissionModel, match="ZOMBIE"):
        mm.classify_lifecycle_state({"lifecycle": {"state": "ZOMBIE"}})


@pytest.mark.parametrize("bad_state", ["active", "Active", "new", "paused"])
def test_classify_is_case_sensitive(bad_state: str):
    with pytest.raises(mm.InvalidMissionModel):
        mm.classify_lifecycle_state({"lifecycle": {"state": bad_state}})


def test_classify_raises_for_non_string_state():
    with pytest.raises(mm.InvalidMissionModel):
        mm.classify_lifecycle_state({"lifecycle": {"state": 42}})


def test_classify_accepts_state_as_already_enum():
    mission = {"lifecycle": {"state": State.ACTIVE}}
    assert mm.classify_lifecycle_state(mission) == State.ACTIVE


def test_classify_accepts_arbitrary_mapping_subclass():
    class DictSub(dict):
        pass
    mission = DictSub({"lifecycle": DictSub({"state": "ACTIVE"})})
    assert mm.classify_lifecycle_state(mission) == State.ACTIVE


# ---------------------------------------------------------------------------
# 9. validate_lifecycle (não-lançante)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state_name", ALL_STATES)
def test_validate_accepts_each_canonical_state(state_name: str):
    assert mm.validate_lifecycle({"lifecycle": {"state": state_name}}) == []


def test_validate_reports_missing_lifecycle():
    assert mm.validate_lifecycle({}) == [
        "missing required field: lifecycle"
    ]


def test_validate_reports_lifecycle_not_mapping():
    assert mm.validate_lifecycle({"lifecycle": "ACTIVE"}) == [
        "lifecycle must be a mapping"
    ]


def test_validate_reports_missing_state():
    assert mm.validate_lifecycle({"lifecycle": {}}) == [
        "missing required field: lifecycle.state"
    ]


def test_validate_reports_non_string_state():
    errs = mm.validate_lifecycle({"lifecycle": {"state": 1}})
    assert any("string" in e for e in errs), errs


def test_validate_reports_unknown_state():
    errs = mm.validate_lifecycle({"lifecycle": {"state": "ZOMBIE"}})
    assert any("ZOMBIE" in e for e in errs), errs


# ---------------------------------------------------------------------------
# 10. Determinismo e imutabilidade
# ---------------------------------------------------------------------------


def test_is_valid_transition_is_deterministic():
    results = {
        mm.is_valid_transition("NEW", "ACTIVE")
        for _ in range(100)
    }
    assert results == {True}


def test_allowed_transitions_is_immutable_mapping():
    """Não é possível mutar a matriz em runtime."""
    # O Mapping externo é um dict (read-only por convenção);
    # o conjunto interno de cada estado é frozenset.
    inner = mm.ALLOWED_TRANSITIONS[State.ACTIVE]
    assert isinstance(inner, frozenset)
    # Mutar o inner levanta AttributeError (frozenset não tem .add).
    with pytest.raises(AttributeError):
        inner.add(State.NEW)  # type: ignore[attr-defined]


def test_terminal_states_is_immutable():
    assert isinstance(mm.TERMINAL_STATES, frozenset)
    with pytest.raises(AttributeError):
        mm.TERMINAL_STATES.add(State.ACTIVE)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# 11. A biblioteca é pura — não toca filesystem
# ---------------------------------------------------------------------------


def test_module_does_not_import_io_or_subprocess():
    """Auditoria estática: nenhuma biblioteca desta entrega importa io,
    subprocess, argparse, pathlib-para-escrita, ou rede."""
    import inspect
    src = inspect.getsource(mm)
    forbidden_imports = [
        "import subprocess",
        "from subprocess",
        "import argparse",
        "from argparse",
        "import urllib",
        "from urllib",
        "import requests",
        "from requests",
        "import socket",
        "from socket",
        "open(",  # abertura de arquivo (heurística)
    ]
    for needle in forbidden_imports:
        assert needle not in src, (
            f"kryonix_mission_model.py importa/usa {needle!r} — "
            f"a biblioteca deve ser pura"
        )


def test_classify_does_not_touch_filesystem(tmp_path: Path):
    """Invocar a biblioteca não cria nada em tmp_path."""
    before = {p.name for p in tmp_path.iterdir()}
    for _ in range(20):
        mm.classify_lifecycle_state({"lifecycle": {"state": "ACTIVE"}})
        mm.is_valid_transition("ACTIVE", "PAUSED")
    after = {p.name for p in tmp_path.iterdir()}
    assert before == after, "biblioteca escreveu no filesystem!"


def test_real_workspace_unchanged():
    """Anti-regressão: workspace real continua sem .kryonix/."""
    real = Path("/home/rocha/Proyectos/kryonix-dev/.kryonix")
    assert not real.exists(), (
        "workspace real foi tocado. Remova antes de rodar testes."
    )


# ---------------------------------------------------------------------------
# 12. Exceção tipada
# ---------------------------------------------------------------------------


def test_invalid_mission_model_is_value_error():
    assert issubclass(mm.InvalidMissionModel, ValueError)


def test_invalid_mission_model_carries_message():
    try:
        raise mm.InvalidMissionModel("mensagem custom")
    except mm.InvalidMissionModel as e:
        assert str(e) == "mensagem custom"


# ---------------------------------------------------------------------------
# 13. Sanity contra o exemplo canônico real
# ---------------------------------------------------------------------------


def test_example_mission_extracts_active():
    example = (ROOT / "examples" / "state.example.json").read_text(
        encoding="utf-8"
    )
    import json
    parsed = json.loads(example)
    assert mm.classify_lifecycle_state(parsed) == State.ACTIVE
    assert mm.validate_lifecycle(parsed) == []


# ===========================================================================
# MissionModel / TransitionPlan — API de domínio
# ===========================================================================
#
# Estes testes cobrem a API adicionada em
#   feat(mission-model): add immutable transition planning API
# As funções antigas (classify_lifecycle_state, is_valid_transition,
# available_transitions, validate_lifecycle, is_terminal) continuam
# intactas e são cobertas pelos blocos anteriores.


# ---------------------------------------------------------------------------
# Construção
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state_name", sorted({s.value for s in State}))
def test_mission_model_from_mapping_each_state(state_name: str):
    m = mm.MissionModel.from_mapping(
        {"lifecycle": {"state": state_name}}
    )
    assert m.current_state == State(state_name)


def test_mission_model_from_mapping_rejects_non_mapping():
    with pytest.raises(mm.InvalidMissionModel):
        mm.MissionModel.from_mapping("not a mapping")  # type: ignore[arg-type]


def test_mission_model_from_mapping_rejects_missing_lifecycle():
    with pytest.raises(mm.InvalidMissionModel):
        mm.MissionModel.from_mapping({"focus": {}})


def test_mission_model_from_mapping_rejects_non_mapping_lifecycle():
    with pytest.raises(mm.InvalidMissionModel):
        mm.MissionModel.from_mapping({"lifecycle": "ACTIVE"})


def test_mission_model_from_mapping_rejects_missing_state():
    with pytest.raises(mm.InvalidMissionModel):
        mm.MissionModel.from_mapping({"lifecycle": {}})


def test_mission_model_from_mapping_rejects_unknown_state():
    with pytest.raises(mm.InvalidMissionModel, match="ZOMBIE"):
        mm.MissionModel.from_mapping({"lifecycle": {"state": "ZOMBIE"}})


@pytest.mark.parametrize("bad_state", ["active", "Active", "ACTIVE ", " NEW",
                                       "paused", "Completed"])
def test_mission_model_from_mapping_case_sensitive(bad_state: str):
    with pytest.raises(mm.InvalidMissionModel):
        mm.MissionModel.from_mapping(
            {"lifecycle": {"state": bad_state}}
        )


# ---------------------------------------------------------------------------
# Snapshot imutável
# ---------------------------------------------------------------------------


def test_snapshot_survives_external_mutation():
    mission = {"lifecycle": {"state": "ACTIVE"}}
    model = mm.MissionModel.from_mapping(mission)
    mission["lifecycle"]["state"] = "CANCELLED"
    assert model.current_state == State.ACTIVE


def test_snapshot_survives_nested_mutation():
    mission = {"lifecycle": {"state": "PAUSED"}, "focus": {"status": "blocked"}}
    model = mm.MissionModel.from_mapping(mission)
    mission["focus"]["status"] = "done"
    mission["lifecycle"] = {"state": "NEW"}
    assert model.current_state == State.PAUSED


# ---------------------------------------------------------------------------
# Planos: 5 cenários da spec
# ---------------------------------------------------------------------------


def _plan(src_state, tgt):
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": src_state}})
    return m.plan_transition(tgt)


def test_plan_active_to_paused_is_allowed():
    p = _plan("ACTIVE", "PAUSED")
    assert p.current_state == State.ACTIVE
    assert p.requested_state == State.PAUSED
    assert p.decision is mm.TransitionDecision.ALLOWED
    assert p.reason is mm.TransitionReason.ALLOWED
    assert p.would_change is True


def test_plan_active_to_active_is_same_state():
    p = _plan("ACTIVE", "ACTIVE")
    assert p.decision is mm.TransitionDecision.INVALID
    assert p.reason is mm.TransitionReason.SAME_STATE
    assert p.would_change is False


def test_plan_completed_to_active_is_terminal_state():
    p = _plan("COMPLETED", "ACTIVE")
    assert p.decision is mm.TransitionDecision.INVALID
    assert p.reason is mm.TransitionReason.TERMINAL_STATE
    assert p.would_change is False


def test_plan_cancelled_to_active_is_terminal_state():
    p = _plan("CANCELLED", "ACTIVE")
    assert p.decision is mm.TransitionDecision.INVALID
    assert p.reason is mm.TransitionReason.TERMINAL_STATE
    assert p.would_change is False


def test_plan_new_to_paused_is_not_allowed():
    p = _plan("NEW", "PAUSED")
    assert p.decision is mm.TransitionDecision.INVALID
    assert p.reason is mm.TransitionReason.NOT_ALLOWED
    assert p.would_change is False


def test_plan_completed_to_completed_is_same_state_not_terminal():
    """Precedência: SAME_STATE tem prioridade sobre TERMINAL_STATE."""
    p = _plan("COMPLETED", "COMPLETED")
    assert p.decision is mm.TransitionDecision.INVALID
    assert p.reason is mm.TransitionReason.SAME_STATE
    assert p.would_change is False


def test_plan_cancelled_to_cancelled_is_same_state():
    p = _plan("CANCELLED", "CANCELLED")
    assert p.reason is mm.TransitionReason.SAME_STATE


# ---------------------------------------------------------------------------
# Matriz completa: 25 combinações
# ---------------------------------------------------------------------------


ALL_STATES = [s.value for s in State]
ALLOWED_PAIRS = {
    ("NEW", "ACTIVE"),
    ("ACTIVE", "PAUSED"),
    ("ACTIVE", "COMPLETED"),
    ("ACTIVE", "CANCELLED"),
    ("PAUSED", "ACTIVE"),
    ("PAUSED", "CANCELLED"),
}


def _expected_reason(src: str, tgt: str) -> mm.TransitionReason:
    if src == tgt:
        return mm.TransitionReason.SAME_STATE
    if src in {"COMPLETED", "CANCELLED"}:
        return mm.TransitionReason.TERMINAL_STATE
    if (src, tgt) in ALLOWED_PAIRS:
        return mm.TransitionReason.ALLOWED
    return mm.TransitionReason.NOT_ALLOWED


@pytest.mark.parametrize("src,tgt", [
    (s, t) for s in ALL_STATES for t in ALL_STATES
])
def test_matrix_all_25_combinations(src: str, tgt: str):
    p = _plan(src, tgt)
    expected_reason = _expected_reason(src, tgt)
    assert p.reason is expected_reason, (
        f"{src}→{tgt} esperado {expected_reason}, "
        f"obteve {p.reason}"
    )
    if expected_reason is mm.TransitionReason.ALLOWED:
        assert p.decision is mm.TransitionDecision.ALLOWED
        assert p.would_change is True
    else:
        assert p.decision is mm.TransitionDecision.INVALID
        assert p.would_change is False


def test_matrix_counts_match_spec():
    """A spec exige: 6 ALLOWED, 5 SAME_STATE, 8 TERMINAL_STATE, 6 NOT_ALLOWED."""
    counter: dict[mm.TransitionReason, int] = {
        mm.TransitionReason.ALLOWED: 0,
        mm.TransitionReason.SAME_STATE: 0,
        mm.TransitionReason.TERMINAL_STATE: 0,
        mm.TransitionReason.NOT_ALLOWED: 0,
    }
    for src in ALL_STATES:
        for tgt in ALL_STATES:
            counter[_expected_reason(src, tgt)] += 1
    assert counter == {
        mm.TransitionReason.ALLOWED: 6,
        mm.TransitionReason.SAME_STATE: 5,
        mm.TransitionReason.TERMINAL_STATE: 8,
        mm.TransitionReason.NOT_ALLOWED: 6,
    }


# ---------------------------------------------------------------------------
# can_transition reflete plan_transition
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("src,tgt", [
    (s, t) for s in ALL_STATES for t in ALL_STATES
])
def test_can_transition_matches_plan(src: str, tgt: str):
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": src}})
    assert m.can_transition(tgt) is (
        _expected_reason(src, tgt) is mm.TransitionReason.ALLOWED
    )


def test_can_transition_with_enum_argument():
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    assert m.can_transition(State.PAUSED) is True
    assert m.can_transition(State.COMPLETED) is True
    assert m.can_transition(State.ACTIVE) is False


# ---------------------------------------------------------------------------
# Parsing estrito de target
# ---------------------------------------------------------------------------


def test_plan_transition_accepts_enum():
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    p = m.plan_transition(State.PAUSED)
    assert p.decision is mm.TransitionDecision.ALLOWED


@pytest.mark.parametrize("bad", ["active", "Active", "ACTIVE ", " NEW",
                                  "UNKNOWN", "completed "])
def test_plan_transition_rejects_non_canonical_string(bad: str):
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    with pytest.raises(mm.InvalidMissionModel):
        m.plan_transition(bad)


@pytest.mark.parametrize("bad", [42, None, [], {}, True])
def test_plan_transition_rejects_non_string_non_enum(bad):
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    with pytest.raises(mm.InvalidMissionModel):
        m.plan_transition(bad)  # type: ignore[arg-type]


def test_can_transition_propagates_invalid_target():
    """can_transition não deve converter entrada inválida em False."""
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    with pytest.raises(mm.InvalidMissionModel):
        m.can_transition("UNKNOWN")


def test_can_transition_propagates_invalid_target_for_prohibited_pair():
    """ACTIVE→NEW é entrada válida (string canônica) mas transição proibida.
    can_transition deve retornar False, NÃO levantar."""
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    assert m.can_transition("NEW") is False


# ---------------------------------------------------------------------------
# Ordem determinística de allowed_transitions
# ---------------------------------------------------------------------------


def test_allowed_transitions_returns_tuple_in_canonical_order():
    assert mm.MissionModel.from_mapping(
        {"lifecycle": {"state": "NEW"}}
    ).allowed_transitions() == (State.ACTIVE,)

    assert mm.MissionModel.from_mapping(
        {"lifecycle": {"state": "ACTIVE"}}
    ).allowed_transitions() == (State.PAUSED, State.COMPLETED, State.CANCELLED)

    assert mm.MissionModel.from_mapping(
        {"lifecycle": {"state": "PAUSED"}}
    ).allowed_transitions() == (State.ACTIVE, State.CANCELLED)

    assert mm.MissionModel.from_mapping(
        {"lifecycle": {"state": "COMPLETED"}}
    ).allowed_transitions() == ()

    assert mm.MissionModel.from_mapping(
        {"lifecycle": {"state": "CANCELLED"}}
    ).allowed_transitions() == ()


def test_allowed_transitions_order_is_stable_across_calls():
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    first = m.allowed_transitions()
    for _ in range(50):
        assert m.allowed_transitions() == first


# ---------------------------------------------------------------------------
# Determinismo
# ---------------------------------------------------------------------------


def test_repeated_calls_return_equal_plans():
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    plans = [m.plan_transition("PAUSED") for _ in range(20)]
    assert all(p == plans[0] for p in plans)


def test_two_equivalent_models_produce_equal_results():
    m1 = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    m2 = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    assert m1.allowed_transitions() == m2.allowed_transitions()
    assert m1.plan_transition("PAUSED") == m2.plan_transition("PAUSED")


# ---------------------------------------------------------------------------
# Independência de focus.status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("focus_status", [
    "pending", "in_progress", "blocked", "done",
])
def test_focus_status_does_not_affect_plan(focus_status: str):
    """O domínio lê só lifecycle; focus.status é ignorado."""
    m = mm.MissionModel.from_mapping({
        "lifecycle": {"state": "ACTIVE"},
        "focus": {"status": focus_status},
    })
    plan = m.plan_transition("PAUSED")
    assert plan.decision is mm.TransitionDecision.ALLOWED


# ---------------------------------------------------------------------------
# Não-mutação
# ---------------------------------------------------------------------------


def test_from_mapping_does_not_mutate_input():
    mission = {"lifecycle": {"state": "ACTIVE"}}
    snapshot = json.loads(json.dumps(mission))  # deep snapshot
    mm.MissionModel.from_mapping(mission)
    assert mission == snapshot


def test_plan_transition_does_not_mutate_input():
    mission = {"lifecycle": {"state": "ACTIVE"}}
    snapshot = json.loads(json.dumps(mission))
    m = mm.MissionModel.from_mapping(mission)
    m.plan_transition("PAUSED")
    assert mission == snapshot


def test_plan_transition_does_not_mutate_model():
    m = mm.MissionModel.from_mapping({"lifecycle": {"state": "ACTIVE"}})
    state_before = m.current_state
    m.plan_transition("PAUSED")
    m.plan_transition("NEW")
    m.plan_transition("ACTIVE")
    assert m.current_state == state_before
    assert m.current_state == State.ACTIVE


# ---------------------------------------------------------------------------
# Funções antigas preservadas
# ---------------------------------------------------------------------------


def test_classify_lifecycle_state_still_works():
    assert mm.classify_lifecycle_state(
        {"lifecycle": {"state": "ACTIVE"}}
    ) == State.ACTIVE


def test_is_valid_transition_still_works():
    assert mm.is_valid_transition("ACTIVE", "PAUSED") is True
    assert mm.is_valid_transition("NEW", "ACTIVE") is True
    assert mm.is_valid_transition("ACTIVE", "ACTIVE") is False


def test_available_transitions_still_returns_frozenset():
    out = mm.available_transitions("ACTIVE")
    assert isinstance(out, frozenset)
    assert State.PAUSED in out


def test_validate_lifecycle_still_returns_list():
    assert mm.validate_lifecycle(
        {"lifecycle": {"state": "ACTIVE"}}
    ) == []


def test_is_terminal_module_function_still_works():
    assert mm.is_terminal("COMPLETED") is True
    assert mm.is_terminal("ACTIVE") is False


# ---------------------------------------------------------------------------
# Pureza: auditoria via ast
# ---------------------------------------------------------------------------


def test_module_is_pure_ast_check():
    """Auditoria AST: o módulo não importa nada proibido e não chama
    nada que toque I/O, rede, relógio ou estado global."""
    import ast
    src_path = ROOT / "scripts" / "kryonix_mission_model.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))

    forbidden_imports = {
        "argparse", "subprocess", "urllib", "urllib3",
        "requests", "socket", "ssl", "ftplib", "smtplib",
        "pathlib", "os", "sys",  # pathlib/os/sys são stdlib mas banidos aqui
        "shutil", "tempfile", "uuid", "random", "time", "datetime",
        "http", "asyncio",
    }
    forbidden_calls = {
        "open", "print", "exit", "sys.exit", "os.environ",
        "os.getenv", "os.system", "subprocess.run",
        "subprocess.Popen", "subprocess.call",
    }

    found_imports: list[str] = []
    found_calls: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in forbidden_imports:
                    found_imports.append(f"{alias.name} at line {node.lineno}")
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top in forbidden_imports:
                found_imports.append(
                    f"from {node.module} at line {node.lineno}"
            )
        elif isinstance(node, ast.Attribute):
            root = node
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name):
                full = f"{root.id}.{node.attr}"
                if full in forbidden_calls:
                    found_calls.append(f"{full} at line {node.lineno}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in forbidden_calls:
                found_calls.append(f"{node.func.id} at line {node.lineno}")

    assert not found_imports, (
        f"imports proibidos encontrados: {found_imports}"
    )
    assert not found_calls, (
        f"chamadas proibidas encontradas: {found_calls}"
    )


# ---------------------------------------------------------------------------
# Não escreve no workspace real
# ---------------------------------------------------------------------------


def test_real_workspace_unchanged_after_mission_model():
    real = Path("/home/rocha/Proyectos/kryonix-dev/.kryonix")
    assert not real.exists(), (
        "MissionModel tocou o workspace real! Remova antes de rodar."
    )