# Webhook de teste (WhatsApp API)

Documentacao funcional completa:
- `docs/arquitetura-agentes.md`
- `docs/governanca-identidade-crm.md`
- `docs/mcp-tools-crm.md`
- `docs/plano-refino-agente-crm.md`

Setup inicial para capturar payloads do webhook e validar integracao com seu numero.

## 1) Criar ambiente virtual

```bash
python3 -m venv .venv
source .venv/bin/activate
```

## 2) Instalar dependencias

```bash
pip install -r requirements.txt
```

## 3) Configurar variaveis

```bash
cp .env.example .env
```

Edite `.env` e ajuste `WEBHOOK_VERIFY_TOKEN` se seu provedor exigir validacao.

Variaveis novas para a proxima fase (buffer + transcricao):
- Gemini: `GEMINI_API_KEY`, `GEMINI_TRANSCRIBE_MODEL`, `GEMINI_TRANSCRIBE_PROMPT`
- Agentes Gemini: `GEMINI_AGENT_MODEL`, `AGENT_CRM_SYSTEM_PROMPT`, `AGENT_MEDICAO_SYSTEM_PROMPT`
- Router Gemini: `ROUTER_USE_AI`, `GEMINI_ROUTER_MODEL`, `AGENT_ROUTER_SYSTEM_PROMPT`
- n8n Medicao: `N8N_MEDICAO_WEBHOOK_URL`, `N8N_MEDICAO_TIMEOUT_SECONDS`
- Redis: `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB`, `REDIS_PASSWORD`, `REDIS_SSL`, `REDIS_KEY_PREFIX`
- Timeouts Redis: `REDIS_CONNECT_TIMEOUT_SECONDS`, `REDIS_READ_TIMEOUT_SECONDS`
- Buffer: `BUFFER_TEXT_WINDOW_SECONDS`, `BUFFER_AUDIO_WINDOW_SECONDS`, `BUFFER_WORKER_POLL_SECONDS`, `BUFFER_LOCK_TTL_SECONDS`

## 4) Subir servidor

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

## 4.1) Subir worker de buffer (processo separado)

```bash
python -m app.buffer_worker
```

Endpoints:
- `GET /health`
- `GET /webhook` (verificacao opcional com token)
- `POST /webhook` (recebe e loga payload)
- `GET /debug/buffer/{numero}` (diagnostico do buffer Redis)

Logs gerados:
- Terminal do `uvicorn` com `Payload JSON`, `Normalized Event` e `Type Details`
- Arquivo NDJSON em `logs/webhook_events.ndjson` com payload bruto + normalizado

Diagnostico do buffer:
- Exemplo: `GET /debug/buffer/5511933851277`
- Com mensagens detalhadas: `GET /debug/buffer/5511933851277?include_messages=true`

## Controle de acesso por numero (NocoDB)

Ao receber `message.received`, o webhook consulta o NocoDB por `numero`.

- Endpoint usado: `GET {URL_NOCO}/api/v2/tables/{NOCO_TABLE_ID}/records?where=(numero,eq,<numero>)&limit=1`
- Auth: header `xc-token: TOKEN_NOCO`
- Padrao de telefone: `DDI+DDD+numero` (ex.: `5511933851277`)

Se o numero nao existir na tabela, o sistema envia mensagem padrao de bloqueio via Zapster:

- Endpoint: `POST {ZAPSTER_SEND_URL}`
- Body minimo:
  - `recipient` (numero do remetente)
  - `text` (mensagem padrao)
  - `instance_id` (`INSTANCE_ID`)

## Roteamento por agente (estado em `agenteAtual`)

Com numero permitido, o fluxo atual funciona como maquina de estado:

- `agenteAtual = 0`: router pergunta qual agente o usuario deseja (`agenteCRM` ou `agenteMedicao`)
- `agenteAtual = 1`: agenteCRM responde (Gemini)
- `agenteAtual = 2`: mensagem do usuario e encaminhada para webhook n8n do agenteMedicao

No modo atual, o router tenta decidir com Gemini e, se houver ambiguidade, usa fallback por palavras-chave.
A troca de agente aciona atualizacao da coluna `agenteAtual` no NocoDB (ferramenta interna de update).

Observacoes de regra:
- Quando o usuario tem acesso apenas a um agente (`permissao=false`), o fluxo vai direto para ele.
- Nessa condicao, `#sair` nao muda de agente e segue no agente unico permitido.

Quando `agenteAtual` estiver em `1` ou `2`, a resposta agora pode ser gerada via Gemini com os prompts de sistema de cada agente.

Comandos:

- `agente1`: atualiza `agenteAtual` para `1` e confirma selecao
- `agente2`: atualiza `agenteAtual` para `2` e confirma selecao
- `#sair`: volta para router (`agenteAtual = 0`) quando `permissao=true`

Regras de permissao:

- `permissao=true`: contato pode escolher entre os dois agentes
- `permissao=false`: usa apenas o agente permitido por `agenteCRM/agenteMedicao`
- se ambos `agenteCRM` e `agenteMedicao` forem `false`: envia mensagem de sem acesso

## Buffer de mensagens (Redis)

- Mensagens `text` e `audio` entram em buffer por numero.
- Janela padrao:
  - texto: `BUFFER_TEXT_WINDOW_SECONDS` (default 8s)
  - audio: `BUFFER_AUDIO_WINDOW_SECONDS` (default 20s)
- O worker processa somente a versao mais recente do buffer por numero (debounce robusto).
- Audios sao transcritos via Gemini antes de seguir para o fluxo de permissao/roteamento.
- Em producao, mantenha `BUFFER_RETURN_MERGED_TEXT=false` para seguir o fluxo do router/agentes.
- Para testes rapidos, use `BUFFER_RETURN_MERGED_TEXT=true` para retornar direto o texto consolidado/transcrito.

## Tipos nao suportados por enquanto

- Para `image`, `document/file/pdf` e `video`, o bot responde:
  - `Desculpe, no momento nao posso processar fotos ou documentos, apenas texto ou mensagem de audio.`

## 5) Expor URL publica

Exemplo com ngrok:

```bash
ngrok http 8000
```

No painel da API nao oficial, configure:
- URL webhook: `https://SEU_DOMINIO/webhook`
- Metodo: `POST`
- Token/secret (se aplicavel)

## 6) Testar

1. Envie mensagem para o numero conectado.
2. Veja os logs no terminal do `uvicorn`.
3. Confirme campos principais (id, from, timestamp, type, content).

## 6.1) Testar MCP CRM (isolado)

Listar tools do MCP:

```bash
python scripts/test_mcp_http.py --url "$CRM_MCP_URL"
```

Chamar uma tool de teste:

```bash
python scripts/test_mcp_http.py --url "$CRM_MCP_URL" --tool list_users --args '{}'
```

## 7) Matriz de teste recomendada

Para mapear todos os formatos da sua API nao oficial, envie para o numero:

1. Texto simples
2. Texto com mencao
3. Resposta citando mensagem anterior
4. Imagem com legenda
5. Audio/voz
6. PDF/documento
7. Video com legenda
8. Localizacao
9. Contato

Depois, valide em `logs/webhook_events.ndjson` como cada tipo chega nos campos:
- `normalized.message.type`
- `normalized.message.text`
- `normalized.message.media.*`
- `normalized.context.quoted_message_id`
- `normalized.context.mentioned_ids`
# crm
