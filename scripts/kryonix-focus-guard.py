"""kryonix-focus-guard: classificador determinístico de solicitações.

Responsabilidade única:
  - receber uma solicitação textual e o caminho do workspace;
  - ler .kryonix/mission.json (canônica humana);
  - classificar a solicitação em uma das decisões públicas:
      CONTINUE / RELATED_BUT_DEFER / FOCUS_CHANGE_REQUIRED /
      MISSION_MISSING / INVALID_STATE;
  - emitir o painel "FOCUS GUARD" no stdout;
  - retornar exit code determinístico.

O Focus Guard NÃO:
  - escreve em disco (nem missão, nem Kanban, nem ndjson, nem cache);
  - executa comandos (nada de subprocess);
  - chama o checkup, o navigator, ou outros scripts;
  - decide prioridade, ranking, ou transição de missão;
  - usa LLM externo, embeddings ou heurística opaca;
  - acessa a rede;
  - cria cartões no Kanban, mesmo via adapter.

Política de missões legadas:
  - reusa o loader de kryonix_state (mesma política do Navigator/checkup):
    mission.yaml-only é INVALID_STATE; mission.json ausente é MISSION_MISSING;
    mission.json inválido (parse ou schema) é INVALID_STATE.

Classificador:
  - funções explícitas por concern: match_explicit_topic, match_action,
    match_blocker, match_file, match_project_context;
  - precedência fixa (prohibited → action → blocker → file → project_context
    → fallback FOCUS_CHANGE_REQUIRED);
  - lista curta de stopwords; identificadores técnicos preservados;
  - ambiguidade nunca produz CONTINUE.

Exit codes (contrato canônico):
  0  CONTINUE              — solicitação pertence claramente à missão/etapa
  2  RELATED_BUT_DEFER     — mesmo projeto, etapa diferente
  3  FOCUS_CHANGE_REQUIRED — outro projeto, item deferido, ou ambiguidade
  4  MISSION_MISSING       — mission.json ausente
  5  INVALID_STATE         — mission.yaml legado, parse error, schema faltando
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kryonix_state import kryonix_dir, load_mission


# ---------------------------------------------------------------------------
# Exit codes e decisões públicas
# ---------------------------------------------------------------------------

EXIT_CONTINUE = 0
EXIT_RELATED_BUT_DEFER = 2
EXIT_FOCUS_CHANGE_REQUIRED = 3
EXIT_MISSION_MISSING = 4
EXIT_INVALID_STATE = 5

DEC_CONTINUE = "CONTINUE"
DEC_RELATED_BUT_DEFER = "RELATED_BUT_DEFER"
DEC_FOCUS_CHANGE_REQUIRED = "FOCUS_CHANGE_REQUIRED"
DEC_MISSION_MISSING = "MISSION_MISSING"
DEC_INVALID_STATE = "INVALID_STATE"


# ---------------------------------------------------------------------------
# Stopwords (curta e explícita)
# ---------------------------------------------------------------------------

STOPWORDS = frozenset({
    # artigos e pronomes
    "o", "a", "os", "as", "um", "uma", "uns", "umas",
    "de", "do", "da", "dos", "das", "no", "na", "nos", "nas",
    "em", "por", "para", "com", "sem", "sob", "sobre",
    "e", "ou", "mas", "que", "se", "entao", "então",
    "eu", "tu", "ele", "ela", "nos", "nós", "vos", "vós",
    "eles", "elas", "meu", "minha", "seu", "sua", "nosso", "nossa",
    "isso", "isto", "aquilo", "aqui", "ali", "la", "lá", "ca", "cá",
    # verbos auxiliares comuns (verbos de AÇÃO ficam FORA: remover, validar, ...)
    "ser", "estar", "ter", "haver", "ir", "fazer", "dar", "ver",
    # palavras genéricas que gerariam falsos positivos
    "arquivo", "coisa", "parte", "todo", "toda", "tudo", "nada",
    "problema", "erro", "tarefa", "pedido", "solicitacao", "solicitação",
    "agora", "depois", "antes", "sempre", "nunca", "talvez",
    "vez", "vezes", "tipo",
})


# Verbos de ação reconhecidos pela regra de "verbo+alvo técnico" em match_action.
ACTION_VERBS = frozenset({
    "remover", "validar", "build", "criar", "abrir", "fechar",
    "atualizar", "mover", "editar", "rodar", "checar", "fix",
    "deploy", "instalar", "configurar", "testar", "rodar",
    "investigar", "corrigir", "rodada", "merge", "commitar",
})


# ---------------------------------------------------------------------------
# Pré-processamento
# ---------------------------------------------------------------------------


def _tokens(text: str) -> list[str]:
    """Tokeniza preservando hifens/pontos dentro de identificadores técnicos.

    Remove apenas pontuação solta e stopwords. NÃO remove identificadores
    técnicos (hermes-agent, mount, nix, glacier, KRY-001, paths, etc.).
    """
    if not text:
        return []
    raw = re.findall(r"[A-Za-z0-9_./\-]+", text.lower())
    return [t for t in raw if t and t not in STOPWORDS and len(t) > 1]


# ---------------------------------------------------------------------------
# Funções de match (uma por concern, conforme spec)
# ---------------------------------------------------------------------------


def match_explicit_topic(request: str, prohibited: list[str]) -> bool:
    """Tópicos proibidos batem por substring case-insensitive em ambos os lados.

    Sem overlap de tokens — match literal. Precedência absoluta sobre tudo.
    """
    r = request.lower().strip()
    if not r:
        return False
    return any(p.lower() in r or r in p.lower() for p in prohibited)


def match_action(request: str, action_summary: str,
                 commands_allowed: list[str]) -> bool:
    """Match forte contra next_action.summary OU commands_allowed.

    Regras:
      1. substring significativa (request dentro de action OU vice-versa);
      2. ≥2 tokens técnicos em comum (request ∩ action);
      3. verbo de ação + alvo técnico em comum;
      4. qualquer comando de commands_allowed como substring na request;
      5. ≥1 token técnico de commands_allowed em comum com a request.
    """
    r = request.lower().strip()
    if not r:
        return False
    a = action_summary.lower().strip() if action_summary else ""
    r_tokens = set(_tokens(r))
    a_tokens = set(_tokens(a)) if a else set()

    # 1. substring forte
    if a:
        if len(r) >= 8 and r in a:
            return True
        if len(a) >= 8 and a in r:
            return True

    # 2. ≥2 tokens técnicos em comum
    if len(r_tokens & a_tokens) >= 2:
        return True

    # 3. verbo de ação + alvo técnico em comum
    if r_tokens & a_tokens & ACTION_VERBS:
        # precisa também de algum alvo técnico (não-verb) compartilhado
        non_verb_shared = (r_tokens & a_tokens) - ACTION_VERBS
        if non_verb_shared:
            return True

    # 4/5. commands_allowed
    for cmd in commands_allowed or []:
        c = cmd.lower().strip()
        if not c:
            continue
        # substring do comando na request
        if len(c) >= 4 and c in r:
            return True
        # algum token técnico do comando está na request
        c_tokens = set(_tokens(c))
        if c_tokens and (r_tokens & c_tokens):
            return True

    return False


def match_blocker(request: str, blockers: list[dict[str, Any]]) -> bool:
    """Match forte contra blockers: id exato, substring forte, ou ≥2 tokens."""
    r = request.lower().strip()
    if not r or not blockers:
        return False
    r_tokens = set(_tokens(r))

    for b in blockers:
        bid = (b.get("id") or "").lower().strip()
        summary = (b.get("summary") or "").lower()
        evidence = (b.get("evidence") or "").lower()

        # 1. id exato como boundary word
        if bid and re.search(rf"\b{re.escape(bid)}\b", r):
            return True

        # 2. substring forte em summary OU evidence
        for text in (summary, evidence):
            if len(r) >= 10 and r in text:
                return True

        # 3. ≥2 tokens técnicos em comum (summary OR evidence)
        for text in (summary, evidence):
            if len(r_tokens & set(_tokens(text))) >= 2:
                return True

    return False


def match_file(request: str, file_path: str) -> bool:
    """Match estrito contra location.file.

    Regras:
      1. path completo aparece como substring na request;
      2. basename aparece como token isolado (boundary);
      3. sufixo de 2 últimos segmentos aparece como substring.

    Nunca casa por token parcial isolado (ex.: "hermes" sem ".nix").
    """
    r = request.strip()
    if not r or not file_path:
        return False
    fp = file_path.strip()
    if not fp:
        return False

    # 1. path completo na request
    if fp in r:
        return True

    # 2. basename como boundary word
    basename = fp.rsplit("/", 1)[-1]
    if basename and re.search(rf"\b{re.escape(basename)}\b", r):
        return True

    # 3. sufixo de 2 últimos segmentos
    if "/" in fp:
        parts = fp.split("/")
        if len(parts) >= 2:
            tail2 = "/".join(parts[-2:])
            if tail2 and tail2 in r:
                return True

    return False


def match_project_context(request: str, project: str, repo: str,
                          title: str) -> bool:
    """Match apenas contra project, repository, title. Nunca produz CONTINUE.

    Match por ≥1 token técnico compartilhado (sem stopwords).
    """
    r_tokens = set(_tokens(request))
    if not r_tokens:
        return False
    for field in (project, repo, title):
        if not field:
            continue
        f_tokens = set(_tokens(field))
        if r_tokens & f_tokens:
            return True
    return False


# ---------------------------------------------------------------------------
# Classificação (precedência fixa)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Classification:
    decision: str
    reason: str
    allowed_action: str
    exit_code: int


def classify(request: str, mission: dict[str, Any]) -> Classification:
    """Aplica a precedência e devolve uma única decisão.

    Precedência (primeira que casa vence):
      1. prohibited_topics           → FOCUS_CHANGE_REQUIRED (rc 3)
      2. match_action                → CONTINUE             (rc 0)
      3. match_blocker               → CONTINUE             (rc 0)
      4. match_file                  → CONTINUE             (rc 0)
      5. match_project_context       → RELATED_BUT_DEFER    (rc 2)
      6. fallback                    → FOCUS_CHANGE_REQUIRED (rc 3)
    """
    request = request or ""
    focus = mission.get("focus", {}) or {}
    location = mission.get("location", {}) or {}
    next_action = mission.get("next_action", {}) or {}
    focus_guard = mission.get("focus_guard", {}) or {}

    prohibited = focus_guard.get("prohibited_topics", []) or []

    # 1. prohibited topics têm precedência absoluta
    if match_explicit_topic(request, prohibited):
        return Classification(
            decision=DEC_FOCUS_CHANGE_REQUIRED,
            reason="request matches a focus_guard.prohibited_topics entry",
            allowed_action="none — pedir transição explícita via mission switch/new",
            exit_code=EXIT_FOCUS_CHANGE_REQUIRED,
        )

    # 2. match forte com próxima ação
    action_summary = next_action.get("summary", "") or ""
    commands_allowed = next_action.get("commands_allowed", []) or []
    if match_action(request, action_summary, commands_allowed):
        return Classification(
            decision=DEC_CONTINUE,
            reason="request matches next_action (summary or commands_allowed)",
            allowed_action="execute next_action.commands_allowed",
            exit_code=EXIT_CONTINUE,
        )

    # 3. match forte com blocker
    blockers = mission.get("blockers", []) or []
    if match_blocker(request, blockers):
        return Classification(
            decision=DEC_CONTINUE,
            reason="request matches an active blocker",
            allowed_action="investigate blocker before resuming next_action",
            exit_code=EXIT_CONTINUE,
        )

    # 4. match explícito com arquivo principal
    file_path = location.get("file", "") or ""
    if match_file(request, file_path):
        return Classification(
            decision=DEC_CONTINUE,
            reason="request matches location.file",
            allowed_action="execute next_action.commands_allowed",
            exit_code=EXIT_CONTINUE,
        )

    # 5. mesmo projeto, sem match forte → RELATED_BUT_DEFER
    if match_project_context(
        request,
        focus.get("project", "") or "",
        location.get("repository", "") or "",
        focus.get("title", "") or "",
    ):
        return Classification(
            decision=DEC_RELATED_BUT_DEFER,
            reason="request matches project/repository/title but not the current step",
            allowed_action=(
                "queue for later step or transition via mission switch"
            ),
            exit_code=EXIT_RELATED_BUT_DEFER,
        )

    # 6. ambiguidade → nunca CONTINUE
    return Classification(
        decision=DEC_FOCUS_CHANGE_REQUIRED,
        reason="no reliable match against mission fields",
        allowed_action="none — pedir clarificação humana",
        exit_code=EXIT_FOCUS_CHANGE_REQUIRED,
    )


# ---------------------------------------------------------------------------
# Pré-condições: missão válida?
# ---------------------------------------------------------------------------


def _mission_yaml_only(workspace: Path) -> bool:
    base = kryonix_dir(workspace)
    return (base / "mission.yaml").exists() and not (base / "mission.json").exists()


def _validate_mission_min(mission: dict[str, Any]) -> list[str]:
    """Validação mínima para o classificador (não toca o Navigator).

    Campos exigidos para o Focus Guard operar:
      focus.project, focus.title, location.repository,
      location.file, next_action.summary, focus_guard.locked,
      focus_guard.prohibited_topics.
    """
    required: tuple[tuple[str, ...], ...] = (
        ("focus", "project"),
        ("focus", "title"),
        ("focus", "mission_id"),
        ("location", "repository"),
        ("location", "file"),
        ("next_action", "summary"),
        ("focus_guard", "prohibited_topics"),
    )
    errors: list[str] = []
    for path in required:
        cur: Any = mission
        ok = True
        for key in path:
            if not isinstance(cur, dict) or key not in cur:
                ok = False
                errors.append(".".join(path))
                break
            cur = cur[key]
        if ok and (cur is None or cur == ""):
            errors.append(".".join(path))
    return errors


# ---------------------------------------------------------------------------
# Renderização do painel
# ---------------------------------------------------------------------------


def _safe(d: dict, *path: str, default: str = "—") -> str:
    cur: Any = d
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    if cur is None or cur == "":
        return default
    if isinstance(cur, list):
        return ", ".join(str(x) for x in cur) if cur else default
    return str(cur)


def render_panel(mission: dict[str, Any] | None,
                 request: str,
                 classification: Classification | None,
                 forced_decision: str | None = None,
                 forced_action_required: str | None = None) -> str:
    """Renderiza o painel FOCUS GUARD.

    forced_decision: usado quando a missão está ausente/inválida e a
    decisão vem do pipeline de pré-condição (MISSION_MISSING / INVALID_STATE),
    não de `classify()`.
    """
    if mission is None:
        mission = {}
    lines = [
        "FOCUS GUARD",
        "",
        f"Missão ativa:     "
        f"{_safe(mission, 'focus', 'mission_id')} — "
        f"{_safe(mission, 'focus', 'title')}",
        f"Próxima ação:     {_safe(mission, 'next_action', 'summary')}",
        f"Solicitação:      {request}",
        "",
    ]
    if classification is not None:
        lines.extend([
            f"Decisão:          {classification.decision}",
            f"Motivo:           {classification.reason}",
            f"Ação permitida:   {classification.allowed_action}",
            f"Ação exigida:     "
            f"{'nenhuma' if classification.decision == DEC_CONTINUE else 'pedir clarificação humana antes de prosseguir'}",
        ])
    elif forced_decision is not None:
        lines.extend([
            f"Decisão:          {forced_decision}",
            "Motivo:           estado canônico ausente ou inválido",
            "Ação permitida:   nenhuma",
            f"Ação exigida:     {forced_action_required or 'rodar mission-manager para criar/selecionar missão'}",
        ])
    else:
        lines.extend([
            "Decisão:          (não classificada)",
            "Motivo:           estado canônico ausente ou inválido",
            "Ação permitida:   nenhuma",
            "Ação exigida:     rodar mission-manager para criar/selecionar missão",
        ])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Pipeline principal
# ---------------------------------------------------------------------------


def _emit_no_mission(workspace: Path, request: str) -> int:
    print(render_panel(
        None, request, None,
        forced_decision=DEC_MISSION_MISSING,
        forced_action_required=(
            "rodar mission-manager para criar/selecionar missão"
        ),
    ))
    return EXIT_MISSION_MISSING


def _emit_invalid_state(workspace: Path, request: str,
                        reason: str, details: list[str]) -> int:
    print(render_panel(
        None, request, None,
        forced_decision=DEC_INVALID_STATE,
        forced_action_required=(
            "rodar mission-manager após corrigir mission.json"
        ),
    ))
    # Anexa linhas de detalhe (sem alterar o painel base canônico)
    print("")
    print(f"Motivo detalhado: {reason}")
    for d in details:
        print(f"  - {d}")
    if reason == "yaml_legacy":
        print("")
        print("Migração pendente: mission.yaml detectado em vez de mission.json.")
        print("Migre manualmente: copie o conteúdo para mission.json usando")
        print("examples/state.example.json como molde e apague mission.yaml.")
    elif reason == "json_parse_error":
        print("")
        print("Orientação: mission.json existe mas não é JSON válido.")
    elif reason == "schema_missing_fields":
        print("")
        print("Orientação: mission.json é JSON válido mas faltam campos obrigatórios.")
    return EXIT_INVALID_STATE


def run(workspace: Path, request: str) -> int:
    """Lógica principal. Retorna o exit code."""
    workspace = workspace.resolve()

    # Pré-condições: missão presente e válida
    if _mission_yaml_only(workspace):
        return _emit_invalid_state(
            workspace, request, "yaml_legacy",
            ["mission.yaml detectado; mission.json ausente"],
        )
    if not (kryonix_dir(workspace) / "mission.json").exists():
        return _emit_no_mission(workspace, request)

    try:
        mission = load_mission(workspace)
    except json.JSONDecodeError as exc:
        return _emit_invalid_state(
            workspace, request, "json_parse_error",
            [f"mission.json inválido: {exc}"],
        )

    errors = _validate_mission_min(mission)
    if errors:
        return _emit_invalid_state(
            workspace, request, "schema_missing_fields",
            [f"campo obrigatório ausente: {e}" for e in errors],
        )

    # Classificação
    classification = classify(request, mission)
    print(render_panel(mission, request, classification))
    return classification.exit_code


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="kryonix-focus-guard",
        description="Classificador read-only de solicitações Kryonix.",
    )
    p.add_argument(
        "--workspace",
        type=Path,
        default=Path.home() / "Proyectos" / "kryonix-dev",
        help="Raiz do workspace (default: ~/Proyectos/kryonix-dev)",
    )
    p.add_argument(
        "--request",
        required=True,
        help='Solicitação textual a classificar (ex.: "revisar o Vault")',
    )
    args = p.parse_args(argv)
    return run(args.workspace, args.request)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
