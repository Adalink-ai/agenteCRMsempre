# MCP CRM - Guia de Uso das Tools

Este guia documenta como chamar as tools MCP do CRM, com foco inicial em `list_users`.

Modo de orquestracao atual no agente:

- LLM-first: o modelo decide quando responder ou chamar tool.
- Backend valida governanca, normaliza argumentos e executa.
- Acoes de escrita podem exigir confirmacao final (pending tool) antes de executar.

## 1) Endpoint MCP

- URL (Streamable HTTP): `https://sempre-crm.vercel.app/api/mcp/mcp`
- Sem autenticacao (estado atual)

## 2) Ordem de chamada (protocolo)

Para sessao MCP via JSON-RPC:

1. `initialize`
2. `notifications/initialized`
3. `tools/list` (opcional, mas recomendado para descoberta)
4. `tools/call`

Observacao:
- O servidor pode retornar vazio em `notifications/initialized`; isso e esperado.

## 3) Script de teste local

Arquivo:

- `scripts/test_mcp_http.py`

Listar tools:

```bash
python scripts/test_mcp_http.py --url "$CRM_MCP_URL"
```

Chamar uma tool (modo rapido, sem `tools/list`):

```bash
python scripts/test_mcp_http.py --url "$CRM_MCP_URL" --tool list_users --args '{}' --skip-tools-list
```

## 4) Tool `list_users`

Descricao:

- Lista usuarios do sistema com filtros opcionais.

Parametros suportados:

- `name` (string): filtro por nome (busca parcial)
- `role` (string): ex. `admin`, `sales`, `assistant_adm`, `assistant`
- `status` (string): `ativo` ou `inativo` (default no backend tende a `ativo`)

### 4.1 Exemplo sem filtro

```bash
python scripts/test_mcp_http.py --url "$CRM_MCP_URL" --tool list_users --args '{}' --skip-tools-list
```

Resultado esperado:

- Lista de usuarios com campos como:
  - `id`
  - `name`
  - `email`
  - `role`
  - `status`
  - `phone`

### 4.2 Exemplo por perfil

```bash
python scripts/test_mcp_http.py --url "$CRM_MCP_URL" --tool list_users --args '{"role":"sales"}' --skip-tools-list
```

Resultado observado:

- Retornou apenas usuarios com `role = sales`.

### 4.3 Exemplo por nome

```bash
python scripts/test_mcp_http.py --url "$CRM_MCP_URL" --tool list_users --args '{"name":"Alan"}' --skip-tools-list
```

Resultado observado:

- Retornou usuarios com nome contendo `Alan`.

### 4.4 Exemplo por status

```bash
python scripts/test_mcp_http.py --url "$CRM_MCP_URL" --tool list_users --args '{"status":"inativo"}' --skip-tools-list
```

Resultado observado:

- No ambiente atual, retornou `[]` (sem usuarios inativos no momento).

## 5) Parse da resposta

Padrao comum da resposta de `tools/call`:

```json
{
  "result": {
    "content": [
      {
        "type": "text",
        "text": "[...]"
      }
    ]
  }
}
```

Importante:

- O JSON de negocio normalmente vem como string em `result.content[0].text`.
- O cliente deve fazer `json.loads` desse campo para obter objetos.

## 6) Validacoes recomendadas no agente CRM

Antes de usar `list_users` para governanca:

- normalizar telefone para apenas digitos;
- comparar `phone` com numero WhatsApp em formatos equivalentes;
- se nao encontrar por `phone`, usar fallback por `email`/base interna;
- nao assumir unicidade sem validar duplicidades.

## 7) Proximo passo sugerido

Depois de `list_users`, testar em sequencia:

1. `search_companies`
2. `search_opportunities`
3. `create_task` (acao de escrita com governanca)

## 8) Fluxo de edicao de empresa (update_company)

Fluxo recomendado implementado no agente CRM:

1. localizar empresa por nome com `search_companies`
2. validar ownership (`owner_id` da empresa == `DadosInput.id_user` para role `sales`)
3. quando houver mais de uma empresa, pedir escolha por indice
4. coletar campos para atualizacao (`name`, `type`, `phone`, `email`, `city`, `state`, `sector`, `cnpj`)
5. mostrar resumo e pedir confirmacao final
6. chamar `update_company`

Observacoes de governanca:

- `sales` nao pode alterar `owner_id` (bloqueado no backend)
- sem retorno real de tool, nao responder sucesso de atualizacao

## 9) Fluxo de criacao de projeto (create_project)

Regras praticas implementadas:

1. localizar empresa por nome com `search_companies`
2. validar ownership para role `sales` (empresa deve ser do proprio `id_user`)
3. coletar obrigatorios:
   - `title`
   - `company_id`
   - `start_date`
   - `end_date`
4. coletar `scope` (obrigatorio no fluxo do agente) com opcoes:
   - `D&B - Arquitetura`
   - `Turn Key`
   - `Construcao`
   - `Predial`
   - `Decommissioning`
   - `Projeto`
5. coletar opcionais (`budget`, `description`)
6. confirmar resumo final e chamar `create_project`

Observacao de data:

- Usuario informa em `dd/mm/aaaa`
- Backend converte para `YYYY-MM-DD` ao chamar MCP

## 10) Fluxo de consulta de tarefas (search_tasks)

Implementacao atual no agente CRM:

- Intencao: frases como "minhas tarefas", "tarefas pendentes", "tarefas de hoje"
- Default aplicado:
  - `status=pendente`
  - `limit=5`
  - `offset=0`
- Filtro de ownership:
  - usa `owner_name` do usuario autenticado
  - aplica filtro defensivo no backend para garantir apenas tarefas do proprio owner
- Paginacao simples:
- usuario pode pedir "mostrar mais"
- backend reaproveita ultimo filtro e aumenta `offset`

## 11) Fluxo de conclusao de tarefa (complete_task)

Implementacao atual no agente CRM:

1. detectar intencao de concluir/finalizar tarefa
2. listar tarefas pendentes do proprio usuario (pagina de 5)
3. usuario escolhe pelo numero da lista ou informa o nome da tarefa
4. agente pede confirmacao final (`sim`/`nao`)
5. backend chama `complete_task` com `task_id`

Comportamento conversacional:

- aceita linguagem natural como "pode colocar como concluido ela"
- se houver apenas uma tarefa candidata, o agente ja leva para confirmacao

Regras:

- role `sales` conclui apenas tarefas do proprio owner
- sem retorno real da tool, nao responder sucesso

Observacao operacional (ambiente atual):

- Mesmo com `task_id` valido, o MCP pode retornar erro externo `invalid input syntax for type uuid: "mcp-agent"`.
- Nesse caso, o backend responde com mensagem amigavel de instabilidade conhecida e nao afirma conclusao da tarefa.

Mantendo o mesmo padrao: descoberta de schema, exemplo de chamada, validacoes e erros esperados.
