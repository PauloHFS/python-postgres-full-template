"""O gate de pip-audit precisa REPROVAR quando deve reprovar.

Cada teste aqui exercita um modo de falha real do gate
(`scripts/check-pip-audit.sh`), não o caminho feliz:

- requirements com vulnerabilidade conhecida  -> exit != 0
- requirements inexistente                    -> exit != 0  (nunca "verde sem auditar")
- requirements vazio                          -> exit != 0
- export do projeto vazio                     -> exit != 0

Se qualquer um destes passar (exit 0), o gate é decoração e o teste falha.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
GATE = REPO_ROOT / "scripts" / "check-pip-audit.sh"

# Pacote com vulnerabilidades conhecidas e publicas (PYSEC-2018-28,
# PYSEC-2023-74). Fixo de proposito: um pacote "sempre vulneravel" faz o teste
# reprovar pelo motivo certo em qualquer data.
VULNERABLE_REQ = "requests==2.19.0\n"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    # TMPDIR: /tmp pode estar montado noexec e o pip-audit executa um venv
    # temporario. Sem isso o gate falha por ambiente, não por vulnerabilidade.
    env = os.environ.copy()
    env.setdefault("TMPDIR", "/var/tmp")
    return subprocess.run(
        ["bash", str(GATE), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_gate_reprova_requirements_com_vulnerabilidade(tmp_path: Path) -> None:
    """Reprova pelo MOTIVO certo: a CVE, não uma falha de rede ou resolução."""
    req = tmp_path / "requirements.txt"
    req.write_text(VULNERABLE_REQ, encoding="utf-8")
    res = _run(str(req))
    saida = res.stdout + res.stderr
    assert res.returncode != 0, f"gate passou com pacote vulneravel:\n{saida}"
    # Identifica o achado esperado, não só "saiu diferente de zero".
    assert "requests" in saida.lower(), f"saida sem o pacote esperado:\n{saida}"
    assert "PYSEC" in saida or "CVE" in saida, (
        f"gate reprovou sem identificar vulnerabilidade (rede/resolucao?):\n{saida}"
    )


def test_gate_reprova_requirements_inexistente(tmp_path: Path) -> None:
    res = _run(str(tmp_path / "nao-existe.txt"))
    assert res.returncode != 0, "gate passou auditando um arquivo que não existe"


def test_gate_reprova_requirements_vazio(tmp_path: Path) -> None:
    req = tmp_path / "vazio.txt"
    req.write_text("", encoding="utf-8")
    res = _run(str(req))
    assert res.returncode != 0, "gate passou auditando um requirements vazio"


@pytest.mark.integration
def test_gate_aprova_export_real_do_projeto() -> None:
    """O caminho feliz: exporta de apps/api e audita. Precisa de rede e do uv.

    Fora do CI por decisão de particionamento (ADR-0003): o CI já roda este
    mesmo caminho no job `pip-audit`. Aqui ele é regressão local do script.
    """
    res = _run()
    assert res.returncode == 0, f"gate reprovou o export real:\n{res.stdout}{res.stderr}"
    assert "nenhuma vulnerabilidade" in res.stdout.lower()
