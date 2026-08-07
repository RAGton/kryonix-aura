"""Tests determinísticos para kryonix-focus-guard.

Cobre a spec obrigatória:
  1. pedido ligado à próxima ação → CONTINUE
  2. pedido ligado ao blocker → CONTINUE
  3. pedido ligado ao arquivo principal → CONTINUE
  4. mesmo projeto, etapa diferente → RELATED_BUT_DEFER
  5. item em prohibited_topics → FOCUS_CHANGE_REQUIRED
  6. outro projeto → FOCUS_CHANGE_REQUIRED
  7. solicitação ambígua → FOCUS_CHANGE_REQUIRED (nunca CONTINUE)
  8. missão ausente → MISSION_MISSING
  9. missão inválida → INVALID_STATE
 10. saída e exit code determinísticos
 11. nenhuma escrita em fixtures
 12. wrapper preserva todos os exit codes
 13. suite anterior (40) continua verde

Mais:
  - falsos positivos documentados (mesmo host, mesmo serviço, etc.)
  - precedência absoluta de prohibited_topics
  - basename/path/partial-token no arquivo
  - token técnico único vs dois no blocker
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

EXAMPLE_MISSION: dict[str, Any] = json.loads(
    (ROOT / "examples" / "state.example.json").read_text()
)


def _load_module(name: str, file: Path):
    spec = importlib.util.spec_from_file_location(name, file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# kryonix_state precisa estar em sys.modules ANTES do focus-guard.
_state = _load_module("kryonix_state", SCRIPTS / "kryonix_state.py")
fg = _load_module("kryonix_focus_guard", SCRIPTS / "kryonix-focus-guard.py")

WRAPPER = ROOT / "skills" / "focus-guard" / "scripts" / "focus-guard.sh"

REAL_WORKSPACE = Path("/home/rocha/Proyectos/kryonix-dev")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_workspace(tmp_path: Path,
                    mission: dict[str, Any] | None = None,
                    yaml_only: bool = False,
                    broken_json: bool = False) -> Path:
    ws = tmp_path / "ws"
    kdir = ws / ".kryonix"
    kdir.mkdir(parents=True, exist_ok=True)
    if yaml_only:
        (kdir / "mission.yaml").write_text(
            "schema_version: 1\nfocus:\n  project: legacy\n",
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


def _hash_dir(p: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for child in sorted(p.rglob("*")):
        if child.is_file():
            out[str(child.relative_to(p))] = child.read_bytes().hex()
    return out


# ---------------------------------------------------------------------------
# 1. pedido ligado à próxima ação → CONTINUE (rc 0)
# ---------------------------------------------------------------------------


def test_request_to_next_action_continues(tmp_path: Path):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "remover o mount incorreto e validar o build do host")
    assert rc == fg.EXIT_CONTINUE


def test_command_without_mission_context_does_not_continue(tmp_path: Path):
    """commands_allowed sozinho NÃO produz CONTINUE — é permissão, não
    pertencimento semântico. Esta regra é a correção que isola
    commands_allowed da decisão de classificação."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    # 'nix flake check' é commands_allowed da missão, mas a request não casa
    # com next_action.summary, file, project/title — só com o comando.
    rc = fg.run(ws, "rodar nix flake check em outro módulo")
    assert rc != fg.EXIT_CONTINUE


def test_command_only_with_project_name_defers(tmp_path: Path):
    """command_allowed + apenas project match → RELATED_BUT_DEFER, não CONTINUE."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "rodar kryx build")
    # 'kryx build' está em commands_allowed; sem match em summary/file/blocker.
    # 'kryx' não casa com project/repo/title (projeto é hermes-agent).
    # Espera-se FOCUS_CHANGE_REQUIRED (não CONTINUE, não RELATED).
    assert rc == fg.EXIT_FOCUS_CHANGE_REQUIRED


def test_command_match_with_strong_summary_continues_via_summary(tmp_path: Path):
    """Match com commands_allowed E summary → CONTINUE por causa do summary,
    não do comando. O teste confirma que o caminho pelo summary é o que decide."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    # 'remover o mount' casa com summary por substring.
    # Adicionar 'nix flake check' (commands_allowed) não muda a decisão:
    # ela já seria CONTINUE via summary.
    rc = fg.run(ws, "remover o mount e rodar nix flake check")
    assert rc == fg.EXIT_CONTINUE


