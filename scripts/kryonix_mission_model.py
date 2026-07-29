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

from dataclasses import dataclass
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
# Máquina de estados — fonte canônica única
# ---------------------------------------------------------------------------
#
# _TRANSITION_TARGETS é a ÚNICA definição da máquina de estados.
# Ordem da tupla = ordem determinística usada pela API pública.
# ALLOWED_TRANSITIONS é derivado (frozenset) e mantido apenas por
# compatibilidade com funções preexistentes (is_valid_transition,
# available_transitions). Não editar ALLOWED_TRANSITIONS diretamente.
#
# Estrutura:
#   NEW      → {ACTIVE}
#   ACTIVE   → {PAUSED, COMPLETED, CANCELLED}
#   PAUSED   → {ACTIVE, CANCELLED}
#   COMPLETED → {}  (terminal)
#   CANCELLED → {}  (terminal)


_TRANSITION_TARGETS: dict[MissionLifecycleState,
                         tuple[MissionLifecycleState, ...]] = {
    MissionLifecycleState.NEW: (
        MissionLifecycleState.ACTIVE,
    ),
    MissionLifecycleState.ACTIVE: (
        MissionLifecycleState.PAUSED,
        MissionLifecycleState.COMPLETED,
        MissionLifecycleState.CANCELLED,
    ),
    MissionLifecycleState.PAUSED: (
        MissionLifecycleState.ACTIVE,
        MissionLifecycleState.CANCELLED,
    ),
    MissionLifecycleState.COMPLETED: (),
    MissionLifecycleState.CANCELLED: (),
}


ALLOWED_TRANSITIONS: Mapping[MissionLifecycleState,
                              frozenset[MissionLifecycleState]] = {
    state: frozenset(targets)
    for state, targets in _TRANSITION_TARGETS.items()
}


TERMINAL_STATES: frozenset[MissionLifecycleState] = frozenset({
    state for state, targets in _TRANSITION_TARGETS.items() if not targets
})


# ---------------------------------------------------------------------------
# Tipos públicos do plano
# ---------------------------------------------------------------------------


class TransitionDecision(str, Enum):
    """Decisão de uma transição: permitida ou inválida."""

    ALLOWED = "TRANSITION_ALLOWED"
    INVALID = "INVALID_TRANSITION"


class TransitionReason(str, Enum):
    """Razão determinística da decisão.

    Precedência (primeira que casa vence):
      1. SAME_STATE     — origem == destino
      2. TERMINAL_STATE — origem é terminal (e não é SAME_STATE)
      3. ALLOWED        — destino ∈ transições válidas
      4. NOT_ALLOWED    — transição proibida por falta de aresta
    """

    ALLOWED = "transition_allowed"
    SAME_STATE = "same_state"
    TERMINAL_STATE = "terminal_state"
    NOT_ALLOWED = "transition_not_allowed"


@dataclass(frozen=True)
class TransitionPlan:
    """Plano estruturado de uma transição.

    Imutável por construção (frozen=True). Decisão e razão são ortogonais:
    razão explica o motivo; decisão diz se a transição pode prosseguir.
    """

    current_state: MissionLifecycleState
    requested_state: MissionLifecycleState
    decision: TransitionDecision
    reason: TransitionReason
    would_change: bool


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
# Parsing estrito de destino de transição
# ---------------------------------------------------------------------------


def _parse_lifecycle_state(
    value: MissionLifecycleState | str,
) -> MissionLifecycleState:
    """Converte um destino de transição para MissionLifecycleState.

    Aceita SOMENTE:
      - uma instância de MissionLifecycleState (passa direto);
      - uma string ESTRITAMENTE igual a um dos 5 valores canônicos
        ("NEW", "ACTIVE", "PAUSED", "COMPLETED", "CANCELLED").

    Rejeita (lança InvalidMissionModel):
      - qualquer outra string (caixa diferente, whitespace, vazia,
        "UNKNOWN", etc.);
      - qualquer tipo não-string e não-enum (int, None, dict, list, ...).

    Esta função é estrita — diferente de _parse_state, que aceita
    qualquer enum-like. Aqui a regra é "string exata ou enum exato".
    """
    if isinstance(value, MissionLifecycleState):
        return value
    if isinstance(value, str):
        if value in {s.value for s in MissionLifecycleState}:
            return MissionLifecycleState(value)
        raise InvalidMissionModel(
            f"lifecycle state must be one of "
            f"{sorted(s.value for s in MissionLifecycleState)}, got {value!r}"
        )
    raise InvalidMissionModel(
        f"lifecycle state must be a MissionLifecycleState or exact string, "
        f"got {type(value).__name__}"
    )


