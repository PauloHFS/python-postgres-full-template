"""O gate de pip-audit precisa REPROVAR quando deve reprovar.

Cada teste aqui exercita um modo de falha real do gate
(`scripts/check-pip-audit.sh`); nenhum depende de rede:

- requirements com vulnerabilidade conhecida  -> exit != 0, identificando a CVE
- requirements inexistente                    -> exit != 0  (nunca "verde sem auditar")
- requirements vazio                          -> exit != 0

O caminho feliz (export real + auditoria contra o PyPI) é exercitado pelo
próprio job `pip-audit` do CI, que roda o mesmo comando. Não é duplicado aqui:
duplicar pagaria rede duas vezes e faria a suíte depender de PyPI.

O pip-audit é instalado por `uvx` na primeira chamada. Se o cache da ferramenta
não existir e não houver rede, o teste falha com mensagem explícita — pular
esconderia o gate, que é justamente o defeito que este arquivo existe para
impedir.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
GATE = REPO_ROOT / "scripts" / "check-pip-audit.sh"

# Pacote com vulnerabilidade pública e fixa no tempo (PYSEC-2018-28,
# PYSEC-2023-74, entre outras). Com `--no-deps` o pip-audit não resolve a
# árvore de dependências, então o único motivo possível para reprovar é o
# advisory do pacote listado.
VULNERABLE_REQ = "requests==2.19.0\n"
VULN_ID_HINT = "PYSEC"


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
    """Reprova pelo MOTIVO certo: o advisory, não falha de rede ou resolução."""
    req = tmp_path / "requirements.txt"
    req.write_text(VULNERABLE_REQ, encoding="utf-8")
    res = _run(str(req), "--no-deps")
    saida = res.stdout + res.stderr
    assert res.returncode != 0, f"gate passou com pacote vulneravel:\n{saida}"
    assert "requests" in saida.lower(), f"saida sem o pacote esperado:\n{saida}"
    assert VULN_ID_HINT in saida, (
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