def test_command_text_identical_to_allowed_but_other_component_not_continue(tmp_path: Path):
    """Texto idêntico a commands_allowed mas sobre outro componente não
    produz CONTINUE. Aqui 'nix flake check' é comando permitido, mas
    'kryonix-home' (outro submodule) não bate com nada."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "rodar nix flake check no kryonix-home")
    assert rc != fg.EXIT_CONTINUE


def test_classification_deterministic_with_missing_commands_allowed(tmp_path: Path):
    """commands_allowed ausente: classificação continua determinística."""
    mission = json.loads(json.dumps(EXAMPLE_MISSION))  # cópia profunda
    del mission["next_action"]["commands_allowed"]
    ws = _make_workspace(tmp_path, mission=mission)
    # Match forte via summary continua funcionando.
    rc1 = fg.run(ws, "remover o mount incorreto")
    assert rc1 == fg.EXIT_CONTINUE
    # Comando puro sem contexto continua sem produzir CONTINUE.
    rc2 = fg.run(ws, "rodar nix flake check em outro módulo")
    assert rc2 != fg.EXIT_CONTINUE


def test_classification_unaffected_by_malformed_commands_allowed(tmp_path: Path):
    """commands_allowed malformado (lista com strings vazias, tipos errados)
    não influencia classificação."""
    mission = json.loads(json.dumps(EXAMPLE_MISSION))
    mission["next_action"]["commands_allowed"] = ["", None, 42, "  "]
    ws = _make_workspace(tmp_path, mission=mission)
    # Sem commands_allowed "úteis", o classificador continua determinístico:
    # match por summary continua CONTINUE.
    rc1 = fg.run(ws, "remover o mount incorreto")
    assert rc1 == fg.EXIT_CONTINUE
    # E comando puro sem contexto continua sem CONTINUE.
    rc2 = fg.run(ws, "rodar nix flake check em outro módulo")
    assert rc2 != fg.EXIT_CONTINUE


# ---------------------------------------------------------------------------
# 2. pedido ligado ao blocker → CONTINUE
# ---------------------------------------------------------------------------


def test_request_to_blocker_id_continues(tmp_path: Path):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "duplicate-backup-mount precisa de atenção")
    assert rc == fg.EXIT_CONTINUE


def test_request_to_blocker_two_tokens_continues(tmp_path: Path):
    """Dois tokens técnicos do blocker summary: 'mount' + 'pod'."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "investigar duplicate mount no pod")
    assert rc == fg.EXIT_CONTINUE


def test_request_to_blocker_one_token_not_continue(tmp_path: Path):
    """Apenas um token técnico do blocker (mount) — não pode ser CONTINUE."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "investigar mount")
    # Sem match com action/file/project_context → FOCUS_CHANGE_REQUIRED
    assert rc == fg.EXIT_FOCUS_CHANGE_REQUIRED


def test_request_to_blocker_evidence_substring_continues(tmp_path: Path):
    """Substring forte contra evidence do blocker: o request inteiro
    (>=10 chars) aparece dentro de evidence."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    # evidence = 'hermes-agent.service falha no podman create com "duplicate mount destination"'
    # request aparece como substring do evidence.
    rc = fg.run(ws, "duplicate mount destination")
    assert rc == fg.EXIT_CONTINUE


def test_request_only_mentioning_service_not_enough(tmp_path: Path):
    """Apenas mencionar o nome do serviço (sem match em summary/evidence/file)
    NÃO produz CONTINUE. É o teste 9 do usuário: 'apenas um token técnico
    do blocker → não CONTINUE'."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "fazer deploy do hermes-agent.service")
    # 'hermes-agent.service' aparece em evidence como 1 token, sem outro
    # token técnico compartilhado → FOCUS_CHANGE_REQUIRED (não CONTINUE)
    assert rc != fg.EXIT_CONTINUE


# ---------------------------------------------------------------------------
# 3. pedido ligado ao arquivo principal → CONTINUE
# ---------------------------------------------------------------------------


def test_request_to_file_full_path_continues(tmp_path: Path):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "editar hosts/glacier/hermes.nix")
    assert rc == fg.EXIT_CONTINUE


def test_request_to_file_basename_continues(tmp_path: Path):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "renomear o hermes.nix")
    assert rc == fg.EXIT_CONTINUE


def test_request_to_file_two_segment_suffix_continues(tmp_path: Path):
    """Sufixo de 2 segmentos: 'glacier/hermes.nix'."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "ver o glacier/hermes.nix antes de tudo")
    assert rc == fg.EXIT_CONTINUE


