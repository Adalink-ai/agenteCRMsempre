# Arquitetura dos Agentes (PT-BR)

Este documento descreve o estado atual da arquitetura do projeto, incluindo fluxo de mensagens, bufferizacao, roteamento, regras de permissao e integracoes externas.

## 1) Objetivo atual

O sistema recebe mensagens de WhatsApp via webhook (Zapster), processa/normaliza os eventos, aplica regras de acesso por numero no NocoDB, roteia o usuario entre agentes e executa o caminho correto:

- agenteCRM (resposta local com Gemini)
- agenteMedicao (handoff para n8n)

## 2) Componentes

- `FastAPI` (`app/main.py`): entrada do webhook, normalizacao e regras de negocio.
- `Buffer Worker` (`app/buffer_worker.py`): debounce/flush por numero usando Redis.
- `Redis`: buffer de mensagens, agenda de processamento e deduplicacao.
- `NocoDB`: fonte de permissao e estado de roteamento (`agenteAtual`).
- `Zapster API`: envio de mensagens de resposta no WhatsApp.
- `Gemini API`: transcricao de audio e respostas do agenteCRM/router.
- `n8n` (webhook Medicao): processamento completo do agenteMedicao.

## 3) Fluxo ponta a ponta

1. Zapster envia evento para `POST /webhook`.
2. Payload e headers sao normalizados e registrados.
3. Se tipo for `text` ou `audio`, a mensagem vai para buffer Redis.
4. Worker aguarda janela de debounce e faz flush da versao mais recente.
5. No flush:
   - junta textos em ordem de chegada;
   - transcreve audios via Gemini;
   - gera um texto consolidado para o fluxo de negocio.
6. Fluxo de negocio consulta NocoDB por `numero` e aplica permissao.
7. Com base em permissao e `agenteAtual`, roteia para CRM/Medicao/router.

## 4) Padrao de numero

Sempre usar `DDI + DDD + numero` (apenas digitos), exemplo:

- `5511933851277`

## 5) Regras de permissao e roteamento

### 5.1 Campos usados no NocoDB

- `numero`
- `permissao` (`true/false` como string)
- `agenteCRM` (`true/false`)
- `agenteMedicao` ou `agenteMedica` (`true/false`)
- `agenteAtual` (`0`, `1`, `2`)

### 5.2 Significado de `agenteAtual`

- `0`: router
- `1`: agenteCRM
- `2`: agenteMedicao

### 5.3 Comportamento

- Se numero nao existe no NocoDB: mensagem de sem acesso.
- Se `permissao=false` e apenas um agente permitido:
  - vai direto para o agente permitido;
  - `#sair` nao troca de agente.
- Se `permissao=true`:
  - router identifica escolha do usuario;
  - atualiza `agenteAtual` no NocoDB;
  - confirma mudanca de agente.

## 6) AgenteRouter (estado atual)

Funcao: identificar com qual agente o usuario quer falar.

- Primeiro tenta classificacao via Gemini (router AI).
- Se indefinido, faz fallback por palavras-chave.
- Se ainda indefinido, responde pedindo escolha explicita.
- Ao decidir, atualiza `agenteAtual` no NocoDB (ferramenta interna no backend).

## 7) AgenteCRM (estado atual)

- Quando `agenteAtual=1`, resposta local via Gemini com prompt de sistema do CRM.
- O system prompt recebe automaticamente um bloco `DadosInput` com `nome`, `id_user`, `role` e `numero` do contato resolvido no NocoDB.
- Apenas roles permitidas em `CRM_ALLOWED_ROLES` podem usar o agenteCRM (v1: `sales`).
- Modo de decisao principal atual: `CRM_LLM_FIRST_MODE=true` (LLM decide acao/tool; backend valida governanca e executa).
- O agenteCRM usa memoria de sessao no Redis para operacoes multi-turno (ex.: `create_company`).
- Para criacao de empresa, o fluxo coleta `name` e `type` (lead/cliente), pergunta se deseja campos opcionais e depois chama a tool MCP `create_company` com `owner_id = id_user`.
- Para edicao de empresa, o fluxo localiza a empresa com `search_companies`, valida ownership (sales edita apenas empresas proprias), coleta campos e executa `update_company` com confirmacao final.
- Para criacao de projeto, o fluxo localiza empresa (company_id obrigatorio), coleta `title`, `start_date`, `end_date`, `scope` e opcionais (`budget`, `description`), com confirmacao final antes de chamar `create_project`.
- Para consulta de tarefas, o fluxo usa `search_tasks` com default `status=pendente`, `limit=5` e ownership do usuario autenticado.
- Para conclusao de tarefa, o fluxo lista tarefas pendentes do usuario, pede selecao por numero, solicita confirmacao final e chama `complete_task`.
- Antes da execucao, o fluxo apresenta resumo final e exige confirmacao explicita (`sim`) para chamar a tool.
- O agente nao pode afirmar sucesso de criacao sem retorno real da tool MCP.
- Se Gemini falhar, usa fallback de resposta padrao.

