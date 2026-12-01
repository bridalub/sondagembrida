"""
Cruzamento com a carteira (dados do Salesforce sincronizados) e conferência direta (somente leitura).

Situações (existir no Salesforce NÃO é o mesmo que ter comprado):
  CLIENTE_CARTEIRA     conta BRIDA com compra (NF no período ou data de última compra no cadastro)
  CADASTRO_SEM_COMPRA  conta BRIDA sem nenhuma evidência de compra
  LEAD_CONHECIDO       CNPJ presente nos leads BRIDA
  NOVA_EXTERNA         CNPJ verificado que não consta na carteira nem nos leads BRIDA
  IDENTIFICACAO_PENDENTE  candidato sem CNPJ
  BLOQUEADA            conta Bloqueada no Protheus/Salesforce
  NAO_CONTATAR         marcada como não contatar
"""
import threading
from datetime import timedelta

from django.db import models
from django.utils import timezone

from carteira.models import ConfiguracaoAnalise, Empresa, Importacao, LeadSalesforce, SituacaoCompra


class Situacao(models.TextChoices):
    CLIENTE_CARTEIRA = "CLIENTE_CARTEIRA", "Cliente da carteira"
    CADASTRO_SEM_COMPRA = "CADASTRO_SEM_COMPRA", "Cadastro no Salesforce sem compra comprovada"
    LEAD_CONHECIDO = "LEAD_CONHECIDO", "Lead conhecido (Salesforce BRIDA)"
    NOVA_EXTERNA = "NOVA_EXTERNA", "Nova oportunidade externa"
    IDENTIFICACAO_PENDENTE = "IDENTIFICACAO_PENDENTE", "Identificação pendente"
    BLOQUEADA = "BLOQUEADA", "Conta bloqueada (Protheus/Salesforce)"
    NAO_CONTATAR = "NAO_CONTATAR", "Não contatar"


def cache_cruzamento():
    """Carteira e leads locais, uma vez por execução. A comparação é por CNPJ normalizado."""
    leads = {l.cnpj: l for l in LeadSalesforce.objects.exclude(cnpj__isnull=True).exclude(cnpj="")}
    raizes = {}
    for nome, cnpj in (Empresa.objects.filter(salesforce_id__isnull=False).exclude(cnpj__isnull=True)
                       .exclude(cnpj="").values_list("nome", "cnpj")):
        raizes.setdefault(cnpj[:8], [])
        if len(raizes[cnpj[:8]]) < 4:
            raizes[cnpj[:8]].append(nome)
    return {"leads": leads, "raizes": raizes}


def situacao_empresa(empresa, cache=None):
    """(situacao, detalhe, alertas). cache evita uma consulta por empresa."""
    alertas = []
    if empresa.cnpj:
        if cache is not None:
            mesma_raiz = [n for n in cache.get("raizes", {}).get(empresa.cnpj[:8], []) if n != empresa.nome][:3]
        else:
            mesma_raiz = (Empresa.objects.filter(cnpj__startswith=empresa.cnpj[:8], salesforce_id__isnull=False)
                          .exclude(pk=empresa.pk).values_list("nome", flat=True)[:3])
        if mesma_raiz:
            alertas.append("Mesma raiz de CNPJ (grupo/matriz) já está na carteira: " + ", ".join(mesma_raiz))
    if empresa.nao_contatar:
        return Situacao.NAO_CONTATAR, f"Marcada como não contatar: {empresa.nao_contatar_motivo}", alertas
    if empresa.bloqueada_origem:
        return Situacao.BLOQUEADA, "Conta com situação 'Bloqueado' no Protheus/Salesforce", alertas
    if empresa.salesforce_id:
        ind = getattr(empresa, "indicador", None)
        if ind and ind.situacao == SituacaoCompra.COMPROU:
            return (Situacao.CLIENTE_CARTEIRA,
                    f"Compra comprovada por NF ({ind.qtd_compras} nota(s), última {ind.ultima_compra:%d/%m/%Y})", alertas)
        if empresa.ultima_compra_cadastro:
            return (Situacao.CLIENTE_CARTEIRA,
                    f"Última compra no cadastro em {empresa.ultima_compra_cadastro:%d/%m/%Y} (evidência secundária)", alertas)
        return Situacao.CADASTRO_SEM_COMPRA, f"Conta {empresa.salesforce_id} sem compra encontrada", alertas
    if empresa.cnpj:
        if cache is not None:
            lead = cache.get("leads", {}).get(empresa.cnpj)
        else:
            lead = LeadSalesforce.objects.filter(cnpj=empresa.cnpj).first()
        if lead:
            return Situacao.LEAD_CONHECIDO, f"Lead BRIDA {lead.salesforce_id} ({lead.status})", alertas
        return Situacao.NOVA_EXTERNA, "CNPJ não encontrado na carteira nem nos leads BRIDA sincronizados", alertas
    return Situacao.IDENTIFICACAO_PENDENTE, "Sem CNPJ confirmado", alertas


