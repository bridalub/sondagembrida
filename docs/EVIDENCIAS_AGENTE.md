# Evidências — agente de sondagem (01/12/2026)

## Ambiente efetivo

| Item | Valor |
|---|---|
| Postgres prospecção | container `brida-prospeccao-pg`, volume `brida_prospeccao_pg`, host `127.0.0.1:55434` |
| gpv2 (intocado) | `brida_gpv2_db` em `127.0.0.1:55432` |
| Host Django (runserver/manage) | `POSTGRES_HOST=127.0.0.1` `POSTGRES_PORT=55434` |
| Compose (VPS/containers) | `POSTGRES_HOST=db` `POSTGRES_PORT=5432` na rede `interna` |
| Migração 0022 | presente em `django_migrations` + tabela `prospeccao_checkpointagente` |
| Testes | sempre `DB_ENGINE=sqlite` (nunca a base operacional) |

## LangGraph / langchain-core

| Etapa | Onde |
|---|---|
| Grafo construído | `planejamento.construir_grafo_plano`, `investigacao` StateGraph |
| Grafo executado | `.invoke(...)` / `app.invoke(inicial)` |
| Chamada real ao modelo | `ia.AnalisadorOpenAI._gerar` via `descoberta_google._ia` / `orcamento.executar_ia` |
| Ferramentas | `KitFerramentas` + `langchain_uso.ferramentas_langchain` (`StructuredTool`) |
| Validação estruturada | `json_schema` estrito do provedor + `validar_sintese` determinística |
| Decisão → ação → contexto | nós `decidir` → `executar` → (loop) `avaliar`; checkpoint em `CheckpointAgente` |

**langchain-core efetivo:** `StructuredTool` + schemas Pydantic. Sem metapacote `langchain`, sem LangSmith, sem ChatOpenAI.

**Checkpoint:** adaptador próprio (`CheckpointAgente`). Não é `PostgresSaver`/`MemorySaver` do LangGraph.

### Chamada real de IA (evidência)

- `UsoIA` id **179**, modelo `gpt-6-luna`
- custo estimado **US$ 0,000029** (116 in / 34 out)
- resposta: `proxima_acao=PENDENCIA`, motivo “Falta o CNPJ…”
- comando: `python -m prospeccao.agente.eval.demo_langgraph_ia --chamar --teto-usd 0.02`

## 18 consultas com CNPJ no texto (pesquisa 4, primeiras 20)

| Métrica | Valor |
|---|---|
| Consultas avaliadas | 20 |
| Consultas com CNPJ no texto | **18** |
| Menções CNPJ×empresa | 384 |
| Empresas candidatas distintas | 141 |

**18 ≠ 141 ≠ 384** — quantidade de consultas com CNPJ não é quantidade de empresas identificadas.

Resumo de associação (heurística offline + Receita local + SF local):

| Decisão | Menções |
|---|---|
| pendente (sem ficha local) | 183 |
| aceita_provisoria | 74 |
| investigar (município diverge) | 65 |
| candidato_explicito | 51 |
| rejeitada | 11 |

Exemplos revisados:

| Empresa candidata | CNPJ | Associação | Situação | Salesforce | Motivo |
|---|---|---|---|---|---|
| TESAUTO - COMERCIO DE PECAS… | 71621452000139 | aceita_provisoria | ATIVA | CADASTRO_SEM_COMPRA | nome ↔ razão + CNPJ válido |
| Síntese do Google (AI Overview) | 71621452000139 | candidato_explicito | ATIVA | CADASTRO_SEM_COMPRA | citação explícita; **não** cadastro validado |
| AUTO PECAS DOMINIO LTDA | 56027113000640 | investigar | ATIVA | NOVA | município cadastral SP ≠ Ribeirão Pires |
| RELAÇÃO DE ENDEREÇOS… | 18033552000161 | rejeitada | ATIVA | — | trecho multi-empresa / atribuição fraca |

Associações evitadas: CNPJ só porque aparece na mesma resposta; AI Overview como confirmação cadastral; município divergente sem investigação.

## Comparação clássico × agente (fontes isoladas / sqlite)

Casos determinísticos (extração + regras): CNPJ rodapé, WhatsApp link, e-mail contador, multi-empresa.

- Contatos de terceiro / multi-empresa: **não** `aceita_provisoria` só por coocorrência
- WhatsApp só com link explícito
- E-mail de contador permanece identificado (não some)

**Limitação:** isso mede interpretação/associação sobre evidências salvas, **não** melhora de descoberta Google nova (franquia SerpApi = 0).

## Retomada e isolamento (sqlite)

Testes em `test_agente_harness_retomada`:

- checkpoint salva/retoma sem duplicar telefone/empresa
- lock impede segundo worker
- falha isolada → `PENDENCIA`; segunda empresa segue
- 429 → `retomada.agendar`
- confirma ausência de `PostgresSaver`

## Interface / Buscar sem franquia

Com `PROSPECCAO_MOTOR_PESQUISA=agente` e SerpApi searches_left=0:

- **impedimento** específico (não inicia; não gasta OpenAI sozinho)
- clássico mantém aviso de fallback OpenAI (comportamento pré-existente)
- opt-in: `PROSPECCAO_AGENTE_PERMITIR_FALLBACK_OPENAI=1`

## Próxima pesquisa real (quando houver franquia)

| Item | Proposta |
|---|---|
| Distribuição | 4 buscas clássico + 4 agente (mesmo objetivo) **ou** duas execuções sequenciais espelhadas |
| Região/atividades/meta | idênticas |
| Cache | registrar `search_metadata.status=Cached` vs nova |
| Orçamento máx. | residual do teto global (~US$ 0,85) + franquia incluída disponível |
| Parada | meta leads / franquia 0 / teto / 2 rodadas sem avanço |
| Código | congelado na tag/commit da medição |

8 buscas = teste de funcionamento, **não** prova ampla de superioridade.

## Pendências exatas

1. Comparação A/B de **descoberta nova** (SerpApi sem saldo agora)
2. Postgres local em 55434 — reconciliar porta na documentação da equipe; VPS Compose usa `db:5432`
3. Avaliação humana das 74 “aceita_provisoria” (amostra) antes de promover motor agente
4. Publicação VPS **não** feita nesta etapa