## 8) AgenteMedicao (estado atual)

- Quando `agenteAtual=2`, o backend envia para webhook n8n:
  - `mensagem`
  - `numero`
- O processamento completo (IA + resposta WhatsApp) ocorre no n8n.
- Se falhar envio para n8n, sistema responde fallback ao usuario.

## 9) Bufferizacao (Redis)

### 9.1 Janela por tipo

- texto: `BUFFER_TEXT_WINDOW_SECONDS` (default 8)
- audio: `BUFFER_AUDIO_WINDOW_SECONDS` (default 20)

### 9.2 Mecanismo de debounce

- Cada mensagem incrementa `version` do numero.
- Agenda processamento com score de tempo (`zset`).
- Worker so processa a versao mais recente.

### 9.3 Ordem e limpeza

- Mensagens sao salvas em lista por numero na ordem de chegada.
- No flush, conteudo e consolidado em texto unico.
- Buffer e limpo apos processamento.

## 9.4 Memoria do agente CRM (Redis)

- Sessao por numero: `crm:session:{numero}`
- Historico curto: `crm:history:{numero}`
- Uso principal: manter contexto operacional de fluxos guiados (v1: cadastro de empresa)

## 10) Tipos de mensagem suportados

- `text`: suportado
- `audio/ptt/voice`: suportado (com transcricao)
- `image`, `video`, `file/document/pdf`: nao suportado no fluxo principal atual

Mensagem padrao para tipos nao suportados:

- `Desculpe, no momento nao posso processar fotos ou documentos, apenas texto ou mensagem de audio.`

## 11) Integracoes externas

### 11.1 NocoDB

- Busca de contato por `numero`
- Update de `agenteAtual`

### 11.2 Zapster

- Envio de mensagens de texto para usuario

### 11.3 Gemini

- Transcricao de audio
- Classificacao do router
- Resposta do agenteCRM

### 11.4 n8n (Medicao)

- Recebe handoff com `mensagem` e `numero`
- Continua processamento fora do backend principal

## 12) Endpoints internos

- `GET /health`
- `GET /webhook`
- `POST /webhook`
- `GET /debug/buffer/{numero}`

## 13) Variaveis de ambiente principais

### 13.1 Core

- `APP_HOST`, `APP_PORT`, `LOG_LEVEL`
- `WEBHOOK_VERIFY_TOKEN`

### 13.2 NocoDB

- `URL_NOCO`
- `TOKEN_NOCO`
- `NOCO_TABLE_ID`

### 13.3 Zapster

- `TOKEN_ZAPSTER`
- `INSTANCE_ID`
- `ZAPSTER_SEND_URL`
- `ZAPSTER_USER_AGENT`

### 13.4 Redis / Buffer

- `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB`
- `USER_REDIS`, `REDIS_PASSWORD`
- `REDIS_SSL`, `REDIS_KEY_PREFIX`
- `REDIS_CONNECT_TIMEOUT_SECONDS`, `REDIS_READ_TIMEOUT_SECONDS`
- `BUFFER_TEXT_WINDOW_SECONDS`, `BUFFER_AUDIO_WINDOW_SECONDS`
- `BUFFER_WORKER_POLL_SECONDS`, `BUFFER_LOCK_TTL_SECONDS`

### 13.5 Gemini

- `GEMINI_API_KEY`
- `GEMINI_TRANSCRIBE_MODEL`, `GEMINI_TRANSCRIBE_PROMPT`
- `GEMINI_AGENT_MODEL`
- `GEMINI_ROUTER_MODEL`, `ROUTER_USE_AI`
- `AGENT_ROUTER_SYSTEM_PROMPT`
- `AGENT_CRM_SYSTEM_PROMPT`, `AGENT_MEDICAO_SYSTEM_PROMPT`

### 13.6 n8n Medicao

- `N8N_MEDICAO_WEBHOOK_URL`
- `N8N_MEDICAO_TIMEOUT_SECONDS`

## 14) Operacao local

1. Iniciar API:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

2. Iniciar worker:

```bash
python -m app.buffer_worker
```

3. (Opcional) Expor URL publica com tunnel.

## 15) Decisao atual de memoria

- Router: sem memoria persistente (intencao pontual).
- Memoria relevante deve ficar no agenteCRM (proxima fase), para contexto operacional e historico de interacoes.

## 16) Proxima fase (CRM com MCP)

Direcao prevista:

- agenteCRM com ferramenta MCP para CRM Sempre Engenharia
- acoes iniciais: criar lead, mover card, criar/concluir tarefa, editar status
- validacoes no backend antes de executar a acao
- auditoria de chamadas de ferramenta (entrada, saida, erro)