def ultima_sincronizacao_clientes():
    imp = (Importacao.objects.filter(tipo=Importacao.Tipo.CLIENTES, status=Importacao.Status.SUCESSO)
           .order_by("-finalizado_em").first())
    return imp.finalizado_em if imp else None


def cruzamento_atual():
    """(atual: bool, quando: datetime|None, validade_horas). atual é a janela fresca; quando basta para cruzar."""
    horas = ConfiguracaoAnalise.obter().horas_validade_cruzamento
    quando = ultima_sincronizacao_clientes()
    return bool(quando and timezone.now() - quando <= timedelta(hours=horas)), quando, horas


TIMEOUT_AUTENTICACAO_S = 20
TIMEOUT_LEITURA_S = 120
TENTATIVAS_AUTENTICACAO = 2
# Prazo máximo da tentativa inteira (auth + queries + retentativas + import).
# Ao estourar, a busca segue com a última carteira íntegra — não exige login SF ok.
PRAZO_SYNC_PADRAO_S = 90

# Geração + slot: wait=False no prazo NÃO cancela a thread; sem isso a importação
# tardia ainda pode gravar (e uma segunda sync pode se sobrepor). Antes de qualquer
# escrita, a thread confere se a geração ainda é a vigente.
_sync_geracao = 0
_sync_geracao_lock = threading.Lock()
_sync_slot = threading.Lock()


def _sync_geracao_atual():
    with _sync_geracao_lock:
        return _sync_geracao


def _sync_viva(geracao):
    return geracao is None or geracao == _sync_geracao_atual()


def reconciliar_selecoes():
    """Move para conhecidos quem passou a constar na carteira, sem apagar o histórico da seleção."""
    from prospeccao.models import SelecaoPesquisa
    n = 0
    qs = (SelecaoPesquisa.objects.filter(empresa__salesforce_id__isnull=False)
          .exclude(fila__in=[SelecaoPesquisa.Fila.CONHECIDA, SelecaoPesquisa.Fila.NAO_CONTATAR])
          .select_related("empresa"))
    for sel in qs.iterator():
        mot = list(sel.fila_motivos or [])
        nota = f"Reconciliado com a carteira local: conta {sel.empresa.salesforce_id}."
        if nota not in mot:
            mot.append(nota)
        sel.fila = SelecaoPesquisa.Fila.CONHECIDA
        sel.fila_motivos = mot
        sel.save(update_fields=["fila", "fila_motivos", "atualizada_em"])
        n += 1
    return n


def _aviso_base_local():
    _atual, quando, _horas = cruzamento_atual()
    n = Empresa.objects.filter(salesforce_id__isnull=False).count()
    if quando:
        return False, (f"Usando a carteira sincronizada em {timezone.localtime(quando).strftime('%d/%m/%Y %H:%M')} "
                       f"({n} contas).")
    if n:
        return False, (f"Usando {n} contas Salesforce já gravadas. A carga ainda não foi encerrada; "
                       "conta ainda não carregada não será tratada como ausência confirmada.")
    return False, ("Cruzamento pendente: não há carteira local utilizável. "
                   "Estes resultados não estão confirmados como novos.")


