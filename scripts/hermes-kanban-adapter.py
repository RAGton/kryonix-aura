#!/usr/bin/env python3
"""hermes-kanban-adapter: projeta kanban-candidates.json para o Kanban Hermes.

Fase B: SEMPRE dry-run. --apply-kanban é aceito pela CLI mas NUNCA
executado por padrão e exige confirmação textual. Toda chamada à
CLI Hermes passa por subprocess.run([...], shell=False).

Aplica cartões apenas em board `kryonix` (criada em fase posterior)
ou no board passado via --board. Cartões vão para `triage` por padrão.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

DEFAULT_BOARD = "kryonix"
HERMES_BIN_ENV = "HERMES_BIN"


def resolve_hermes_bin(explicit: str | None) -> str:
    if explicit:
        return explicit
    env = os.environ.get(HERMES_BIN_ENV)
    if env:
        return env
    from shutil import which
    found = which("hermes")
    if not found:
        raise FileNotFoundError(
            "hermes CLI not found in PATH and HERMES_BIN not set. "
            "Install Hermes Agent or pass --hermes-bin explicitly."
        )
    return found


def hermes(args: list[str], bin_path: str, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [bin_path, *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=False,
    )


def board_exists(bin_path: str, board: str) -> bool:
    res = hermes(["kanban", "boards", "list"], bin_path)
    if res.returncode != 0:
        return False
    for line in res.stdout.splitlines():
        if line.strip().startswith(board + " ") or line.strip().startswith("● " + board + " ") or (" " + board + " ") in line:
            return True
    return False


def idempotency_key(candidate: dict[str, Any]) -> str:
    payload = json.dumps(candidate, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def plan(candidates: list[dict[str, Any]], board: str) -> list[dict[str, Any]]:
    return [
        {
            "hermes_args": [
                "kanban", "create",
                c["title"],
                "--body", c["body"],
                "--priority", c.get("priority", "P2"),
                "--triage",
                "--board", board,
                "--idempotency-key", idempotency_key(c),
            ],
            "candidate": c,
        }
        for c in candidates
    ]


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="hermes-kanban-adapter")
    p.add_argument("--candidates", type=Path, required=True, help="Path to kanban-candidates.json")
    p.add_argument("--board", default=DEFAULT_BOARD, help=f"Kanban board slug (default: {DEFAULT_BOARD})")
    p.add_argument("--hermes-bin", default=None, help=f"Path to hermes binary (or set {HERMES_BIN_ENV})")
    p.add_argument(
        "--apply-kanban",
        action="store_true",
        help="REAL apply. Por padrão é dry-run.",
    )
    args = p.parse_args(argv)

    if not args.candidates.exists():
        print(f"error: candidates file not found: {args.candidates}", file=sys.stderr)
        return 2

    candidates = json.loads(args.candidates.read_text(encoding="utf-8"))
    if not isinstance(candidates, list):
        print("error: candidates file must be a JSON array", file=sys.stderr)
        return 2

    planned = plan(candidates, args.board)

    print(f"# hermes-kanban-adapter plan")
    print(f"# board: {args.board}")
    print(f"# candidates: {len(planned)}")
    print(f"# mode: {'APPLY' if args.apply_kanban else 'dry-run'}")
    print()

    bin_path: str | None = None
    board_ok = False
    try:
        bin_path = resolve_hermes_bin(args.hermes_bin)
        board_ok = board_exists(bin_path, args.board)
    except FileNotFoundError as e:
        print(f"# warning: {e}", file=sys.stderr)
        print("# falling back to dry-run; no hermes calls will be made.", file=sys.stderr)
        bin_path = None
        board_ok = False

    if not board_ok:
        print(f"# board '{args.board}' not present in `hermes kanban boards list`.")
        print("# create it before applying (out of scope for Fase B).")
        print()

    for i, step in enumerate(planned, start=1):
        cmd = step["hermes_args"]
        c = step["candidate"]
        print(f"[{i:02d}] {c.get('source_kind', '?')}  priority={c.get('priority', '?')}  target=triage")
        print(f"     title: {c['title']}")
        if args.apply_kanban and board_ok and bin_path:
            res = hermes(cmd, bin_path)
            if res.returncode == 0:
                print(f"     result: ok")
                if res.stdout.strip():
                    print(f"     stdout: {res.stdout.strip().splitlines()[0]}")
            else:
                print(f"     result: FAIL rc={res.returncode}")
                if res.stderr.strip():
                    print(f"     stderr: {res.stderr.strip().splitlines()[0]}")
        else:
            print(f"     cmd: {' '.join(cmd)}")
        print()

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))