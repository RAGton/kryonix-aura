#!/usr/bin/env bash
# focus-guard.sh — wrapper fino para o Focus Guard do Kryonix.
#
# Responsabilidades deste wrapper (únicas):
#   - resolver o caminho absoluto de instalação
#     (skills/focus-guard/scripts/);
#   - subir três níveis para chegar em repos/kryonix-aura/;
#   - delegar para python3 scripts/kryonix-focus-guard.py.
#
# Não há parser, regra de negócio ou comparação aqui — tudo vive no
# kryonix-focus-guard.py, que importa kryonix_state. O wrapper apenas
# preserva o exit code do Python via exec.
#
# Validação de profundidade confirmada: ../../.. a partir de
# skills/focus-guard/scripts/ aterrissa em repos/kryonix-aura/.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
AURA_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd)"

if [ ! -f "${AURA_ROOT}/scripts/kryonix-focus-guard.py" ]; then
  echo "focus-guard.sh: kryonix-focus-guard.py não encontrado em ${AURA_ROOT}/scripts" >&2
  exit 70  # EX_OSFILE — script não consegue localizar seu módulo
fi

exec python3 "${AURA_ROOT}/scripts/kryonix-focus-guard.py" "$@"
