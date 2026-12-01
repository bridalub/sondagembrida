# Agente de pesquisa e identificação — Sondagem BRIDA

## Diagnóstico (código real)

| Item | Valor |
|---|---|
| Diretório | `Buscar_Clientes` |
| Branch / commit | `main` — ver `git log -1` |
| App | Django (`carteira`, `prospeccao`, `receita`) + PostgreSQL |
| Serviços | `web` (Gunicorn), `worker` (`prospeccao_worker`), `agendador` (sync SF) |
| Botão Buscar | `pesquisa_detalhe` → `views.executar_pesquisa` → `fila` → `pipeline.executar` → `selecao.selecionar` → descoberta |
| Motor clássico | `prospeccao/services/descoberta_google.py` |
| Motor agente | `prospeccao/agente/` (ativado por env) |
| Busca | SerpApi (`google_maps` local; `google` orgânico; AI Overview opcional) |
| IA | OpenAI `gpt-6-luna` via `prospeccao.services.ia` |
| Carteira | `cruzamento.tentar_atualizar_carteira` no início (janela ~70 min) |

## Arquitetura

```
Buscar → fila/worker → pipeline → selecao
                              ├─ motor=classico → descoberta_google.descobrir
                              └─ motor=agente   → agente.motor.descobrir
                                        ├─ planejamento (LangGraph)
                                        ├─ laço clássico (franquia, processar_item)
                                        └─ investigacao (LangGraph) + CheckpointAgente
```

`CheckpointAgente` é adaptador próprio (não `PostgresSaver` do LangGraph). Cadastro comercial permanece no PostgreSQL de negócio.

Evidências desta rodada: [EVIDENCIAS_AGENTE.md](EVIDENCIAS_AGENTE.md).

## Host vs Docker

| Contexto | POSTGRES_HOST | POSTGRES_PORT |
|---|---|---|
| `manage.py` / runserver no Windows | `127.0.0.1` | `55434` (`brida-prospeccao-pg`) |
| Compose `web`/`worker` | `db` | `5432` (rede interna) |

Não usar a porta do `brida_gpv2_db` (55432).

## Ativar / desativar

```env
PROSPECCAO_MOTOR_PESQUISA=agente
# PROSPECCAO_MOTOR_PESQUISA=classico
# Com agente + SerpApi=0, Buscar bloqueia salvo:
# PROSPECCAO_AGENTE_PERMITIR_FALLBACK_OPENAI=1
```

Reinicie web/worker. Cada execução congela o motor em `progresso.motor`.

## Publicação / reversão (não executar nesta etapa)

1. `pip install -r requirements.txt`
2. `python manage.py migrate prospeccao`
3. Flag no `.env` deste projeto
4. Restart só `sondagem-brida-web` / `sondagem-brida-worker` (ou systemd `brida-*`)
5. Reversão: `classico` + restart
6. Não alterar `brida_gpv2_*`

## Testes sem gasto

```powershell
$env:DB_ENGINE='sqlite'
python manage.py test prospeccao.tests.test_agente prospeccao.tests.test_agente_harness_retomada
```

## Pesquisa real (quando houver franquia)

1. Baseline clássico + espelho agente (mesma região/frentes/meta)
2. Distribuir buscas; registrar cache SerpApi
3. Orçamento: residual do teto global + franquia incluída lida na hora
4. Código congelado; 8 buscas = smoke, não prova ampla
