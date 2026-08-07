"""kryonix-mission-manager: adaptador CLI dry-run para o domínio de missões.

Responsabilidade única (nesta fase):
  - ler a missão via kryonix_state.load_mission();
  - construir um MissionModel imutável via MissionModel.from_mapping();
  - oferecer três operações read-only:
        status   — estado atual
        allowed  — transições permitidas (ordem determinística do modelo)
        plan     — planejar uma transição (delegada a MissionModel)
  - serializar o resultado como JSON em stdout;
  - retornar exit codes documentados.

Esta CLI NÃO:
  - escreve mission.json;
  - modifica a missão carregada ou o modelo;
  - cria .kryonix/ ou qualquer arquivo;
  - chama Git, subprocess, rede ou LLM;
  - toca Kanban, Vault ou hosts remotos;
  - aplica transição, faz backup, cria lock ou journal;
  - reimplementa a máquina de estados — MissionModel é a única fonte.

Arquitetura:
    CLI (argparse)
       ↓
    Mission Manager adapter (este script)
       ↓
    kryonix_state.load_mission()  [ leitura ]
    kryonix_mission_model.MissionModel.from_mapping()  [ snapshot ]
    MissionModel.plan_transition()  [ decisão ]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from kryonix_mission_model import (
    InvalidMissionModel,
    MissionLifecycleState,
    MissionModel,
)
from kryonix_state import load_mission


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------
# 0 = execução bem-sucedida (mesmo se a transição é recusada pelo domínio)
# 2 = uso inválido da CLI (argparse)
# 4 = missão ausente (não há mission.json)
# 5 = estado inválido (mission.json presente, mas schema inválido)
# 6 = erro de carregamento (legacy yaml, JSON quebrado)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_MISSION_MISSING = 4
EXIT_INVALID_STATE = 5
EXIT_LOAD_ERROR = 6


DRY_RUN_TAG = True


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Constroi o parser argparse. Separado para testabilidade."""
    p = argparse.ArgumentParser(
        prog="kryonix-mission-manager",
        description=(
            "Adaptador CLI dry-run para o domínio de missões Kryonix. "
            "Lê .kryonix/mission.json via kryonix_state e constrói um "
            "MissionModel imutável. Nunca escreve em disco."
        ),
    )
    p.add_argument(
        "--workspace",
        type=str,
        default=None,
        help=(
            "Raiz do workspace (default: ~/Proyectos/kryonix-dev). "
            "Deve conter .kryonix/mission.json."
        ),
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Mostra o estado atual do lifecycle.")
    sub.add_parser(
        "allowed",
        help=(
            "Lista transições permitidas a partir do estado atual, "
            "em ordem determinística."
        ),
    )
    plan = sub.add_parser(
        "plan",
        help=(
            "Calcula o plano dry-run para uma transição. "
            "Aceita apenas o estado de destino canônico."
        ),
    )
    plan.add_argument(
        "--target",
        required=True,
        help="Estado de destino canônico: NEW|ACTIVE|PAUSED|COMPLETED|CANCELLED",
    )
    return p


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------


def build_status_payload(model: MissionModel) -> dict[str, object]:
    return {
        "command": "status",
        "current_state": model.current_state.value,
        "dry_run": DRY_RUN_TAG,
        "terminal": model.is_terminal(),
    }


def build_allowed_payload(model: MissionModel) -> dict[str, object]:
    return {
        "command": "allowed",
        "current_state": model.current_state.value,
        "dry_run": DRY_RUN_TAG,
        "allowed_transitions": [
            s.value for s in model.allowed_transitions()
        ],
    }


def build_plan_payload(
    model: MissionModel, target: str,
) -> dict[str, object]:
    """Calcula o plano. Pode levantar InvalidMissionModel."""
    plan = model.plan_transition(target)
    return {
        "command": "plan",
        "current_state": plan.current_state.value,
        "decision": plan.decision.value,
        "dry_run": DRY_RUN_TAG,
        "reason": plan.reason.value,
        "requested_state": plan.requested_state.value,
        "would_change": plan.would_change,
    }


# ---------------------------------------------------------------------------
# Orquestração
# ---------------------------------------------------------------------------


_DEFAULT_WORKSPACE = "~/Proyectos/kryonix-dev"


def _resolve_workspace(args: argparse.Namespace) -> Path:
    """Resolve o workspace como Path. Aceita expansão de `~`."""
    import os
    raw = args.workspace if args.workspace is not None else _DEFAULT_WORKSPACE
    return Path(os.path.expanduser(raw))


def _err(code: int, msg: str) -> int:
    """Emite erro em stderr e retorna o exit code."""
    print(msg, file=sys.stderr)
    return code


def _dispatch(model: MissionModel, args: argparse.Namespace) -> int:
    """Roteia para o payload correto conforme args.command."""
    cmd = args.command
    if cmd == "status":
        payload = build_status_payload(model)
    elif cmd == "allowed":
        payload = build_allowed_payload(model)
    elif cmd == "plan":
        payload = build_plan_payload(model, args.target)
    else:  # argparse required=True já filtra isto; defesa em profundidade
        return _err(EXIT_USAGE, f"unknown command: {cmd}")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return EXIT_OK


def run(argv: Sequence[str] | None = None) -> int:
    """Lógica principal. Retorna o exit code.

    Mapeamento de exceções do loader / domínio → exit codes:
      FileNotFoundError        → 4 (MISSION_MISSING)
      NotImplementedError      → 6 (legacy mission.yaml)
      json.JSONDecodeError     → 6 (mission.json inválido)
      InvalidMissionModel      → 5 (schema/lifecycle inválido)
      argparse.ArgumentError   → 2 (uso inválido, tratado por argparse)
    """
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse já imprime a mensagem de uso e chama sys.exit.
        # Códigos não-zero saem com código 2 normalmente; propagamos.
        return int(exc.code) if exc.code is not None else EXIT_USAGE

    workspace = _resolve_workspace(args)
    try:
        mission = load_mission(workspace)
    except FileNotFoundError as exc:
        return _err(EXIT_MISSION_MISSING, f"MISSION_MISSING: {exc}")
    except NotImplementedError:
        return _err(EXIT_LOAD_ERROR, "LOAD_ERROR: legacy mission.yaml is not supported")
    except json.JSONDecodeError:
        return _err(EXIT_LOAD_ERROR, "LOAD_ERROR: mission.json contains invalid JSON")
    except InvalidMissionModel as exc:
        return _err(EXIT_INVALID_STATE, f"INVALID_STATE: {exc}")

    try:
        model = MissionModel.from_mapping(mission)
    except InvalidMissionModel as exc:
        return _err(EXIT_INVALID_STATE, f"INVALID_STATE: {exc}")

    try:
        return _dispatch(model, args)
    except InvalidMissionModel as exc:
        # Erro de parsing estrito do target (plan).
        return _err(EXIT_INVALID_STATE, f"INVALID_STATE: {exc}")


def main() -> None:
    sys.exit(run())


if __name__ == "__main__":
    main()