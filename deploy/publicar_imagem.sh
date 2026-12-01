#!/usr/bin/env bash
# Publica SONDAGEM-BRIDA somente (web + worker + agendador na MESMA IMAGE_TAG).
# Uso (na VPS, como root ou deploy), a partir de /opt/apps/sondagem-brida:
#   bash deploy/publicar_imagem.sh <commit_sha_curto>
# Para no primeiro erro. Preserva imagem anterior (tag) e faz backup do .env.
set -euo pipefail
BASE=/opt/apps/sondagem-brida
cd "$BASE"
COMMIT="${1:?informe o commit curto (ex.: a1b2c3d)}"
COMPOSE=(docker compose -p sondagem-brida -f "$BASE/deploy/compose.yaml" --env-file "$BASE/.env")
CARIMBO=$(date +%Y%m%d_%H%M%S)

falha() { echo "ERRO: $*" >&2; exit 1; }

echo "== 0. Pré-checagens"
[[ -f "$BASE/.env" ]] || falha ".env ausente"
command -v git >/dev/null || falha "git ausente"
command -v docker >/dev/null || falha "docker ausente"
HEAD=$(git rev-parse --short HEAD)
[[ "$HEAD" == "$COMMIT" || "$(git rev-parse HEAD)" == "$(git rev-parse "$COMMIT" 2>/dev/null || true)" ]] \
  || falha "HEAD ($HEAD) != commit pedido ($COMMIT). Faça git fetch/checkout/pull antes."

echo "== 1. Backup .env e anotar imagens atuais"
cp -p "$BASE/.env" "$BASE/.env.bak_pub_$CARIMBO"
docker images "sondagem-brida" --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.CreatedSince}}' | tee "$BASE/imagens_antes_$CARIMBO.txt" || true
PREV_WEB=$(docker inspect -f '{{.Config.Image}}' sondagem-brida-web 2>/dev/null || echo "(ausente)")
PREV_WK=$(docker inspect -f '{{.Config.Image}}' sondagem-brida-worker 2>/dev/null || echo "(ausente)")
PREV_AG=$(docker inspect -f '{{.Config.Image}}' sondagem-brida-agendador 2>/dev/null || echo "(ausente)")
echo "web=$PREV_WEB worker=$PREV_WK agendador=$PREV_AG" | tee "$BASE/containers_antes_$CARIMBO.txt"

echo "== 2. Tarefas em andamento (não interromper silenciosamente)"
# Conta EXECUTANDO no banco do compose
ATIVOS=$("${COMPOSE[@]}" exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT count(*) FROM prospeccao_execucao WHERE status IN ('\''EXECUTANDO'\'','\''PENDENTE'\'')"') || ATIVOS="?"
echo "execucoes_ativas=$ATIVOS"
if [[ "$ATIVOS" != "0" && "$ATIVOS" != "?" ]]; then
  echo "Há $ATIVOS execução(ões) PENDENTE/EXECUTANDO. Worker será recriado só após drain ou confirmação."
  echo "Aguardando até 120s que EXECUTANDO chegue a 0 (PENDENTE pode permanecer na fila)…"
  for _ in $(seq 1 24); do
    EX=$(${COMPOSE[@]} exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT count(*) FROM prospeccao_execucao WHERE status='\''EXECUTANDO'\''"' || echo "?")
    echo "  EXECUTANDO=$EX"
    [[ "$EX" == "0" ]] && break
    sleep 5
  done
  EX=$(${COMPOSE[@]} exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT count(*) FROM prospeccao_execucao WHERE status='\''EXECUTANDO'\''"' || echo "?")
  [[ "$EX" == "0" ]] || falha "Ainda há EXECUTANDO=$EX — abortando para não interromper busca. Tente de novo depois."
fi

echo "== 3. Definir IMAGE_TAG=$COMMIT no .env"
grep -q '^IMAGE_TAG=' "$BASE/.env" || echo "IMAGE_TAG=$COMMIT" >> "$BASE/.env"
sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=$COMMIT/" "$BASE/.env"
# motor clássico padrão: remove agente se alguém deixou ligado
sed -i '/^PROSPECCAO_MOTOR_PESQUISA=/d' "$BASE/.env" || true
grep -q '^PROSPECCAO_BUSCA_PROVEDOR=' "$BASE/.env" || echo "PROSPECCAO_BUSCA_PROVEDOR=google" >> "$BASE/.env"
grep -q '^PROSPECCAO_SYNC_PRAZO_S=' "$BASE/.env" || echo "PROSPECCAO_SYNC_PRAZO_S=90" >> "$BASE/.env"

echo "== 4. Build da imagem sondagem-brida:$COMMIT (somente este projeto)"
"${COMPOSE[@]}" build web
# comprova que a imagem existe e o código bate com o commit (tag sozinha não basta)
IMG_ID=$(docker images -q "sondagem-brida:$COMMIT" | head -n1)
[[ -n "$IMG_ID" ]] || falha "imagem sondagem-brida:$COMMIT não foi criada"
echo "imagem_id=$IMG_ID"
# sem .git na imagem: confere presença do prazo SF + assinatura do arquivo
docker run --rm "sondagem-brida:$COMMIT" python -c "
from prospeccao.services import cruzamento as c
import inspect
assert hasattr(c, '_prazo_sync_s'), 'sem _prazo_sync_s'
src = inspect.getsource(c.tentar_atualizar_carteira)
assert 'FuturesTimeout' in src and 'wait=False' in src, 'prazo SF incompleto'
print('ok_sync_prazo', c._prazo_sync_s(), 'commit_tag', '$COMMIT')
" || falha "imagem $COMMIT não contém correção SF (prazo + wait=False)"

echo "== 5. Subir web + worker + agendador com a MESMA tag"
"${COMPOSE[@]}" up -d db
"${COMPOSE[@]}" up -d web
"${COMPOSE[@]}" --profile automacao up -d worker agendador

echo "== 6. Conferir imagens e comandos efetivos"
for c in sondagem-brida-web sondagem-brida-worker sondagem-brida-agendador; do
  img=$(docker inspect -f '{{.Config.Image}}' "$c")
  cmd=$(docker inspect -f '{{json .Config.Cmd}}' "$c")
  echo "$c image=$img cmd=$cmd"
  echo "$img" | grep -q ":$COMMIT" || falha "$c não está em :$COMMIT (está $img)"
done

echo "== 7. Health web"
for _ in $(seq 1 30); do
  st=$(docker inspect -f '{{.State.Health.Status}}' sondagem-brida-web 2>/dev/null || echo starting)
  [[ "$st" == "healthy" ]] && break
  sleep 3
done
[[ "$(docker inspect -f '{{.State.Health.Status}}' sondagem-brida-web)" == "healthy" ]] \
  || falha "web não healthy"

echo "== OK publicação $COMMIT"
echo "anteriores: web=$PREV_WEB worker=$PREV_WK agendador=$PREV_AG"
echo "backup_env=.env.bak_pub_$CARIMBO"