def _prazo_sync_s():
    import os
    bruto = os.getenv("PROSPECCAO_SYNC_PRAZO_S")
    try:
        if bruto is not None and str(bruto).strip() != "":
            # Valor explícito (inclui testes curtos); produção define 90 no .env.
            return max(1, int(bruto))
        return PRAZO_SYNC_PADRAO_S
    except ValueError:
        return PRAZO_SYNC_PADRAO_S


def _sincronizar_carteira_sf(geracao=None):
    """Corpo da sincronização (pode rodar em thread). Não substitui carteira por lote parcial/vazio.

    Leads e demais leituras auxiliares podem gravar mesmo se a carteira de contas
    não for substituída nesta rodada; falha de lead não reverte contas já íntegras.
    Se geracao ficou obsoleta (prazo esgotado), abandona SEM gravar.
    """
    import socket
    from django.db import connection
    from carteira.services import importacao, salesforce

    if not _sync_slot.acquire(blocking=False):
        _ok, aviso = _aviso_base_local()
        return False, "Atualização Salesforce já em andamento. " + aviso
    try:
        # Em thread do prazo: fecha a conexão herdada e abre outra. No caminho inline (testes) não fecha.
        if threading.current_thread() is not threading.main_thread():
            connection.close()
        if not _sync_viva(geracao):
            _ok, aviso = _aviso_base_local()
            return False, "Sincronização abandonada após o prazo; carteira local preservada. " + aviso
        ultimo = ""
        for _tentativa in range(TENTATIVAS_AUTENTICACAO):
            if not _sync_viva(geracao):
                _ok, aviso = _aviso_base_local()
                return False, "Sincronização abandonada após o prazo; carteira local preservada. " + aviso
            anterior = socket.getdefaulttimeout()
            try:
                socket.setdefaulttimeout(TIMEOUT_AUTENTICACAO_S)
                sf = salesforce.conectar()
                socket.setdefaulttimeout(TIMEOUT_LEITURA_S)
                registros, query = salesforce.buscar_accounts(sf, {})
                if not _sync_viva(geracao):
                    _ok, aviso = _aviso_base_local()
                    return False, "Sincronização abandonada após o prazo; carteira local preservada. " + aviso
                existentes = Empresa.objects.filter(salesforce_id__isnull=False).count()
                if not registros and existentes:
                    # tenta leads mesmo sem trocar a carteira de contas
                    if _sync_viva(geracao):
                        try:
                            leads, _ = salesforce.buscar_leads(sf)
                            if leads and _sync_viva(geracao):
                                importacao.importar_leads(
                                    leads, origem=f"Salesforce {sf.sf_instance}", executado_por="prospeccao")
                        except Exception:
                            pass
                    return False, "Sincronização vazia; a carteira local anterior foi preservada."
                if existentes and 0 < len(registros) < existentes:
                    # parcial de contas: não substitui a carteira vigente; leads ainda podem atualizar
                    if _sync_viva(geracao):
                        try:
                            leads, _ = salesforce.buscar_leads(sf)
                            if leads and _sync_viva(geracao):
                                importacao.importar_leads(
                                    leads, origem=f"Salesforce {sf.sf_instance}", executado_por="prospeccao")
                        except Exception:
                            pass
                    _ok, aviso = _aviso_base_local()
                    return False, ("Sincronização parcial não substitui a carteira completa. " + aviso)
                if not _sync_viva(geracao):
                    _ok, aviso = _aviso_base_local()
                    return False, "Sincronização abandonada após o prazo; carteira local preservada. " + aviso
                importacao.importar_clientes(
                    registros, origem=f"Salesforce {sf.sf_instance}", executado_por="prospeccao",
                    parametros={"consulta": query}, recalcular=False)
                if _sync_viva(geracao):
                    try:
                        leads, _consulta_leads = salesforce.buscar_leads(sf)
                        if leads and _sync_viva(geracao):
                            importacao.importar_leads(
                                leads, origem=f"Salesforce {sf.sf_instance}", executado_por="prospeccao")
                    except Exception:
                        pass
                    reconciliar_selecoes()
                _ok, quando, _horas = cruzamento_atual()
                if quando:
                    return True, f"Carteira atualizada em {timezone.localtime(quando).strftime('%d/%m/%Y %H:%M')}."
                return _aviso_base_local()
            except Exception as e:
                ultimo = type(e).__name__
            finally:
                socket.setdefaulttimeout(anterior)
        _ok, aviso = _aviso_base_local()
        if ultimo and "não há carteira" in aviso:
            aviso = f"{aviso} Tentativa de atualização: {ultimo}."
        elif ultimo:
            aviso = f"{aviso} Tentativa de atualização: {ultimo}."
        return False, aviso
    finally:
        _sync_slot.release()


