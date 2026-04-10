# Governanca e Identidade do Agente CRM

Este documento define o desenho funcional para identificar o vendedor pelo WhatsApp, aplicar governanca de acesso e executar acoes no CRM com seguranca.

## 1) Objetivo

Garantir que o agente CRM:

- identifique corretamente quem esta falando;
- respeite regras de permissao (visualizar x editar);
- execute acoes com rastreabilidade;
- trate erros de forma amigavel para o usuario.

## 2) Problema atual

- O webhook recebe somente `numero` do usuario.
- Nem todos os usuarios possuem numero previamente mapeado.
- Acoes no CRM nao podem depender apenas de interpretacao do LLM.

## 3) Principios de seguranca

- Separar `identidade` de `autorizacao`.
- LLM sugere; backend valida e autoriza.
- Operacoes de escrita exigem checagem de ownership/regra.
- Erro tecnico nao deve ser exibido cru para o usuario.

## 4) Fontes de identidade (cascata)

Resolver identidade em ordem (estado atual):

1. NocoDB por `numero` (fonte principal)
2. Supabase (fallback futuro)
3. MCP CRM para consulta de identidade (opcional/futuro)

Se nenhuma fonte identificar com confianca, usuario fica sem autorizacao de escrita.

### Estado atual adotado

- Identidade vem do NocoDB: `nome`, `id_user` (ou fallback de coluna compativel) e `role`.
- Role permitido na v1: `sales`.

## 5) Contrato do Identity Resolver

Entrada:

```json
{
  "numero": "5511933851277",
  "canal": "whatsapp",
  "instance_id": "956rzrkpwdfx64nfw0vef"
}
```

Saida:

```json
{
  "found": true,
  "confidence": 0.98,
  "source": "mcp_get",
  "user": {
    "user_id": "usr_123",
    "nome": "Joao Silva",
    "email": "joao@empresa.com",
    "papel": "vendedor",
    "time_id": "time_sp"
  },
  "restrictions": {
    "can_view_all": true,
    "can_edit_only_own": true
  }
}
```

## 6) Politica de governanca

Regras iniciais:

- vendedor: pode consultar outros registros conforme regra comercial;
- vendedor: pode editar apenas registros proprios;
- gestor/diretor: politicas definidas por perfil (a detalhar depois).

Funcao de politica (backend):

- `can_read(user, resource)`
- `can_write(user, resource, action)`

Sem `can_write`, a tool nao e executada.

## 7) Ferramentas CRM (MCP)

Ferramentas previstas para fase inicial:

- `create_lead`
- `move_pipeline_card`
- `create_task`
- `complete_task`
- `update_status`

Execucao padrao:

1. agente interpreta intencao;
2. backend monta chamada de ferramenta;
3. backend valida governanca;
4. backend executa MCP;
5. backend registra auditoria;
6. backend responde usuario.

## 8) Tratamento de erros

Classes de erro:

- identidade nao encontrada;
- permissao insuficiente;
- validacao de parametros;
- falha de integracao (MCP/CRM);
- erro temporario.

Resposta ao usuario (amigavel):

- exemplo identidade: `Nao consegui validar seu usuario no CRM. Me informe seu email corporativo.`
- exemplo permissao: `Voce nao tem permissao para editar este registro.`
- exemplo temporario: `Tive uma instabilidade ao acessar o CRM. Tente novamente em instantes.`

Logs tecnicos:

- `trace_id`
- `numero`
- `resolved_user_id`
- `action`
- `resource_id`
- `policy_result`
- `mcp_status`
- `error_class`

## 9) Fluxo recomendado (texto)

1. mensagem chega consolidada pelo buffer;
2. resolver identidade por `numero`;
3. se `found=false`, entrar fluxo de validacao/onboarding;
4. se `found=true`, processar intencao;
5. para acao de escrita, validar governanca;
6. executar ferramenta MCP;
7. retornar resposta e auditar.

## 10) Dados recomendados (persistencia)

Tabela de vinculo sugerida (`whatsapp_identities`):

- `numero` (chave)
- `user_id`
- `email`
- `nome`
- `status` (`active|pending_validation|blocked`)
- `updated_at`

Tabela de auditoria sugerida (`crm_tool_audit`):

- `trace_id`
- `numero`
- `user_id`
- `tool_name`
- `request_payload`
- `response_payload`
- `success`
- `created_at`

## 11) Rollout por fases

Fase 1 (MVP seguro):

- identificar usuario;
- liberar apenas 2-3 acoes de baixo risco;
- bloquear escrita sem identidade confiavel.

Fase 2:

- ampliar cobertura de tools;
- adicionar validacoes por entidade (lead/card/tarefa).

Fase 3:

- calibrar prompts e politica por perfil;
- dashboards de auditoria e alertas.

## 12) Decisoes atuais

- Router permanece sem memoria persistente.
- Memoria operacional deve focar no agente CRM.
- Update de estado critico (ex.: `agenteAtual`) continua no backend, nao no LLM puro.
