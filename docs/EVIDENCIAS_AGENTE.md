# Evidências — agente de sondagem (01/12/2026)

Commit de referência preservado: **045d7ec**. Homologação local adicional abaixo — **sem push**, **sem tornar o agente padrão**.

## Ambiente efetivo

| Item | Valor |
|---|---|
| Postgres operacional (prospecção) | `brida-prospeccao-pg`, volume `brida_prospeccao_pg`, `127.0.0.1:55434`, DB `carteira` |
| Postgres de teste (homologação) | `brida-prospeccao-pg-test`, volume `brida_prospeccao_pg_test`, `127.0.0.1:55435`, DB `prospeccao_test` / user `prospeccao_test` |
| gpv2 (intocado) | `brida_gpv2_db` em `127.0.0.1:55432` |
| Separação | instâncias Docker distintas; no servidor de teste **não existe** DB `carteira` |
| Proteção ops | scripts/testes abortam se `NAME∈{carteira}` ou `PORT∈{55434,55432}` |
| Migração 0022 | `CheckpointAgente` |
| Testes de lock | PostgreSQL real (`test_agente_pg_concorrencia`) — **não** SQLite |

## 1) Concorrência PostgreSQL (2 processos)

Comando: `manage.py test prospeccao.tests.test_agente_pg_concorrencia` com env apontando a `55435`.

| Prova | Resultado |
|---|---|
| Dois workers spawn | apenas um `ok=true` no lock (`SELECT FOR UPDATE` + `_lock`) |
| Worker interrompido | após TTL, substituto assume (`worker_id` no checkpoint) |
| 429 | `RetomadaFonte` criada; fica elegível quando `disponivel_em <= agora` |
| Resultado externo incerto | marcado `resultado_incerto` / cobrança `incerta` — **sem** garantia falsa de ausência de cobrança |
| Falha isolada | coberta em `test_agente_harness_retomada` (empresa 2 segue) |

Artefato: `prospeccao/agente/eval/homolog_out/concorrencia.json`.

## 2) Ciclo completo com IA real (fontes salvas)

Homologação em `prospeccao_test` (pesquisas 16–20). Sem SerpApi novo.

| Caso | IA? | Ações (resumo) | UsoIA | Custo | Persistência |
|---|---|---|---|---|---|
| cnpj_site | não (evidência basta) | `RECUPERAR_EVIDENCIAS` → … → `PENDENCIA` | — | 0 | propostas a partir de fonte salva |
| fantasia_diff | sim | `RECUPERAR_EVIDENCIAS` → `CONSULTAR_CNPJ`× → `PENDENCIA` | 34–37 | ~0,00086 | propostas + pendência |
| multi_empresa | sim | idem | 38–41 | ~0,00090 | propostas; assoc. de CNPJ de terceiro rejeitada na comparação |
| contato_compartilhado | sim | `RECUPERAR_EVIDENCIAS` → … | 42–45 | ~0,00084 | contato compartilhado na lista |
| sf_conhecido | não | `RECUPERAR_EVIDENCIAS` + id `revisto` | — | 0 | CNPJ + SF id na ficha |

**Ciclo demonstrado:** contexto (fontes salvas) → decisão (IA ou heurística) → ferramenta (`RECUPERAR_EVIDENCIAS` / `CONSULTAR_CNPJ`) → retorno interpretado → validação/guarda → `CheckpointAgente` + `DadoColetado` → ficha atualizada.

`RECUPERAR_EVIDENCIAS` = **reprocessamento de fontes salvas**, não descoberta Google nova.

Artefato: `prospeccao/agente/eval/homolog_out/ciclo_ia.json`.

## 3) Interrupção real + retomada

| Etapa | Evidência |
|---|---|
| Processo 1 | `HOMOLOG_PARAR_APOS_PASSO=1` → `RuntimeError HOMOLOG_INTERRUPT` após 1º passo persistido |
| Checkpoint | passos/consultas/`evidencias_recuperadas` em `CheckpointAgente` |
| Processo 2 | `retomada=true`; continua sem duplicar a recuperação já feita |
| Adaptador | `estado_grafo_de_checkpoint()` reconstitui `EstadoGrafo`; **não** é `PostgresSaver` |

Artefato: `prospeccao/agente/eval/homolog_out/retomada.json`.

## 4) Comparação clássico × agente (mesmo lote / fontes salvas)

Linha por empresa (DB de teste, conjuntos isolados por motor):

| Caso | Clássico | Agente | CNPJ proposto | Evidência assoc. | SF | Revisão fontes |
|---|---|---|---|---|---|---|
| cnpj_site | cadastral_pendente | cadastral_pendente | 11222333000181 | pendente (sem ficha Receita local) | NOVA | pendência |
| fantasia_diff | cadastral_pendente | cadastral_pendente | 22333444000155 | rejeitada (nome≠razão local) | NOVA | pendência |
| multi_empresa | cadastral_pendente | cadastral_pendente | 33444555000166 | rejeitada (terceiro) | NOVA | pendência |
| contato_compartilhado | cadastral_pendente | cadastral_pendente | — | — | — | pendência |
| sf_conhecido | revisto | revisto | (CNPJ da ficha) | pendente p/ cadastro local | CADASTRO_SEM_COMPRA | acerto |