# ---------------------------------------------------------------------------
# Snapshot imutável: MissionModel
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MissionModel:
    """Snapshot imutável do ciclo de vida de uma missão.

    Captura APENAS o estado atual no momento da construção. Não
    armazena a missão inteira, focus.status, ou qualquer payload
    materializado — o enum é suficiente para o domínio.

    Construção via `MissionModel.from_mapping(mission)`, que valida
    o mínimo necessário (lifecycle.state presente e canônico).
    """

    _current_state: MissionLifecycleState

    @classmethod
    def from_mapping(cls, mission: Mapping[str, object]) -> "MissionModel":
        """Constrói a partir de uma missão raw (dict-like).

        Reusa `classify_lifecycle_state()` para validação mínima.
        Não infere, não normaliza, não copia a missão.
        """
        return cls(_current_state=classify_lifecycle_state(mission))

    @property
    def current_state(self) -> MissionLifecycleState:
        """Estado atual (snapshot). Nunca muda durante a vida do modelo."""
        return self._current_state

    def allowed_transitions(self) -> tuple[MissionLifecycleState, ...]:
        """Transições válidas a partir do estado atual, em ordem
        determinística. Retorna tupla (não frozenset) para que a
        ordem seja parte do contrato público.
        """
        return _TRANSITION_TARGETS[self._current_state]

    def is_terminal(self) -> bool:
        """True se o estado atual é terminal (sem transições de saída)."""
        return not _TRANSITION_TARGETS[self._current_state]

    def can_transition(self, target: MissionLifecycleState | str) -> bool:
        """True se a transição é permitida. Implementado como projeção
        de plan_transition() para garantir consistência entre os dois
        contratos.
        """
        return (
            self.plan_transition(target).decision
            is TransitionDecision.ALLOWED
        )

    def plan_transition(
        self, target: MissionLifecycleState | str,
    ) -> TransitionPlan:
        """Calcula o plano de transição para `target`.

        Entrada inválida (string fora do enum canônico ou tipo não-string)
        levanta InvalidMissionModel — não retorna plano inválido.

        Precedência (primeira que casa vence):
          1. SAME_STATE     — current_state == requested_state
          2. TERMINAL_STATE — current_state é terminal (e ≠ target)
          3. ALLOWED        — requested_state ∈ allowed(current_state)
          4. NOT_ALLOWED    — caso contrário

        Note: COMPLETED → COMPLETED resulta em SAME_STATE (precedência 1
        tem prioridade sobre TERMINAL_STATE).
        """
        requested = _parse_lifecycle_state(target)
        would_change = requested is not self._current_state
        if not would_change:
            return TransitionPlan(
                current_state=self._current_state,
                requested_state=requested,
                decision=TransitionDecision.INVALID,
                reason=TransitionReason.SAME_STATE,
                would_change=False,
            )
        if self.is_terminal():
            return TransitionPlan(
                current_state=self._current_state,
                requested_state=requested,
                decision=TransitionDecision.INVALID,
                reason=TransitionReason.TERMINAL_STATE,
                would_change=False,
            )
        if requested in _TRANSITION_TARGETS[self._current_state]:
            return TransitionPlan(
                current_state=self._current_state,
                requested_state=requested,
                decision=TransitionDecision.ALLOWED,
                reason=TransitionReason.ALLOWED,
                would_change=True,
            )
        return TransitionPlan(
            current_state=self._current_state,
            requested_state=requested,
            decision=TransitionDecision.INVALID,
            reason=TransitionReason.NOT_ALLOWED,
            would_change=False,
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