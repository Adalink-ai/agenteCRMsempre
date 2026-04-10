# Plano de Refino do Agente CRM

Este plano organiza o refino do agente CRM para melhorar conversacao, entendimento de linguagem natural e confiabilidade operacional sem perder governanca.

## Objetivo

- Deixar o agente mais natural e humano no WhatsApp.
- Melhorar troca de contexto entre intencoes sem travar o fluxo.
- Manter execucao segura de tools MCP com validacoes no backend.
- Evitar respostas de sucesso sem retorno real de ferramenta.

## Escopo atual do agente

- `create_company`
- `update_company`
- `create_project`
- `search_tasks`
- `complete_task`

## Fase 1 - Linguagem e UX (curta e direta)

1. Padronizar tom: profissional, amigavel e objetivo.
2. Uma pergunta por vez em fluxos de coleta.
3. Respostas de lista com formato curto e legivel.
4. Confirmacoes naturais (sim, confirmado, pode seguir, etc.).
5. Mensagens de erro amigaveis sem detalhes tecnicos internos.

## Fase 2 - Decisao por intencao (intent-first)

1. Toda mensagem passa por classificacao de intencao.
2. Se houver nova intencao forte, trocar de contexto sem prender o usuario.
3. Permitir retomada natural com comandos simples (ex: mostrar mais, cancelar).
4. Tratar referencias contextuais (ela, essa, aquela) com base na ultima lista valida.

## Fase 3 - Seguranca e governanca

1. Role `sales` na v1.
2. Escrita apenas em registros do proprio owner quando aplicavel.
3. Bloqueio de campos sensiveis (ex: owner_id) na camada de backend.
4. Confirmacao final obrigatoria para acoes de escrita.

## Fase 4 - Confiabilidade de tools MCP

1. Considerar sucesso apenas quando retorno for realmente valido.
2. Tratar `success=false` como falha de negocio/tecnica.
3. Logar chamada, payload reduzido, resultado e motivo de erro.
4. Respostas com fallback padrao em caso de indisponibilidade.

## Fase 5 - Observabilidade

1. Log de intencao detectada por mensagem.
2. Log de troca de contexto (`from -> to`).
3. Log de transicao de etapa dos fluxos multi-turno.
4. Log de tool call com status final.

## Criterios de aceite

1. Usuario muda de assunto no meio do fluxo e o agente acompanha naturalmente.
2. Acoes de escrita exigem confirmacao e nao alucinam sucesso.
3. Consultas respondem com lista objetiva e pagina de 5 itens.
4. Mensagens de erro sao claras e acionaveis.