def test_request_to_file_partial_token_not_continue(tmp_path: Path):
    """Token parcial 'hermes' (sem .nix) NÃO casa com match_file."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "olhar o hermes")
    assert rc != fg.EXIT_CONTINUE


# ---------------------------------------------------------------------------
# 4. mesmo projeto, etapa diferente → RELATED_BUT_DEFER
# ---------------------------------------------------------------------------


def test_same_project_step_mismatch_defers(tmp_path: Path):
    """Mesmo projeto (hermes-agent), etapa diferente da próxima ação."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "ajustar o hermes-agent deployment")
    assert rc == fg.EXIT_RELATED_BUT_DEFER


def test_same_repository_different_component_defers(tmp_path: Path):
    """Mesmo repo (kryonixos), componente diferente."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "modificar um módulo em kryonixos")
    assert rc == fg.EXIT_RELATED_BUT_DEFER


def test_same_service_different_action_defers(tmp_path: Path):
    """Mesmo serviço (hermes-agent), ação diferente."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "refatorar o hermes-agent para outro host")
    assert rc == fg.EXIT_RELATED_BUT_DEFER


def test_same_host_word_different_task_defers(tmp_path: Path):
    """Mesma palavra de host (glacier), tarefa totalmente diferente."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "revisar o glacier no orçamento do mês")
    # 'glacier' está em title → RELATED_BUT_DEFER (não CONTINUE)
    assert rc == fg.EXIT_RELATED_BUT_DEFER
    assert rc != fg.EXIT_CONTINUE


# ---------------------------------------------------------------------------
# 5. item explicitamente deferido → FOCUS_CHANGE_REQUIRED
#    (a spec fala em focus_guard.deferred; o schema atual não tem esse campo,
#    então o teste valida a regra paralela: prohibited_topics.)
# ---------------------------------------------------------------------------


def test_prohibited_topic_focus_change(tmp_path: Path):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "vault push dos backups")
    assert rc == fg.EXIT_FOCUS_CHANGE_REQUIRED


def test_prohibited_topic_with_file_reference_focus_change(tmp_path: Path):
    """Precedência absoluta: prohibited topic menciona o arquivo atual."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "vault push do hosts/glacier/hermes.nix")
    assert rc == fg.EXIT_FOCUS_CHANGE_REQUIRED


def test_prohibited_topic_substring_match_focus_change(tmp_path: Path):
    """Prohibited topic 'mcp' — request contém 'mcp'."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "investigar o mcp server")
    assert rc == fg.EXIT_FOCUS_CHANGE_REQUIRED


# ---------------------------------------------------------------------------
# 6. outro projeto → FOCUS_CHANGE_REQUIRED
# ---------------------------------------------------------------------------


def test_other_project_focus_change(tmp_path: Path):
    """Projeto 'rags' (não relacionado a hermes-agent)."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "implementar feature no rags")
    assert rc == fg.EXIT_FOCUS_CHANGE_REQUIRED


