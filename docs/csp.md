# Security headers: CSP de produção (enforce e report-only)

O `SecurityHeadersMiddleware` (`apps/api/app/core/middleware.py`) só emite HSTS, CSP e
`Cache-Control` imutável em `/assets/` quando `settings.is_prod` é verdadeiro. Em local/dev
nada disso entra — a CSP quebraria o HMR do Vite (ver AD-029 em
[architecture.md](architecture.md)).

Este documento descreve a CSP, como trocar entre **enforce** e **report-only**, e o
procedimento para migrar uma CSP nova para enforce sem quebrar a tela.

---

## 1. As diretivas

A política base é a constante `CSP_POLICY`; `build_csp_policy()` deriva dela a política
efetiva. Cada diretiva é trava por teste em `apps/api/tests/test_csp.py` — **alterar
qualquer valor exige alterar o teste e aparece na revisão do PR**, por design.

| Diretiva | Valor | Por que |
|---|---|---|
| `default-src` | `'self'` | Fallback: tudo não listado abaixo só pode vir da própria origem. |
| `script-src` | `'self'` | Sem `'unsafe-inline'`/`'unsafe-eval'`: scripts inline só passam por nonce/hash, e o SPA é servido do mesmo host (AD-005). |
| `style-src` | `'self' 'unsafe-inline'` | O bundler e bibliotecas de UI emitem `style="..."` inline; sem isso a UI quebra. É o único afrouxamento deliberado da política. |
| `img-src` | `'self' data:` | Avatares/ícones embutidos como `data:`. |
| `font-src` | `'self' data:` | Fontes servidas pelo próprio bundle. |
| `connect-src` | `'self'` + extras | `fetch`/XHR/EventSource/WebSocket. Recebe a origem de `SENTRY_DSN` e as origens de `CSP_CONNECT_SRC` (ver §2). |
| `object-src` | `'none'` | Proíbe `<object>`/`<embed>` — vetor clássico de plugin. **Nunca pode virar `*`.** |
| `base-uri` | `'self'` | Impede `<base href>` injetado redirecionar URLs relativas. **Nunca pode virar `*`.** |
| `frame-ancestors` | `'none'` | Proíbe a app ser embutida em iframe (complementa `X-Frame-Options: DENY`). **Nunca pode virar `*`.** |
| `form-action` | `'self'` | Formulários só podem postar para a própria origem. |

`object-src`, `base-uri` e `frame-ancestors` são as diretivas de "trava" — o teste
`test_lockdown_directives_can_never_become_wildcard` falha se qualquer uma ganhar `*`.

---

## 2. `connect-src` e origens externas

`connect-src` é a única diretiva que cresce em runtime:

- **`SENTRY_DSN`** (Rustrak/Sentry do backend): a origem (`scheme://host[:port]`) é extraída
  e adicionada automaticamente. A credencial (`publickey`) e o path da DSN **não** vão para o
  header.
- **`CSP_CONNECT_SRC`**: lista de origens separadas por espaço, para qualquer outro host que
  o frontend chame direto (`fetch`, SSE, `WebSocket`).

Duplicatas são removidas e `'self'` nunca se repete. Exemplos:

```dotenv
CSP_CONNECT_SRC=https://api.outro-dominio.com https://rustrak.seu-dominio.com
```

e a diretiva resultante fica (sem repetir `https://rustrak.seu-dominio.com`, que também
chega via `SENTRY_DSN`):

```text
connect-src 'self' https://api.outro-dominio.com https://rustrak.seu-dominio.com
```

> [!IMPORTANT]
> **`SENTRY_DSN` do frontend ≠ `SENTRY_DSN` do backend.** O browser só precisa da origem
> Rustrak em `connect-src` se o SDK do frontend enviar eventos direto para ela. Como a DSN
> do frontend é injetada no build do Vite (`VITE_SENTRY_DSN`), o backend pode não conhecer
> esse host — nesse caso, informe-o em `CSP_CONNECT_SRC`.

---

## 3. Enforce vs report-only

O header escolhido depende de **uma** flag:

| `CSP_REPORT_ONLY` | Header emitido | Efeito no browser |
|---|---|---|
| `false` (default) | `Content-Security-Policy` | **Enforce**: violações são bloqueadas. |
| `true` | `Content-Security-Policy-Report-Only` | **Report-only**: violações são reportadas, nada é bloqueado. |