def tentar_atualizar_carteira(permitir_rede=None):
    """Uma leitura no início da pesquisa. Falha, prazo esgotado ou lote vazio não substituem a base íntegra.

    A descoberta NÃO exige login Salesforce bem-sucedido: ao estourar PROSPECCAO_SYNC_PRAZO_S
    (padrão 90s, cobrindo auth + consultas + retentativas), segue com a última carteira e informa a data.
    """
    import os
    import sys
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout

    global _sync_geracao

    automatico = permitir_rede is None
    if permitir_rede is None:
        permitir_rede = "test" not in sys.argv
    if not permitir_rede:
        return _aviso_base_local()
    if automatico:
        # sincronização de hora em hora mantém a carteira fresca: a busca não lê o Salesforce
        janela = int(os.getenv("PROSPECCAO_SYNC_JANELA_MIN", "70"))
        quando = ultima_sincronizacao_clientes()
        if quando and timezone.now() - quando <= timedelta(minutes=janela):
            return True, (f"Carteira sincronizada às {timezone.localtime(quando).strftime('%H:%M')} "
                          "pela atualização automática.")
    prazo = _prazo_sync_s()
    with _sync_geracao_lock:
        _sync_geracao += 1
        geracao = _sync_geracao
    # Django TestCase: a thread não vê a transação do teste. Sync inline salvo no teste do prazo.
    if "test" in sys.argv and not os.getenv("PROSPECCAO_SYNC_TESTAR_PRAZO"):
        return _sincronizar_carteira_sf(geracao)
    # wait=False no shutdown: senão o with/__exit__ ainda espera a query_all terminar
    # (causa da retenção ~10 min na execução #11 após auth ok).
    # Invalidar a geração no timeout impede gravação tardia da thread órfã.
    pool = ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(_sincronizar_carteira_sf, geracao)
    try:
        return fut.result(timeout=prazo)
    except FuturesTimeout:
        with _sync_geracao_lock:
            if _sync_geracao == geracao:
                _sync_geracao += 1
        _ok, aviso = _aviso_base_local()
        return False, (
            f"Prazo de {prazo}s esgotado na atualização Salesforce "
            f"(autenticação, consultas e retentativas). A descoberta segue sem novo login. {aviso}"
        )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


class SalesforceIndisponivel(Exception):
    pass


def conferir_direto(cnpjs):
    """Consulta (leitura) contas e leads BRIDA pelos CNPJs. Levanta SalesforceIndisponivel se não houver acesso."""
    from carteira.services import salesforce
    try:
        sf = salesforce.conectar()
        return salesforce.conferir_cnpjs(sf, list(cnpjs))
    except Exception as e:
        raise SalesforceIndisponivel(f"Conferência direta no Salesforce indisponível: {type(e).__name__}: {e}")
