"""Regressão: WhatsApp explícito vira canal; celular sem link não."""
from __future__ import annotations

from django.test import TestCase, override_settings

from carteira.models import Empresa
from prospeccao.agente.evidencias import extrair_deterministico
from prospeccao.agente.ferramentas import KitFerramentas
from prospeccao.models import Pesquisa


@override_settings(PROSPECCAO_DISPARAR_WORKER=False)
class WhatsAppExplicitoTests(TestCase):
    def setUp(self):
        self.pesquisa = Pesquisa.objects.create(
            nome="WA", cidades="Mauá", uf="SP", modo="PLANEJADA")
        self.empresa = Empresa.objects.create(
            nome="Oficina WA Teste", origem=Empresa.Origem.DESCOBERTA)

    def test_wa_me_vira_canal_whatsapp_explicito(self):
        texto = (
            "Oficina WA Teste Mauá. Fale conosco https://wa.me/5511912345678 "
            "ou e-mail vendas@wa-teste.example")
        # trecho original que se perdia: só virava proposta_agente_whatsapp
        props = extrair_deterministico(texto, fonte="fixture:wa_me")
        self.assertTrue(any(p["campo"] == "whatsapp" for p in props))
        kit = KitFerramentas(pesquisa=self.pesquisa, empresa=self.empresa)
        r = kit.propor_atualizacao(propostas=props, empresa=self.empresa)
        self.assertTrue(r.ok)
        statuses = {g["status"] for g in r.dados["gravadas"]}
        self.assertIn("canal_whatsapp", statuses)
        canal = self.empresa.canais.filter(whatsapp_explicito=True).first()
        self.assertIsNotNone(canal)
        dig = "".join(ch for ch in (canal.valor_normalizado or "") if ch.isdigit())
        self.assertTrue(dig.endswith("11912345678") or "11912345678" in dig)
        # link original preservado
        self.assertTrue(self.empresa.dados_coletados.filter(
            campo="link_whatsapp_publicado").exists())

    def test_api_whatsapp_send_phone(self):
        texto = "Atendimento https://api.whatsapp.com/send?phone=5511988776655&text=Oi"
        props = extrair_deterministico(texto, fonte="fixture:api_wa")
        wa = next(p for p in props if p["campo"] == "whatsapp")
        self.assertEqual(wa["validacao"], "link_explicito")
        KitFerramentas(pesquisa=self.pesquisa, empresa=self.empresa).propor_atualizacao(
            propostas=props, empresa=self.empresa)
        self.assertTrue(self.empresa.canais.filter(whatsapp_explicito=True).exists())

    def test_mencao_whatsapp_sem_link_nao_marca_celular(self):
        texto = "Celular (11) 97777-4004. Atendemos também por WhatsApp (sem link)."
        props = extrair_deterministico(texto, fonte="fixture:mencao")
        self.assertFalse(any(p["campo"] == "whatsapp" for p in props))
        self.assertTrue(any(p["campo"] == "telefone" for p in props))
        KitFerramentas(pesquisa=self.pesquisa, empresa=self.empresa).propor_atualizacao(
            propostas=props, empresa=self.empresa)
        self.assertFalse(self.empresa.canais.filter(whatsapp_explicito=True).exists())
        self.assertTrue(self.empresa.canais.filter(tipo="TELEFONE").exists())
