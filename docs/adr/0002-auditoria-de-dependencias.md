# ADR-0002 — Auditoria de dependências: export real no PR, árvore completa no semanal

**Status:** aceito (2026-12-10)
**Contexto do template:** `python-postgres-full-template`

## Contexto

Medições feitas no template (uv 0.13.10, pip-audit 2.10.1):

- `uv sync --frozen --no-dev` **não instala `pip` nem `setuptools`** no venv. O
  step atual (`pip-audit --path .venv-audit/lib/python3.13/site-packages`)
  auditava esse venv, ou seja, um ambiente que **não** representa o runtime do
  container.
- `pip-audit --path` apontando para um diretório **inexistente** retorna
  `RC=0` e `No known vulnerabilities found`. Se o caminho do venv mudar de
  dono/versão de Python, o job fecha **verde sem auditar nada**.
- Prova de que a ferramenta funciona: um venv de teste com `pip 24.0` e
  `requests 2.19.0` retorna `RC=1` com `PYSEC-2026-3721`, `PYSEC-2018-28` e
  `PYSEC-2023-74`.
- No frontend, `npm audit --omit=dev` mede só produção. O vetor real de
  ataque em dev dependency é o **script de instalação**, e o `npm ci` do CI não
  é o ambiente de ninguém: esse vetor vive na máquina do dev e no build.

## Decisão

**No PR (bloqueia merge, ~13 s):**
- `pip-audit` sobre o **export real de produção** (`uv export --no-dev` →
  `pip-audit -r`), que é a árvore que vai para a imagem.
- `npm audit --omit=dev --audit-level=moderate` como hoje.

**No semanal (`schedule`, nunca bloqueia PR):**
- `npm audit` **completo** (dev + prod) e `pip-audit` da árvore completa.
- Scanner de lockfile/instalação (Socket Firewall em modo wrapper) como
  auditoria do que entrou na semana.

## Consequências

- O PR passa a auditar o que realmente roda. Isso **expõe CVE que hoje o
  template não vê** — pode reprovar o primeiro PR depois da mudança. É o
  comportamento desejado.
- O `pip-audit` por `requirements` exportado não cobre dependências que o `uv`
  resolve em runtime nem binários do sistema; isso continua sendo trabalho do
  `trivy` na imagem.
- O semanal nasce como workflow separado, no mesmo horário do `restore-test`
  (domingo 03h), para não competir por minutos com o CI de PR.
- Socket Firewall bloqueia apenas malware **já confirmado** e depende de rede;
  não substitui `npm audit`/`pip-audit`, é camada extra.

## Alternativas rejeitadas

- **Manter o audit do venv sincronizado**: rejeitado — verde que não verifica.
- **Só o semanal, tirando o audit do PR**: rejeitado — ganha 13 s e perde o
  bloqueio antes do merge.
- **`osv-scanner` no lugar do `sfw`**: rejeitado para este ciclo — cobre
  lockfiles localmente, mas não intercepta a instalação; pode entrar depois como
  segunda fonte.
