"""Tests determinísticos para o contrato de lifecycle.state no mission.json.

Esta entrega é **anterior ao Mission Manager**. O contrato verifica apenas:
  - presence do objeto `lifecycle` na raiz;
  - presença do campo `state`;
  - valor de `state` ∈ {NEW, ACTIVE, PAUSED, COMPLETED, CANCELLED};
  - caixa exata (case-sensitive);
  - sem propriedades extras (`additionalProperties: false`);
  - foco.status e lifecycle.state coexistem sem dependência.

Os consumidores existentes (Checkup, Navigator, Focus Guard) NÃO foram
adaptados para usar lifecycle nesta etapa. Eles continuam lendo focus.status.
Estes testes validam **apenas o contrato estrutural**.

O exemplo canônico e fixtures são lidos via JSON Schema (biblioteca stdlib
não tem, então usamos um validador minimalista escrito aqui — coberto pelos
testes; o schema oficial é a fonte da verdade e tem additionalProperties:false).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "schemas" / "mission-state.schema.json"
EXAMPLE_PATH = ROOT / "examples" / "state.example.json"


VALID_STATES = {"NEW", "ACTIVE", "PAUSED", "COMPLETED", "CANCELLED"}


# ---------------------------------------------------------------------------
# Validador minimalista (somente para os invariantes que esta entrega exercita)
# ---------------------------------------------------------------------------


def _parse_schema_required_fields() -> list[str]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema.get("required", [])


def _parse_lifecycle_schema() -> dict:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema["properties"]["lifecycle"]


def validate_lifecycle(mission: dict) -> list[str]:
    """Retorna lista de erros. Lista vazia = válido.

    Implementa o subconjunto do JSON Schema necessário para o contrato:
      - lifecycle é obrigatório;
      - lifecycle.state é obrigatório e ∈ enum;
      - lifecycle.additionalProperties: false.
    """
    errors: list[str] = []
    schema_required = _parse_schema_required_fields()

    if "lifecycle" in schema_required and "lifecycle" not in mission:
        errors.append("missing required field: lifecycle")
        return errors

    if "lifecycle" not in mission:
        return errors  # só reportar se era obrigatório

    lc = mission["lifecycle"]
    if not isinstance(lc, dict):
        errors.append("lifecycle must be an object")
        return errors

    # additionalProperties: false
    allowed = set(_parse_lifecycle_schema().get("properties", {}).keys())
    extras = set(lc.keys()) - allowed
    if extras:
        for e in sorted(extras):
            errors.append(f"lifecycle has unexpected property: {e!r}")

    # state obrigatório
    lc_required = _parse_lifecycle_schema().get("required", [])
    if "state" in lc_required:
        if "state" not in lc:
            errors.append("missing required field: lifecycle.state")
        else:
            state = lc["state"]
            if not isinstance(state, str):
                errors.append("lifecycle.state must be a string")
            elif state not in VALID_STATES:
                errors.append(
                    f"lifecycle.state {state!r} is not in {sorted(VALID_STATES)}"
                )
            elif state != state.strip() or state == "":
                errors.append("lifecycle.state must be non-empty after strip")

    return errors


# ---------------------------------------------------------------------------
# 1-5. Estados válidos
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", sorted(VALID_STATES))
def test_each_valid_state_is_accepted(state: str):
    mission = {
        "lifecycle": {"state": state},
        "focus": {"status": "pending"},
    }
    assert validate_lifecycle(mission) == []


# ---------------------------------------------------------------------------
# 6. lifecycle ausente
# ---------------------------------------------------------------------------


def test_lifecycle_missing_is_invalid():
    mission = {
        "focus": {"status": "pending"},
    }
    errors = validate_lifecycle(mission)
    assert any("lifecycle" in e for e in errors), errors


# ---------------------------------------------------------------------------
# 7. lifecycle sem state
# ---------------------------------------------------------------------------


def test_lifecycle_without_state_is_invalid():
    mission = {"lifecycle": {}, "focus": {"status": "pending"}}
    errors = validate_lifecycle(mission)
    assert any("lifecycle.state" in e for e in errors), errors


# ---------------------------------------------------------------------------
# 8. state desconhecido
# ---------------------------------------------------------------------------


def test_unknown_state_is_invalid():
    mission = {"lifecycle": {"state": "ZOMBIE"}, "focus": {"status": "pending"}}
    errors = validate_lifecycle(mission)
    assert any("ZOMBIE" in e for e in errors), errors


# ---------------------------------------------------------------------------
# 9. caixa errada (case-sensitive)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_state", [
    "active", "Active", "new", "paused", "Paused",
    "completed", "Completed", "cancelled", "Cancelled",
    "ACTİVE",  # com ponto sobre i
])
def test_wrong_case_is_invalid(bad_state: str):
    mission = {"lifecycle": {"state": bad_state}, "focus": {"status": "pending"}}
    errors = validate_lifecycle(mission)
    assert any("not in" in e for e in errors), (bad_state, errors)


# ---------------------------------------------------------------------------
# 10. propriedade extra em lifecycle
# ---------------------------------------------------------------------------


def test_extra_property_in_lifecycle_is_invalid():
    mission = {
        "lifecycle": {"state": "ACTIVE", "extra": "nope"},
        "focus": {"status": "pending"},
    }
    errors = validate_lifecycle(mission)
    assert any("extra" in e for e in errors), errors


# ---------------------------------------------------------------------------
# 11-13. Combinações válidas com focus.status
# ---------------------------------------------------------------------------


def test_active_plus_blocked_is_valid():
    mission = {
        "lifecycle": {"state": "ACTIVE"},
        "focus": {"status": "blocked"},
    }
    assert validate_lifecycle(mission) == []


def test_paused_plus_pending_is_valid():
    mission = {
        "lifecycle": {"state": "PAUSED"},
        "focus": {"status": "pending"},
    }
    assert validate_lifecycle(mission) == []


def test_cancelled_plus_done_is_valid():
    mission = {
        "lifecycle": {"state": "CANCELLED"},
        "focus": {"status": "done"},
    }
    assert validate_lifecycle(mission) == []


# ---------------------------------------------------------------------------
# 14. Exemplo canônico deve ser válido
# ---------------------------------------------------------------------------


def test_example_mission_is_valid_against_new_schema():
    example = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    errors = validate_lifecycle(example)
    assert errors == [], (
        f"examples/state.example.json não satisfaz o novo contrato: {errors}"
    )


def test_schema_declares_lifecycle_as_required():
    required = _parse_schema_required_fields()
    assert "lifecycle" in required, (
        f"lifecycle deve estar no array `required` do schema; "
        f"required={required}"
    )


def test_schema_lifecycle_enum_is_exhaustive():
    lc = _parse_lifecycle_schema()
    state_schema = lc["properties"]["state"]
    assert set(state_schema["enum"]) == VALID_STATES, (
        f"enum do schema diverge de VALID_STATES: "
        f"schema={state_schema['enum']} vs constantes={sorted(VALID_STATES)}"
    )


def test_schema_lifecycle_has_no_extra_properties_allowed():
    lc = _parse_lifecycle_schema()
    assert lc.get("additionalProperties") is False


# ---------------------------------------------------------------------------
# 15. Consumidores existentes não foram alterados
# ---------------------------------------------------------------------------


def test_checkup_does_not_reference_lifecycle_state():
    src = (ROOT / "scripts" / "kryonix-checkup.py").read_text(encoding="utf-8")
    assert "lifecycle" not in src, (
        "kryonix-checkup.py não deve referenciar lifecycle nesta etapa"
    )


def test_navigator_does_not_reference_lifecycle_state():
    src = (ROOT / "scripts" / "kryonix-navigator.py").read_text(encoding="utf-8")
    assert "lifecycle" not in src, (
        "kryonix-navigator.py não deve referenciar lifecycle nesta etapa"
    )


def test_focus_guard_does_not_reference_lifecycle_state():
    src = (ROOT / "scripts" / "kryonix-focus-guard.py").read_text(encoding="utf-8")
    assert "lifecycle" not in src, (
        "kryonix-focus-guard.py não deve referenciar lifecycle nesta etapa"
    )


def test_kryonix_state_does_not_infer_lifecycle():
    src = (ROOT / "scripts" / "kryonix_state.py").read_text(encoding="utf-8")
    assert "lifecycle" not in src, (
        "kryonix_state.py não deve inferir lifecycle nesta etapa"
    )


# ---------------------------------------------------------------------------
# 16. Nenhuma escrita no workspace real
# ---------------------------------------------------------------------------


def test_real_workspace_unchanged():
    """Garantia anti-regressão: nenhum arquivo do workspace real pode ser
    criado por estes testes."""
    real = Path("/home/rocha/Proyectos/kryonix-dev/.kryonix")
    assert not real.exists(), (
        f"workspace real foi tocado: {real}. Remova antes de rodar testes."
    )


# ---------------------------------------------------------------------------
# Auxiliar: Mission sem lifecycle NÃO deve virar silenciosamente "ACTIVE"
# ---------------------------------------------------------------------------


def test_no_silent_inference_of_lifecycle():
    """Regressão direta contra a regra explícita:
    'Não adicionar fallback silencioso no loader'."""
    loader_src = (ROOT / "scripts" / "kryonix_state.py").read_text(
        encoding="utf-8"
    )
    # Procura padrões comuns de inferência silenciosa.
    forbidden_patterns = [
        r"infer_from_focus",
        r"infer_lifecycle",
        r"\blifecycle\b\s*=\s*\{[^}]*state",
        r"if\s+[\"']lifecycle[\"']\s+not\s+in",
    ]
    for pat in forbidden_patterns:
        assert not re.search(pat, loader_src), (
            f"loader contém padrão de inferência proibido: {pat!r}"
        )
