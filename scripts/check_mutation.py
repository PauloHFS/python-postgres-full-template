"""Gate de mutation testing pontual com mutmut (sem depender de Postgres).

Executar dentro de `apps/api` após `uv sync --locked`:
    uv run --no-sync --with mutmut==3.10.0 python ../../scripts/check_mutation.py
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

from mutmut.mutation.data import SourceFileMutationData
from mutmut.stats import status_by_exit_code


def _load_target_modules(pyproject_path: Path) -> list[str]:
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    mutmut_cfg: dict[str, Any] = data.get("tool", {}).get("mutmut", {})
    targets = mutmut_cfg.get("only_mutate") or mutmut_cfg.get("source_paths") or []
    return [str(item) for item in targets]


def _append_github_summary(
    rows: list[tuple[str, int, int, int, int, float]], total_score: float
) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    lines = [
        "### Mutation Testing (`mutmut`)\n",
        "| Módulo | Killed | Timeout | Survived | No tests | Score |\n",
        "| --- | ---: | ---: | ---: | ---: | ---: |\n",
    ]
    for path_str, killed, timeout, survived, no_tests, score in rows:
        lines.append(
            f"| `{path_str}` | {killed} | {timeout} | {survived} | {no_tests} | {score:.1f}% |\n"
        )
    lines.append(f"\n**Score global (mutantes verificados):** {total_score:.1f}%\n")
    with Path(summary_path).open("a", encoding="utf-8") as fh:
        fh.writelines(lines)


def _evaluate_targets(
    targets: list[str], min_score: float
) -> tuple[list[tuple[str, int, int, int, int, float]], list[str], int, int, int, bool]:
    rows: list[tuple[str, int, int, int, int, float]] = []
    surviving_keys: list[str] = []
    total_killed = 0
    total_timeout = 0
    total_survived = 0
    failed = False

    for target in targets:
        data = SourceFileMutationData(path=Path(target))
        data.load()
        counts = Counter(status_by_exit_code[code] for code in data.exit_code_by_key.values())
        killed = counts["killed"]
        timeout = counts["timeout"]
        survived = counts["survived"]
        no_tests = counts["no tests"]
        checked = killed + timeout + survived

        if checked == 0:
            print(f"ERRO: nenhum mutante verificado para {target}", file=sys.stderr)
            failed = True
            score = 0.0
        else:
            score = (killed + timeout) * 100.0 / checked
            if score < min_score:
                print(
                    f"ERRO: score de {target} ({score:.1f}%) abaixo do mínimo ({min_score:.1f}%)",
                    file=sys.stderr,
                )
                failed = True

        total_killed += killed
        total_timeout += timeout
        total_survived += survived
        rows.append((target, killed, timeout, survived, no_tests, score))
        surviving_keys.extend(
            mutant_key
            for mutant_key, exit_code in data.exit_code_by_key.items()
            if status_by_exit_code[exit_code] == "survived"
        )

    return rows, surviving_keys, total_killed, total_timeout, total_survived, failed


def main() -> int:
    parser = argparse.ArgumentParser(description="Executa e valida mutation testing via mutmut.")
    parser.add_argument(
        "--min-score",
        type=float,
        default=72.0,
        help="Percentual mínimo global e por módulo sobre mutantes verificados (default: 72.0).",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Remove diretório mutants/ antes de rodar para garantir medição limpa.",
    )
    parser.add_argument(
        "--show-survived",
        type=int,
        default=20,
        help="Quantidade máxima de mutantes sobreviventes listados ao final.",
    )
    args = parser.parse_args()

    api_dir = Path.cwd()
    targets = _load_target_modules(api_dir / "pyproject.toml")
    if not targets:
        print("ERRO: [tool.mutmut].only_mutate não configurado em pyproject.toml", file=sys.stderr)
        return 2

    if args.fresh:
        shutil.rmtree(api_dir / "mutants", ignore_errors=True)

    run_proc = subprocess.run([sys.executable, "-m", "mutmut", "run"], check=False)
    if run_proc.returncode != 0:
        print(f"ERRO: mutmut run falhou com código {run_proc.returncode}", file=sys.stderr)
        return run_proc.returncode

    rows, surviving_keys, total_killed, total_timeout, total_survived, failed = _evaluate_targets(
        targets, args.min_score
    )
    total_checked = total_killed + total_timeout + total_survived
    total_score = (total_killed + total_timeout) * 100.0 / total_checked if total_checked else 0.0

    print("\n=== Resumo mutmut ===")
    for path_str, killed, timeout, survived, no_tests, score in rows:
        print(
            f"  {path_str}: killed={killed}, timeout={timeout}, "
            f"survived={survived}, no_tests={no_tests}, score={score:.1f}%"
        )
    print(f"  TOTAL: checked={total_checked}, score={total_score:.1f}% (min={args.min_score:.1f}%)")

    if surviving_keys and args.show_survived > 0:
        print(f"\nPrimeiros {min(len(surviving_keys), args.show_survived)} sobreviventes:")
        for key in surviving_keys[: args.show_survived]:
            print(f"  just mutate show {key}")

    _append_github_summary(rows, total_score)
    if total_score < args.min_score:
        failed = True

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
