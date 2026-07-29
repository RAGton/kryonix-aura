"""kryonix_mission_model: biblioteca pura de domínio para lifecycle de missão.

Responsabilidade única:
  - definir os estados canônicos do ciclo de vida da missão;
  - definir as transições válidas entre esses estados;
  - oferecer funções puras para classificar, validar e consultar transições
    a partir de um dicionário de missão já carregado (raw dict).

A biblioteca é PURA:
  - sem I/O (não lê nem escreve arquivos);
  - sem argparse, sem CLI;
  - sem subprocess, sem rede, sem LLM;
  - sem dependências além da stdlib;
  - imutável por construção: transições e estados terminais são frozensets.

Quem consome esta biblioteca:
  - o futuro Mission Manager (scripts/kryonix-mission-manager.py);
  - testes determinísticos (tests/test_mission_model.py).

Quem NÃO consome esta biblioteca:
  - kryonix-checkup, kryonix-navigator, kryonix-focus-guard
    (continuam lendo focus.status, não lifecycle.state);
  - kryonix_state (loader compartilhado, separado).

Estados canônicos (alinhados com schema):
    NEW, ACTIVE, PAUSED, COMPLETED, CANCELLED

Transições válidas:
    NEW      → ACTIVE
    ACTIVE   → PAUSED
    PAUSED   → ACTIVE
    ACTIVE   → COMPLETED
    ACTIVE   → CANCELLED
    PAUSED   → CANCELLED

Estados terminais (sem saída):
    COMPLETED, CANCELLED
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Mapping


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class MissionLifecycleState(str, Enum):
    """Estados canônicos do ciclo de vida administrativo de uma missão.

    Herda de str para interoperabilidade simples com JSON: serializa
    como string ("ACTIVE"), compara com str("ACTIVE") == True.
    """

    NEW = "NEW"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class MissionLifecycleTransition(Enum):
    """Transições válidas do lifecycle. Não inclui origem — a origem é
    inferida pela entrada em ALLOWED_TRANSITIONS.
    """

    NEW_TO_ACTIVE = "NEW_TO_ACTIVE"
    ACTIVE_TO_PAUSED = "ACTIVE_TO_PAUSED"
    PAUSED_TO_ACTIVE = "PAUSED_TO_ACTIVE"
    ACTIVE_TO_COMPLETED = "ACTIVE_TO_COMPLETED"
    ACTIVE_TO_CANCELLED = "ACTIVE_TO_CANCELLED"
    PAUSED_TO_CANCELLED = "PAUSED_TO_CANCELLED"


# ---------------------------------------------------------------------------
# Matriz de transições
# ---------------------------------------------------------------------------


ALLOWED_TRANSITIONS: Mapping[MissionLifecycleState,
                              frozenset[MissionLifecycleState]] = {
    MissionLifecycleState.NEW: frozenset({MissionLifecycleState.ACTIVE}),
    MissionLifecycleState.ACTIVE: frozenset({
        MissionLifecycleState.PAUSED,
        MissionLifecycleState.COMPLETED,
        MissionLifecycleState.CANCELLED,
    }),
    MissionLifecycleState.PAUSED: frozenset({
        MissionLifecycleState.ACTIVE,
        MissionLifecycleState.CANCELLED,
    }),
    MissionLifecycleState.COMPLETED: frozenset(),
    MissionLifecycleState.CANCELLED: frozenset(),
}


TERMINAL_STATES: frozenset[MissionLifecycleState] = frozenset({
    MissionLifecycleState.COMPLETED,
    MissionLifecycleState.CANCELLED,
})


# ---------------------------------------------------------------------------
# Exceção
# ---------------------------------------------------------------------------


class InvalidMissionModel(ValueError):
    """Entrada inválida para qualquer função deste módulo.

    Uma única classe de erro é suficiente: cada função reporta o que
    encontrou, e os testes distinguem pelo texto da mensagem.
    """


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------


def _parse_state(value: Any) -> MissionLifecycleState:
    """Converte string/dict em MissionLifecycleState.

    Aceita:
      - MissionLifecycleState (passa direto);
      - str igual a um dos valores do enum;
      - qualquer outra coisa → InvalidMissionModel.
    """
    if isinstance(value, MissionLifecycleState):
        return value
    if isinstance(value, str):
        try:
            return MissionLifecycleState(value)
        except ValueError as exc:
            raise InvalidMissionModel(
                f"unknown lifecycle state: {value!r}"
            ) from exc
    raise InvalidMissionModel(
        f"lifecycle state must be a string, got {type(value).__name__}"
    )


# ---------------------------------------------------------------------------
# API pública: classificação, validação, consulta
# ---------------------------------------------------------------------------


def classify_lifecycle_state(mission: Mapping[str, Any]) -> MissionLifecycleState:
    """Extrai lifecycle.state de uma missão raw (dict-like).

    Lança InvalidMissionModel se a missão não tem lifecycle, se lifecycle
    não tem state, ou se state não é um dos 5 valores canônicos.
    """
    if "lifecycle" not in mission:
        raise InvalidMissionModel("mission has no 'lifecycle' field")
    lifecycle = mission["lifecycle"]
    if not isinstance(lifecycle, Mapping):
        raise InvalidMissionModel(
            f"'lifecycle' must be a mapping, got {type(lifecycle).__name__}"
        )
    if "state" not in lifecycle:
        raise InvalidMissionModel("'lifecycle' has no 'state' field")
    return _parse_state(lifecycle["state"])


def validate_lifecycle(mission: Mapping[str, Any]) -> list[str]:
    """Validador não-lançante. Retorna lista de erros (vazia = válido).

    Útil para consumidores que preferem coletar erros a falhar na
    primeira anomalia.
    """
    errors: list[str] = []
    if "lifecycle" not in mission:
        errors.append("missing required field: lifecycle")
        return errors
    lifecycle = mission["lifecycle"]
    if not isinstance(lifecycle, Mapping):
        errors.append("lifecycle must be a mapping")
        return errors
    if "state" not in lifecycle:
        errors.append("missing required field: lifecycle.state")
        return errors
    state = lifecycle["state"]
    if not isinstance(state, str):
        errors.append("lifecycle.state must be a string")
    elif state not in {s.value for s in MissionLifecycleState}:
        errors.append(
            f"lifecycle.state {state!r} is not a valid MissionLifecycleState"
        )
    return errors


def is_valid_transition(
    current: Any, target: Any
) -> bool:
    """Pure function. Retorna True se `current → target` é uma transição
    aprovada pela matriz.

    Não é uma transição válida se:
      - origem == destino (auto-transição nunca é válida);
      - origem é terminal (COMPLETED, CANCELLED);
      - target não está no conjunto ALLOWED_TRANSITIONS[origem];
      - origem ou target não é um MissionLifecycleState válido.
    """
    try:
        cur = _parse_state(current)
        tgt = _parse_state(target)
    except InvalidMissionModel:
        return False
    if cur == tgt:
        return False
    return tgt in ALLOWED_TRANSITIONS[cur]


def available_transitions(
    current: Any,
) -> frozenset[MissionLifecycleState]:
    """Pure function. Retorna os estados-alvo válidos a partir de `current`.

    Frozenset vazio para estados terminais ou entradas inválidas.
    """
    try:
        cur = _parse_state(current)
    except InvalidMissionModel:
        return frozenset()
    return ALLOWED_TRANSITIONS[cur]


def is_terminal(state: Any) -> bool:
    """Pure function. True se `state` é terminal (sem transições de saída)."""
    try:
        s = _parse_state(state)
    except InvalidMissionModel:
        return False
    return s in TERMINAL_STATES