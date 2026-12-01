"""Previsão: separa faturado, BM aprovado, BM em aprovação e projeção, sem contar duas vezes."""
from datetime import date
from decimal import Decimal as D

from django.test import TestCase

from core.testes_base import montar
from faturamento import servicos
from faturamento.models import Lancamento
from medicoes import servicos as bm


class Previsao(TestCase):
    def setUp(self):
        montar(self)

    def _bm_aprovado(self, competencia, medidas):
        b = bm.criar_bm(self.contrato, competencia, self.pcp)
        bm.salvar_avanco(b, medidas, self.pcp)
        bm.transicionar(b, "enviar_revisao", self.pcp)
        bm.transicionar(b, "enviar_cliente", self.gestor)
        return bm.transicionar(b, "aprovar", self.gestor)[0]

    def test_origens_e_substituicao_da_projecao(self):
        out, nov, dez = date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)
        Lancamento.objects.create(contrato=self.contrato, tipo="projecao", competencia=out, descricao="proj out",
                                  valor_nf=D("999"))
        Lancamento.objects.create(contrato=self.contrato, tipo="projecao", competencia=dez, descricao="proj dez",
                                  valor_nf=D("50000"), descontos=D("5000"))
        b1 = self._bm_aprovado(out, {self.itens["1.1"].pk: 50})  # 150.000 → líquido 105.000
        b2 = bm.criar_bm(self.contrato, nov, self.pcp)
        bm.salvar_avanco(b2, {self.itens["1.2"].pk: 10}, self.pcp)  # 10.000
        bm.transicionar(b2, "enviar_revisao", self.pcp)  # em aprovação
        linhas = {(l.origem, l.competencia): l for l in servicos.linhas_do_contrato(self.contrato)}
        self.assertIn(("projecao_substituida", out), linhas)  # out já tem BM
        self.assertEqual(linhas[("bm_aprovado", out)].faturamento, D("105000.00"))
        self.assertEqual(linhas[("bm_em_aprovacao", nov)].faturamento, D("7000.00"))
        self.assertEqual(linhas[("projecao", dez)].recebimento, D("45000.00"))
        # NF do BM lançada: o BM sai da previsão e vira faturado
        Lancamento.objects.create(contrato=self.contrato, tipo="faturado", competencia=out, descricao="NF 123",
                                  valor_nf=b1.liquido, bm=b1, numero_nf="123")
        origens = [l.origem for l in servicos.linhas_do_contrato(self.contrato) if l.competencia == out]
        self.assertNotIn("bm_aprovado", origens)
        self.assertIn("faturado", origens)
        p = servicos.montar([self.contrato], out, 3)
        self.assertEqual(p.totais["faturado"][out], D("105000.00"))
        self.assertEqual(p.totais["bm_em_aprovacao"][nov], D("7000.00"))
        self.assertEqual(p.totais["projecao"][dez], D("50000.00"))
        self.assertEqual(p.totais["projecao"].get(out, 0), 0)  # substituída não soma

    def test_bm_abate_projecao_pelo_valor_e_rascunho_nao_abate(self):
        out = date(2026, 10, 1)
        Lancamento.objects.create(contrato=self.contrato, tipo="projecao", competencia=out, descricao="proj out",
                                  valor_nf=D("200000"), descontos=D("20000"))
        b = bm.criar_bm(self.contrato, out, self.pcp)
        bm.salvar_avanco(b, {self.itens["1.1"].pk: 50}, self.pcp)  # líquido 105.000
        # rascunho: a projeção vale inteira e o BM aparece só como informação
        origens = {l.origem: l for l in servicos.linhas_do_contrato(self.contrato)}
        self.assertEqual(origens["projecao"].faturamento, D("200000.00"))
        self.assertFalse(origens["bm_rascunho"].soma)
        self.assertEqual(servicos.montar([self.contrato], out, 1).totais["projecao"][out], D("200000.00"))
        # em aprovação: abate 105.000; a sobra de 95.000 fica no mês como a reprogramar
        bm.transicionar(b, "enviar_revisao", self.pcp)
        linhas = {l.origem: l for l in servicos.linhas_do_contrato(self.contrato)}
        self.assertEqual(linhas["projecao_substituida"].faturamento, D("105000.00"))
        self.assertFalse(linhas["projecao_substituida"].soma)
        self.assertEqual(linhas["projecao_a_reprogramar"].faturamento, D("95000.00"))
        self.assertEqual(linhas["projecao_a_reprogramar"].recebimento + linhas["projecao_substituida"].recebimento,
                         D("180000.00"))
        p = servicos.montar([self.contrato], out, 1)
        total = sum((p.totais[o].get(out, 0) for o, _ in servicos.ORIGENS), D("0"))
        self.assertEqual(total, D("200000.00"))  # 105.000 do BM + 95.000 a reprogramar: nada some

    def test_nf_so_para_bm_liberado(self):
        b = self._bm_aprovado(date(2026, 10, 1), {self.itens["1.1"].pk: 10})
        self.client.force_login(self.financeiro)
        dados = {"tipo": "faturado", "competencia": "2026-10", "valor_nf": "1000", "bm": b.pk, "numero_nf": "1"}
        self.client.post(f"/faturamento/lancar/{self.contrato.pk}/", dados)
        self.assertFalse(Lancamento.objects.filter(bm=b).exists())  # aprovado, ainda não liberado
        bm.transicionar(b, "liberar", self.gestor)
        self.client.post(f"/faturamento/lancar/{self.contrato.pk}/", dados)
        self.assertEqual(Lancamento.objects.filter(bm=b).count(), 1)

    def test_data_de_recebimento_pela_condicao(self):
        # NF dia 25/11/2026 (quarta) + 15 dias = 10/12 (quinta); paga terça(1)/quinta(3) → 10/12
        self.assertEqual(servicos.data_recebimento(self.contrato, date(2026, 11, 1)), date(2026, 12, 10))
        self.assertEqual(servicos.data_recebimento(self.contrato, date(2026, 11, 1), date(2026, 11, 20)),
                         date(2026, 12, 8))

    def test_telas_e_permissoes(self):
        self.client.force_login(self.financeiro)
        self.assertEqual(self.client.get("/faturamento/").status_code, 200)
        self.assertEqual(self.client.get("/faturamento/?visao=recebimento&inicio=2026-11&meses=6").status_code, 200)
        r = self.client.post(f"/faturamento/lancar/{self.contrato.pk}/",
                             {"tipo": "projecao", "competencia": "2027-01", "valor_nf": "1.200.000,00",
                              "descontos": "0", "descricao": "Montagem"})
        self.assertEqual(r.status_code, 302)
        lanc = Lancamento.objects.get(descricao="Montagem")
        self.assertEqual(lanc.valor_nf, D("1200000.00"))
        self.assertEqual(self.client.get(f"/contratos/{self.contrato.pk}/?aba=faturamento").status_code, 200)
        self.client.post(f"/faturamento/excluir/{lanc.pk}/")
        self.assertFalse(Lancamento.objects.filter(pk=lanc.pk).exists())
        self.client.force_login(self.pcp)
        self.assertEqual(self.client.get("/faturamento/").status_code, 403)
