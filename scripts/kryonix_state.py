"""kryonix_state: loader compartilhado de estado canônico Kryonix.

Fonte única de verdade para:
  - localizar o diretório `.kryonix/` de um workspace;
  - carregar o estado canônico da missão a partir de `.kryonix/mission.json`.

Política: somente leitura. Nada neste módulo escreve em disco, chama git,
inicia subprocessos de mutação, ou acessa a rede. Ele é importado tanto
pelo `kryonix-checkup` (que escreve os artefatos derivados) quanto pelo
`kryonix-navigator` (que é estritamente read-only).

Histórico: extraído de `kryonix-checkup.py` na Fase B para evitar duplicação
e impor uma única semântica de "qual é o arquivo canônico da missão".
A política de rejeitar `mission.yaml` é preservada como comportamento
intencional — ver test_load_mission_yaml_legacy_rejected.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def kryonix_dir(workspace: Path) -> Path:
    """Retorna o diretório `.kryonix/` canônico do workspace."""
    return workspace / ".kryonix"


def load_mission(workspace: Path) -> dict[str, Any]:
    """Carrega o estado canônico da missão a partir de `.kryonix/mission.json`.

    Aceita somente `mission.json`. A presença exclusiva de `mission.yaml` é
    tratada como estado legado e levanta `NotImplementedError` com a
    orientação de migração manual. Esta decisão é deliberada: o código,
    os testes e o schema vivo assumem JSON.
    """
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