def test_completely_unrelated_request_focus_change(tmp_path: Path):
    """Pedido sem qualquer sobreposição técnica."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "limpar o Vault")
    assert rc == fg.EXIT_FOCUS_CHANGE_REQUIRED


# ---------------------------------------------------------------------------
# 7. solicitação ambígua nunca vira CONTINUE
# ---------------------------------------------------------------------------


def test_ambiguous_request_never_continues(tmp_path: Path):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    ambiguous = [
        "olá",
        "ajuda",
        "qualquer coisa",
        "remover o problema",  # problema é stopword
    ]
    for req in ambiguous:
        rc = fg.run(ws, req)
        assert rc != fg.EXIT_CONTINUE, (
            f"ambiguous request {req!r} virou CONTINUE (rc={rc})"
        )


def test_generic_word_only_does_not_continue(tmp_path: Path):
    """Uma palavra genérica em comum não produz CONTINUE."""
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc = fg.run(ws, "remover o problema")
    assert rc == fg.EXIT_FOCUS_CHANGE_REQUIRED


# ---------------------------------------------------------------------------
# 8. missão ausente → MISSION_MISSING
# ---------------------------------------------------------------------------


def test_missing_mission_returns_four(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path)  # sem mission.json
    rc = fg.run(ws, "qualquer coisa")
    out = capsys.readouterr().out
    assert rc == fg.EXIT_MISSION_MISSING
    assert "MISSION_MISSING" in out


def test_missing_mission_emits_panel(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path)
    fg.run(ws, "qualquer coisa")
    out = capsys.readouterr().out
    assert "FOCUS GUARD" in out
    assert "Decisão:" in out


# ---------------------------------------------------------------------------
# 9. missão inválida → INVALID_STATE
# ---------------------------------------------------------------------------


def test_yaml_only_returns_five_invalid_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path, yaml_only=True)
    rc = fg.run(ws, "qualquer coisa")
    out = capsys.readouterr().out
    assert rc == fg.EXIT_INVALID_STATE
    assert "INVALID_STATE" in out or "yaml" in out.lower()


def test_broken_json_returns_five(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path, broken_json=True)
    rc = fg.run(ws, "qualquer coisa")
    out = capsys.readouterr().out
    assert rc == fg.EXIT_INVALID_STATE


def test_missing_required_fields_returns_five(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    bad = {"schema_version": 1, "focus": {"project": "x"}}
    ws = _make_workspace(tmp_path, mission=bad)
    rc = fg.run(ws, "qualquer coisa")
    out = capsys.readouterr().out
    assert rc == fg.EXIT_INVALID_STATE
    assert "Detalhes" in out or "faltando" in out.lower() or "missing" in out.lower()


# ---------------------------------------------------------------------------
# 10. saída e exit code determinísticos
# ---------------------------------------------------------------------------


def test_two_runs_are_ideterministic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    rc1 = fg.run(ws, "remover o mount")
    out1 = capsys.readouterr().out
    rc2 = fg.run(ws, "remover o mount")
    out2 = capsys.readouterr().out
    assert rc1 == rc2 == fg.EXIT_CONTINUE
    assert out1 == out2


def test_panel_contains_required_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    fg.run(ws, "remover o mount")
    out = capsys.readouterr().out
    required = [
        "FOCUS GUARD",
        "Missão ativa:",
        "Próxima ação:",
        "Solicitação:",
        "Decisão:",
        "Motivo:",
        "Ação permitida:",
        "Ação exigida:",
    ]
    for field in required:
        assert field in out, f"campo obrigatório ausente: {field!r}"


# ---------------------------------------------------------------------------
# 11. nenhuma escrita em fixtures
# ---------------------------------------------------------------------------


def test_no_write_to_fixture(tmp_path: Path):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    before = _hash_dir(ws)
    # roda TODOS os caminhos não-erro pelo menos uma vez
    for req in [
        "remover o mount",
        "duplicate-backup-mount",
        "vault push",
        "olhar o hermes",
        "ajustar o hermes-agent",
    ]:
        fg.run(ws, req)
    after = _hash_dir(ws)
    assert before == after, "Focus Guard escreveu no fixture!"


def test_real_workspace_not_created(tmp_path: Path):
    """Anti-regressão: rodar contra o workspace real não cria nada."""
    assert not (REAL_WORKSPACE / ".kryonix").exists()
    rc = fg.run(REAL_WORKSPACE, "qualquer coisa")
    assert rc == fg.EXIT_MISSION_MISSING
    assert not (REAL_WORKSPACE / ".kryonix").exists()


# ---------------------------------------------------------------------------
# 12. wrapper preserva todos os exit codes
# ---------------------------------------------------------------------------


WRAPPER_CASES = [
    # (request_text, want_rc, want_decision)
    ("remover o mount",                                        0, "CONTINUE"),
    ("duplicate-backup-mount",                                 0, "CONTINUE"),
    ("editar hosts/glacier/hermes.nix",                        0, "CONTINUE"),
    ("ajustar o hermes-agent deployment",                      2, "RELATED_BUT_DEFER"),
    ("vault push",                                             3, "FOCUS_CHANGE_REQUIRED"),
    ("implementar feature no rags",                            3, "FOCUS_CHANGE_REQUIRED"),
]


@pytest.mark.parametrize("request_text,want_rc,want_decision", WRAPPER_CASES)
def test_wrapper_preserves_exit_codes(
    tmp_path: Path, request_text: str, want_rc: int, want_decision: str
):
    ws = _make_workspace(tmp_path, mission=EXAMPLE_MISSION)
    res = subprocess.run(
        [str(WRAPPER), "--workspace", str(ws), "--request", request_text],
        capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == want_rc, (
        f"[{request_text}] rc={res.returncode}, esperado {want_rc}\n"
        f"stderr: {res.stderr}"
    )
    assert f"Decisão:          {want_decision}" in res.stdout, (
        f"[{request_text}] stdout não contém decisão esperada {want_decision!r}"
    )


def test_wrapper_yaml_only(tmp_path: Path):
    ws = _make_workspace(tmp_path, yaml_only=True)
    res = subprocess.run(
        [str(WRAPPER), "--workspace", str(ws), "--request", "x"],
        capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == fg.EXIT_INVALID_STATE


def test_wrapper_no_mission(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    res = subprocess.run(
        [str(WRAPPER), "--workspace", str(ws), "--request", "x"],
        capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == fg.EXIT_MISSION_MISSING


# ---------------------------------------------------------------------------
# 13. match_* unit tests (lógica interna)
# ---------------------------------------------------------------------------


def test_match_explicit_topic_precedence_over_others():
    """Mesmo se request matchar match_action, prohibited topic vence."""
    # 'mcp' está em prohibited; 'remover o mount' é o match action.
    # Request que diz "remover o mount via mcp" deve ser FOCUS_CHANGE.
    mission = EXAMPLE_MISSION
    c = fg.classify("remover o mount via mcp", mission)
    assert c.decision == fg.DEC_FOCUS_CHANGE_REQUIRED


def test_match_file_path_completo():
    assert fg.match_file("editar hosts/glacier/hermes.nix",
                         "hosts/glacier/hermes.nix")


def test_match_file_basename_exato():
    assert fg.match_file("renomear hermes.nix", "hosts/glacier/hermes.nix")


def test_match_file_two_segment_suffix():
    assert fg.match_file("ver glacier/hermes.nix",
                         "hosts/glacier/hermes.nix")


def test_match_file_partial_token_rejected():
    assert not fg.match_file("olhar o hermes", "hosts/glacier/hermes.nix")
    assert not fg.match_file("revisar glacier", "hosts/glacier/hermes.nix")


def test_match_action_two_tokens_continues():
    """Dois tokens técnicos em comum (não stopwords)."""
    # 'mount' e 'host' aparecem em ambos.
    summary = "Remover o mount incorreto e validar o build do host"
    assert fg.match_action("investigar mount no host", summary)


def test_match_action_one_verb_only_rejected_when_no_target():
    """Apenas verbo de ação em comum, sem alvo técnico compartilhado,
    deve ser False (a regra exige alvo não-verb)."""
    summary = "Remover o mount incorreto"
    # só 'remover' é compartilhado, sem alvo técnico comum → False
    assert not fg.match_action("remover algo", summary)


def test_match_blocker_one_token_rejected():
    blockers = [{"id": "x", "summary": "Dois volumes no pod do hermes-agent",
                 "evidence": ""}]
    assert not fg.match_blocker("investigar mount", blockers)


def test_match_blocker_two_tokens_accepted():
    """Dois tokens técnicos em comum entre request e summary do blocker."""
    blockers = [{"id": "x", "summary": "mount falhou no pod", "evidence": ""}]
    # tokens request: ["ver", "mount", "pod"]; tokens summary: ["mount", "falhou", "pod"]
    # intersecção: {"mount", "pod"} → 2 tokens
    assert fg.match_blocker("ver mount no pod", blockers)


def test_match_project_context_never_continues():
    """match_project_context só casa; quem decide CONTINUE é a pipeline."""
    # Esta função não retorna decisão, só booleano.
    assert fg.match_project_context(
        "ajustar o hermes-agent deployment",
        "hermes-agent", "kryonixos", "Restaurar Hermes no Glacier",
    )


def test_match_project_context_empty_request():
    assert not fg.match_project_context(
        "", "hermes-agent", "kryonixos", "Restaurar Hermes no Glacier",
    )


def test_match_project_context_stopword_only_request():
    """Request composta só de stopwords não casa."""
    assert not fg.match_project_context(
        "o a de do que",
        "hermes-agent", "kryonixos", "Restaurar Hermes no Glacier",
    )


def test_tokens_preserves_technical_identifiers():
    """Identificadores técnicos NÃO devem ser removidos."""
    toks = fg._tokens("editar /workspace/backups no hermes-agent.service")
    assert "hermes-agent.service" in toks
    assert "/workspace/backups" in toks or "workspace/backups" in toks


def test_tokens_removes_stopwords():
    toks = fg._tokens("o a de do que")
    assert toks == []


def test_classify_invariants():
    """Toda classificação retorna Classification com decisão e exit_code."""
    c = fg.classify("remover o mount", EXAMPLE_MISSION)
    assert c.decision == fg.DEC_CONTINUE
    assert c.exit_code == fg.EXIT_CONTINUE
    assert c.reason
    assert c.allowed_action