Separação explícita: **candidato a CNPJ** ≠ **identidade associada** ≠ **situação cadastral** ≠ **correspondência Salesforce**. CNPJ candidato no SF **não** basta se o vínculo de identidade continuar provisório.

### Os 65 casos com município diferente

Denominador: **384** menções CNPJ×empresa (análise offline 18/20 consultas). Destas, **65** = `investigar` por município cadastral ≠ região da pesquisa. Município diferente, **isoladamente**, não confirma nem rejeita identidade.

Artefato: `prospeccao/agente/eval/homolog_out/comparacao_motores.json`.

## 5) Validação autenticada (navegador)

Servidor local `127.0.0.1:8765` no DB de teste; usuário `homolog`.

| Tela | Observado |
|---|---|
| Execução 15 | andamento/etapa UX; **Conhecidas no Salesforce (1)** separado |
| Lista `?fila=INVESTIGAR` | TESAUTO, Piqueno, Transvx, Metaltezza, BJ Diesel; telefone na lista |
| Ficha empresa 74 | `pagina_salva` / `proposta_agente_*` com fonte `ConsultaWeb#…:fonte_salva`; `pendencia_agente`; SF “não consta” |
| Correção | filtro `nd` compatível com Django 6 (`mark_safe`) |

Artefato: `prospeccao/agente/eval/homolog_out/ui.json`.

## 6) Qualidade comercial (pós-23c7a23)

### Esclarecimento dos 5 casos anteriores

| Caso | Clássico | Agente | Recuperado | Fonte | Veredicto real |
|---|---|---|---|---|---|
| cnpj_site | cadastral_pendente | cadastral_pendente | CNPJ candidato + tel | site salvo | **Pendência** (sem ficha Receita local) — não era erro de associação |
| fantasia_diff | cadastral_pendente | cadastral_pendente | CNPJ em proposta | página sobre | **Pendência** / evidência insuficiente p/ vínculo definitivo |
| multi_empresa | cadastral_pendente | cadastral_pendente | CNPJs de terceiros só como candidatos | guia multi | **Acerto** ao não vincular terceiro (assoc. rejeitada) |
| contato_compartilhado | cadastral_pendente | cadastral_pendente | telefone | anúncio | **Erro demonstrado**: `wa.me` virava só proposta, sem canal `whatsapp_explicito` |
| sf_conhecido | revisto | revisto | CNPJ + SF id | ficha | **Acerto** (conhecido separado) |

“Qualidade estável das associações ainda pendente” = **evidência insuficiente** para vínculo cadastral definitivo nos casos sintéticos (sem Receita local), **mais** a falha de WhatsApp acima — não uma lista de CNPJs associados ao dono errado.

### Correções

1. `propor_atualizacao`: WhatsApp com `validacao=link_explicito` → `CanalEmpresa` + `whatsapp_explicito` + `link_whatsapp_publicado` (sem marcar celular comum como WA).
2. `salvar_checkpoint`: worker antigo após takeover **não** sobrescreve o estado do novo.
3. Regressões: `test_agente_whatsapp`, `test_worker_antigo_nao_sobrescreve_apos_takeover`.

### Lote representativo (15 empresas, fontes salvas, PG 55435)

Denominadores (`qualidade_comercial.json`):

| Métrica | Valor |
|---|---|
| Empresas avaliadas | 15 |
| Com WhatsApp explícito nas fontes | 6 |
| WhatsApp recuperado OK (agente) | **6/6** |
| WhatsApp perdido | 0 |
| WhatsApp indevido (celular→WA) | 0 |
| Acertos agente | 14 |
| Erros agente | 0 |
| Pendências agente | 1 (`sf_candidato_provisorio` — CNPJ ambíguo de SF sem exclusão definitiva) |

Custo IA deste lote: **US$ 0** (heurística + fontes salvas). Tempos ~1–4 s/empresa (agente).

### SerpApi (piloto real)

Lido agora: Free Plan, `plan_searches_left=0`, `this_month_usage=250/250`, `extra_credits=0`.  
**Impedimento específico:** franquia incluída esgotada — piloto Google real **não** executado. Comparação com fontes salvas ≠ prova de melhoria de descoberta.

### UI

Ficha `empresas/234`: “WhatsApp publicado”, origem `ConsultaWeb#…:fonte_salva`, `link_whatsapp_publicado=https://wa.me/…`, verificação “whatsapp=não presumido (só link publicado)”.

## Recomendação de padrão

**Não** tornar o agente padrão nesta etapa.

Próximo passo operacional: quando houver franquia SerpApi incluída > 0, rodar o piloto real pelo botão (código congelado) e comparar descoberta clássico×agente com o mesmo objetivo.

## Pendências exatas

1. Descoberta real pelo Google — franquia SerpApi = 0 agora
2. Publicação VPS — não feita
3. Agente como default — não ativado