Em qualquer modo, só **um** dos dois headers é emitido — nunca ambos. Emitir o enforce
junto com o report-only faria o browser aplicar a política e anularia o sentido do modo de
observação. A flag só tem efeito em produção (em local/dev nenhuma CSP é emitida).

O report-only é o passo anterior ao enforce: ele permite descobrir um provedor externo
esquecido (um `connect-src` faltando, um script de analytics) pelo relatório do browser, sem
derrubar a tela de produção.

---

## 4. Coleta de relatórios (`report-uri` / `report-to`)

**Sem coleta por ora.** A política não inclui `report-uri` nem `report-to`, então o browser
reporta o report-only apenas no console do DevTools (aba Console mostra
`Refused to ... because it violates ...`) e descarta a violação. A decisão é subir com a CSP
em report-only e **observar pelo DevTools / QA**, não pelo servidor.

O motivo de não configurar um endpoint agora: um coletor é superfície nova (endpoint público,
sem autenticação, alvo de flood) e não é pré-requisito para observação manual durante a
validação. Quando houver volume que justifique automatizar, adicione `report-uri`/`report-to`
à `CSP_POLICY` em `build_csp_policy()` e trave a mudança com o mesmo teste.

---

## 5. Procedimento: subir uma CSP nova e migrar para enforce

O fluxo vale tanto para a primeira CSP de um cliente quanto após largar um provedor externo
que ampliou `connect-src`.

### 5.1 Testar em staging / report-only

1. Compile o frontend e rode a API com `APP_ENV=prod`. **Comece com a flag desligada** para
   confirmar que hoje tudo passa em enforce (baseline).
2. Ligue o report-only:
   ```dotenv
   CSP_REPORT_ONLY=true
   ```
   Redeploie. Confirme que a resposta traz **só** `Content-Security-Policy-Report-Only`
   (e não `Content-Security-Policy`):
   ```bash
   curl -sS -D - -o /dev/null https://app.seu-dominio.com/ | grep -i content-security-policy
   ```
3. Navegue pela aplicação (login, dashboard, upload, pagamento, qualquer fluxo com SSE e
   chamada externa) com o DevTools aberto e a aba **Console** visível. Cada violação aparece
   como `Refused to connect to 'https://host-externo' because it violates the following
   Content Security Policy directive: "connect-src ..."`.
4. Para cada host externo legítimo que aparecer, adicione-o a `CSP_CONNECT_SRC` (ou confirme
   que a origem do `SENTRY_DSN` do backend cobre o caso). Scripts inline legítimos exigem
   nonce/hash — não basta liberar `'unsafe-inline'` em `script-src`.

### 5.2 Confirmar que a política final está limpa

Com os extras já configurados e o report-only ainda ligado, repita o passo 3. O console deve
ficar **sem violações**. Qualquer host que continue aparecendo é um provedor externo
esquecido — resolva antes de seguir.

### 5.3 Ligar enforce

1. Desligue a flag (ou remova a variável — o default já é enforce):
   ```dotenv
   CSP_REPORT_ONLY=false
   ```
2. Redeploie. Confirme que agora só o enforce vai:
   ```bash
   curl -sS -D - -o /dev/null https://app.seu-dominio.com/ | grep -i content-security-policy
   # esperado: Content-Security-Policy: default-src 'self'; script-src 'self'; ...
   ```
3. `docs/operacoes.md` (validação pós-deploy) usa exatamente esse `grep` para o contrato de
   headers.

### 5.4 Reverter

Se um host não mapeado quebrar a tela em enforce, o rollback é uma variável: volte
`CSP_REPORT_ONLY=true` e redeploie. Nenhuma mudança de código é necessária para reverter o
modo. A política (as diretivas) só muda com mudança de código e teste.

---

## 6. Verificação automatizada

- `apps/api/tests/test_csp.py` trava cada diretiva, o `connect-src` com extras/Sentry sem
  duplicar, a impossibilidade de `*` em `object-src`/`base-uri`/`frame-ancestors` e o header
  emitido nos dois modos.
- `apps/api/tests/test_security_headers.py` cobre a presença/ausência de HSTS+CSP em
  prod/non-prod.