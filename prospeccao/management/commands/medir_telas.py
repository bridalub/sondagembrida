"""Mede o tempo de resposta do servidor e as consultas ao banco das telas principais, como um usuário logado.

Uso (dentro do contêiner web ou localmente):
    python manage.py medir_telas                    # 5 repetições por tela, primeiro ADMIN ativo
    python manage.py medir_telas --repeticoes 7 --usuario fulano --json saida.json

Somente leitura: faz requisições GET pelo cliente de teste do Django (sem rede, sem navegador). Não chama Salesforce,
Google nem OpenAI. Não mostra dados de clientes: as consultas aparecem só como formato (valores trocados por "?").
A primeira medição de cada tela é descartada (aquecimento de cache e conexões); informa mediana, máximo e quantidade.
"""
import json
import re
import statistics
import time
from collections import Counter

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

_NUM = re.compile(r"\b\d+(\.\d+)?\b")
_STR = re.compile(r"'(?:[^']|'')*'")
_LISTA = re.compile(r"\((\s*\?\s*,)+\s*\?\s*\)")


def formato(sql):
    s = _STR.sub("?", sql)
    s = _NUM.sub("?", s)
    s = _LISTA.sub("(?…)", s)
    return " ".join(s.split())[:160]


def telas():
    """(nome, url) das telas do percurso, com ids reais escolhidos no banco."""
    from carteira.models import Empresa
    from prospeccao.models import Execucao, Oportunidade, Pesquisa
    lista = [
        ("Visão geral", reverse("prospeccao:visao_geral")),
        ("Meus leads", reverse("prospeccao:oportunidades")),
        ("Meus leads · página 2", reverse("prospeccao:oportunidades") + "?etapa=todas&page=2"),
        ("Meus leads · filtro município", reverse("prospeccao:oportunidades") + "?etapa=todas&municipio=guarulhos"),
        ("Inside Sales", reverse("prospeccao:inside_sales")),
        ("Inside Sales · procurados", reverse("prospeccao:inside_sales") + "?aba=procurados"),
        ("Pesquisas", reverse("prospeccao:pesquisas")),
        ("Execuções", reverse("prospeccao:execucoes")),
        ("Painel de captação", reverse("prospeccao:captacao")),
        ("Performance", reverse("prospeccao:minha_performance")),
        ("Carteira Salesforce", reverse("carteira:empresas")),
        ("Retornos", reverse("carteira:retornos")),
    ]
    op = Oportunidade.objects.filter(tipo=Oportunidade.Tipo.NOVA_EXTERNA).order_by("-pk").first()
    if op:
        lista.append(("Ficha da empresa (lead)", reverse("prospeccao:empresa", args=[op.empresa_id])))
    conta = Empresa.objects.filter(salesforce_id__isnull=False).order_by("pk").first()
    if conta:
        lista.append(("Ficha da conta (carteira)", reverse("carteira:empresa_detalhe", args=[conta.pk])))
    p = Pesquisa.objects.order_by("-pk").first()
    if p:
        lista.append(("Detalhe da pesquisa", reverse("prospeccao:pesquisa_detalhe", args=[p.pk])))
    ex = Execucao.objects.order_by("-pk").first()
    if ex:
        lista.append(("Detalhe da execução", reverse("prospeccao:execucao_detalhe", args=[ex.pk])))
    return lista


class Command(BaseCommand):
    help = "Mede tempo de servidor e consultas das telas principais (somente leitura)."

    def add_arguments(self, parser):
        parser.add_argument("--repeticoes", type=int, default=5)
        parser.add_argument("--usuario", default="")
        parser.add_argument("--json", default="")
        parser.add_argument("--so", default="", help="Só as telas cujo nome contém este texto")

    def handle(self, *args, **o):
        U = get_user_model()
        user = (U.objects.get(username=o["usuario"]) if o["usuario"]
                else U.objects.filter(is_active=True, is_superuser=True).order_by("pk").first())
        if not user:
            self.stderr.write("Nenhum ADMIN ativo para medir.")
            return
        c = Client(HTTP_HOST="localhost")
        c.force_login(user)
        # detector de chamadas externas: abrir tela não pode chamar Salesforce, Google, SerpApi nem OpenAI
        import socket
        externas = Counter()
        original = socket.socket.connect

        def espiao(sock, endereco, *a, **k):
            host = endereco[0] if isinstance(endereco, tuple) else str(endereco)
            if host not in ("127.0.0.1", "::1", "localhost"):
                externas[host] += 1
            return original(sock, endereco, *a, **k)
        socket.socket.connect = espiao
        n = max(2, o["repeticoes"])
        saida = []
        self.stdout.write(f"Usuário: perfil {'ADMIN' if user.is_superuser else 'Inside Sales'} · {n - 1} medições por tela "
                          f"(1 de aquecimento descartada)")
        self.stdout.write(f"{'tela':34} {'status':>6} {'mediana ms':>10} {'máx ms':>8} {'n':>3} {'consultas':>9} "
                          f"{'banco ms':>8} {'KB':>6}")
        for nome, url in telas():
            if o["so"] and o["so"].lower() not in nome.lower():
                continue
            tempos, consultas, banco, status, tam, padroes = [], [], [], 0, 0, Counter()
            for i in range(n):
                with CaptureQueriesContext(connection) as ctx:
                    t0 = time.perf_counter()
                    r = c.get(url)
                    dt = (time.perf_counter() - t0) * 1000
                status, tam = r.status_code, len(r.content)
                if i == 0:
                    continue
                tempos.append(dt)
                consultas.append(len(ctx.captured_queries))
                banco.append(sum(float(q.get("time") or 0) for q in ctx.captured_queries) * 1000)
                if i == 1:
                    padroes = Counter(formato(q["sql"]) for q in ctx.captured_queries)
            linha = {"tela": nome, "status": status, "mediana_ms": round(statistics.median(tempos)),
                     "max_ms": round(max(tempos)), "n": len(tempos), "consultas": round(statistics.median(consultas)),
                     "banco_ms": round(statistics.median(banco)), "kb": round(tam / 1024),
                     "repetidas": [(q, k) for q, k in padroes.most_common(3) if k > 2]}
            saida.append(linha)
            self.stdout.write(f"{nome[:34]:34} {status:>6} {linha['mediana_ms']:>10} {linha['max_ms']:>8} "
                              f"{linha['n']:>3} {linha['consultas']:>9} {linha['banco_ms']:>8} {linha['kb']:>6}")
            for q, k in linha["repetidas"]:
                self.stdout.write(f"      repetida {k}x: {q}")
        socket.socket.connect = original
        self.stdout.write("Chamadas de rede externas durante as medições: "
                          + (", ".join(f"{h} ({n}x)" for h, n in externas.items()) if externas else "nenhuma"))
        if o["json"]:
            with open(o["json"], "w", encoding="utf-8") as f:
                json.dump(saida, f, ensure_ascii=False, indent=1)
