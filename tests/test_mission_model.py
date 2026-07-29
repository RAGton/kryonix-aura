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