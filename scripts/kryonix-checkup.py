#!/usr/bin/env python3
"""kryonix-checkup: deriva o estado operacional do workspace Kryonix.

Modo estritamente read-only por padrão. Toda escrita fica restrita a
.kryonix/ dentro do workspace informado via --workspace.

Fontes observadas (todas opcionais e silenciosamente ignoradas se
ausentes):
  - .kryonix/mission.json  (fonte canônica humana)
  - repos/<slug>/          (status Git dos submodules monitorados)
  - systemctl --user       (serviços locais falhos)
  - .kryonix/triage.ndjson (eventos do focus-guard)

Saídas (sempre dentro de .kryonix/):
  - observed-state.json    (estado derivado, com checked_at)
  - kanban-candidates.json (cartões sugeridos, target_status=triage)
  - checkups/<UTC>.json    (snapshot imutável do momento)

Nenhuma escrita em ~/.hermes, no Vault, no Kanban, ou em projetos
operacionais. Sem rede. Sem subprocess com shell=True.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
MONITORED_SUBMODULES = ("kryonix", "kryonixos", "kryonix-vault")


# ---------------------------------------------------------------------------
# IO helpers — toda escrita passa por aqui para garantir o escopo .kryonix/
# ---------------------------------------------------------------------------


class ScopeError(RuntimeError):
    """Raised when a write would escape .kryonix/."""


def kryonix_dir(workspace: Path) -> Path:
    return workspace / ".kryonix"


def safe_write(workspace: Path, path: Path, payload: str) -> None:
    """Escreve apenas se o caminho cair dentro de .kryonix/ do workspace."""
    target = path.resolve()
    base = kryonix_dir(workspace).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise ScopeError(f"refusing to write outside .kryonix/: {target}") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")


# ---------------------------------------------------------------------------
# Leitura das fontes
# ---------------------------------------------------------------------------


def load_mission(workspace: Path) -> dict[str, Any]:
    """Carrega o estado canônico. Aceita mission.json (preferido)."""
    base = kryonix_dir(workspace)
    json_path = base / "mission.json"
    yaml_path = base / "mission.yaml"
    if json_path.exists():
        return json.loads(json_path.read_text(encoding="utf-8"))
    if yaml_path.exists():
        raise NotImplementedError(
            f"mission.yaml detectado em {yaml_path}, mas a Fase B só lê mission.json. "
            "Migre manualmente: copie o conteúdo para mission.json usando "
            "examples/state.example.json como molde e apague mission.yaml."
        )
    raise FileNotFoundError(
        f"missing mission.json at {json_path}. Create it from "
        "repos/kryonix-aura/examples/state.example.json before running the checkup."
    )


def git_status(repo: Path) -> dict[str, Any]:
    if not (repo / ".git").exists():
        return {"present": False, "path": str(repo)}
    out = {
        "present": True,
        "path": str(repo),
        "branch": None,
        "clean": True,
        "ahead": 0,
        "behind": 0,
        "untracked": 0,
        "modified": 0,
        "detached": False,
    }
    try:
        head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
            check=False, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        out["branch"] = head
        out["detached"] = head == "HEAD"
        porcelain = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            check=False, capture_output=True, text=True, timeout=10,
        ).stdout
        out["clean"] = porcelain.strip() == ""
        out["untracked"] = sum(1 for ln in porcelain.splitlines() if ln.startswith("??"))
        out["modified"] = sum(1 for ln in porcelain.splitlines() if ln and not ln.startswith("??"))
        ahead_behind = subprocess.run(
            ["git", "-C", str(repo), "rev-list", "--left-right", "--count", "HEAD...@{u}"],
            check=False, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        if "\t" in ahead_behind:
            ahead, behind = ahead_behind.split("\t")
            out["ahead"] = int(ahead)
            out["behind"] = int(behind)
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, ValueError):
        pass
    return out


def systemd_failed_local() -> dict[str, Any]:
    """Lista unidades falhadas via systemctl --user. Local apenas.

    Usa `--output=json` por ser estável desde systemd v243 e não depender
    de larguras de coluna nem do marcador `●` (introduzido em v252).
    """
    if not shutil.which("systemctl"):
        return {"available": False, "failed": []}
    res = subprocess.run(
        ["systemctl", "--user", "--output=json", "--no-pager", "list-units", "--failed"],
        check=False, capture_output=True, text=True, timeout=10,
    )
    if res.returncode != 0 or not (res.stdout or "").strip():
        return {"available": False, "failed": []}
    units: list[dict[str, Any]] = []
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return {"available": False, "failed": []}
    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict) and entry.get("active") == "failed":
                units.append({
                    "unit": entry.get("unit", "?"),
                    "since": entry.get("sub", ""),
                })
    return {"available": True, "failed": units, "scope": "user"}


def triage_events(workspace: Path) -> list[dict[str, Any]]:
    path = kryonix_dir(workspace) / "triage.ndjson"
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            out.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return out


# ---------------------------------------------------------------------------
# Derivação
# ---------------------------------------------------------------------------


def derive_observed_state(workspace: Path, mission: dict[str, Any]) -> dict[str, Any]:
    repos_dir = workspace / "repos"
    repo_states = {slug: git_status(repos_dir / slug) for slug in MONITORED_SUBMODULES}

    expected_branch = mission.get("location", {}).get("branch")
    expected_repo = mission.get("location", {}).get("repository")
    divergences: list[dict[str, Any]] = []

    if expected_repo in repo_states and repo_states[expected_repo].get("present"):
        actual = repo_states[expected_repo]
        if actual.get("branch") != expected_branch:
            divergences.append({
                "kind": "branch_mismatch",
                "repo": expected_repo,
                "expected": expected_branch,
                "actual": actual.get("branch"),
            })
        if not actual.get("clean", True):
            divergences.append({
                "kind": "working_tree_dirty",
                "repo": expected_repo,
                "modified": actual.get("modified", 0),
                "untracked": actual.get("untracked", 0),
            })
        if actual.get("detached"):
            divergences.append({
                "kind": "detached_head",
                "repo": expected_repo,
            })
        if actual.get("ahead", 0) or actual.get("behind", 0):
            divergences.append({
                "kind": "ahead_behind",
                "repo": expected_repo,
                "ahead": actual.get("ahead", 0),
                "behind": actual.get("behind", 0),
            })

    systemd = systemd_failed_local()
    for unit in systemd.get("failed", []):
        divergences.append({
            "kind": "systemd_failed",
            "scope": systemd.get("scope"),
            "unit": unit["unit"],
            "since": unit.get("since", ""),
        })

    triage = triage_events(workspace)
    open_triage = [t for t in triage if t.get("status", "open") == "open"]

    return {
        "schema_version": SCHEMA_VERSION,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "mission_id": mission.get("focus", {}).get("mission_id"),
        "workspace_root": str(workspace),
        "repos": repo_states,
        "systemd": systemd,
        "triage_open_count": len(open_triage),
        "divergences": divergences,
        "divergence_count": len(divergences),
    }


def derive_kanban_candidates(observed: dict[str, Any]) -> list[dict[str, Any]]:
    """Gera cartões sugeridos. Todos em triage. Sem promotion automática."""
    out: list[dict[str, Any]] = []
    now = observed["checked_at"]

    for d in observed.get("divergences", []):
        if d["kind"] == "systemd_failed":
            out.append({
                "title": f"Serviço local falhou: {d['unit']}",
                "body": (
                    f"Detectado pelo checkup em {now}. Scope: {d['scope']}. "
                    "Cartão criado em triage. Promova para todo apenas após "
                    "confirmar que pertence à missão ativa."
                ),
                "target_status": "triage",
                "priority": "P1",
                "source_kind": d["kind"],
                "evidence": d,
            })
        elif d["kind"] == "branch_mismatch":
            out.append({
                "title": f"Branch divergente em {d['repo']}: {d.get('actual')} ≠ {d.get('expected')}",
                "body": (
                    f"Esperado pela missão ativa: {d.get('expected')}. "
                    f"Head atual: {d.get('actual')}. Checkup em {now}."
                ),
                "target_status": "triage",
                "priority": "P1",
                "source_kind": d["kind"],
                "evidence": d,
            })
        elif d["kind"] == "working_tree_dirty":
            out.append({
                "title": f"Working tree sujo em {d['repo']} ({d.get('modified')} modified, {d.get('untracked')} untracked)",
                "body": f"Detectado pelo checkup em {now}. Sem commit automático.",
                "target_status": "triage",
                "priority": "P2",
                "source_kind": d["kind"],
                "evidence": d,
            })
        elif d["kind"] == "ahead_behind":
            out.append({
                "title": f"{d['repo']} {d.get('ahead')} ahead / {d.get('behind')} behind upstream",
                "body": f"Detectado pelo checkup em {now}.",
                "target_status": "triage",
                "priority": "P2",
                "source_kind": d["kind"],
                "evidence": d,
            })
        elif d["kind"] == "detached_head":
            out.append({
                "title": f"HEAD detached em {d['repo']}",
                "body": (
                    f"Risco de commit órfão. Detectado em {now}. "
                    "Criar branch antes de qualquer checkout adicional."
                ),
                "target_status": "triage",
                "priority": "P0",
                "source_kind": d["kind"],
                "evidence": d,
            })

    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="kryonix-checkup")
    p.add_argument(
        "--workspace",
        type=Path,
        default=Path("/home/rocha/Proyectos/kryonix-dev"),
        help="Caminho do meta-repo kryonix-dev (default: %(default)s).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Não grava arquivos. Apenas imprime o painel no stdout.",
    )
    p.add_argument(
        "--print-only",
        choices=["panel", "observed", "candidates", "all"],
        default="all",
        help="Quais artefatos imprimir no stdout.",
    )
    args = p.parse_args(argv)

    workspace = args.workspace.resolve()
    if not (workspace / ".git").exists():
        print(f"error: {workspace} is not a git repo", file=sys.stderr)
        return 2

    mission = load_mission(workspace)
    observed = derive_observed_state(workspace, mission)
    candidates = derive_kanban_candidates(observed)

    panel = render_panel(mission, observed, candidates)

    if args.dry_run or args.print_only != "all":
        if args.print_only in ("panel", "all"):
            print(panel)
        if args.print_only in ("observed", "all"):
            print("\n--- observed-state.json ---\n")
            print(json.dumps(observed, indent=2, ensure_ascii=False))
        if args.print_only in ("candidates", "all"):
            print("\n--- kanban-candidates.json ---\n")
            print(json.dumps(candidates, indent=2, ensure_ascii=False))
        return 0

    base = kryonix_dir(workspace)
    stamp = utc_stamp()
    safe_write(workspace, base / "observed-state.json", json.dumps(observed, indent=2, ensure_ascii=False) + "\n")
    safe_write(workspace, base / "kanban-candidates.json", json.dumps(candidates, indent=2, ensure_ascii=False) + "\n")
    safe_write(workspace, base / "checkups" / f"{stamp}.json", json.dumps({"observed": observed, "candidates": candidates}, indent=2, ensure_ascii=False) + "\n")

    print(panel)
    print(f"\nwrote: {base / 'observed-state.json'}")
    print(f"wrote: {base / 'kanban-candidates.json'}")
    print(f"wrote: {base / 'checkups' / (stamp + '.json')}")
    print("note: mission.json is human-canonical and was NOT modified.")
    return 0


def render_panel(mission: dict[str, Any], observed: dict[str, Any], candidates: list[dict[str, Any]]) -> str:
    focus = mission.get("focus", {})
    location = mission.get("location", {})
    blockers = mission.get("blockers", []) or []
    next_action = mission.get("next_action", {})
    guard = mission.get("focus_guard", {})

    lines: list[str] = []
    lines.append("📍 VOCÊ ESTÁ AQUI")
    lines.append("")
    lines.append(f"Projeto:      {focus.get('project', '?')}")
    lines.append(f"Missão:       {focus.get('mission_id', '?')} — {focus.get('title', '?')}")
    lines.append(f"Status:       {focus.get('status', '?')}")
    lines.append(f"Prioridade:   {focus.get('priority', '?')}")
    step = focus.get("step", {})
    lines.append(f"Etapa:        {step.get('current', '?')}/{step.get('total', '?')}")
    lines.append("")
    lines.append(f"Repo:         {location.get('repository', '?')}")
    lines.append(f"Branch:       {location.get('branch', '?')}")
    lines.append(f"Host:         {location.get('host', '?')}")
    lines.append(f"Arquivo:      {location.get('file', '?')}")
    lines.append("")
    if blockers:
        lines.append("Bloqueador(es):")
        for b in blockers:
            lines.append(f"- {b.get('id', '?')}: {b.get('summary', '?')}")
    else:
        lines.append("Bloqueador(es): nenhum registrado")
    lines.append("")
    lines.append("Próxima ação:")
    lines.append(next_action.get("summary", "?"))
    lines.append("")
    topics = guard.get("prohibited_topics", []) or []
    if topics:
        lines.append("Não fazer agora:")
        for t in topics:
            lines.append(f"- {t}")
        lines.append("")
    div = observed.get("divergence_count", 0)
    lines.append(f"Último checkup: {observed.get('checked_at', 'never')}")
    lines.append(f"Divergências:   {div}")
    if candidates:
        lines.append(f"Candidatos Kanban: {len(candidates)} (todos em triage)")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))