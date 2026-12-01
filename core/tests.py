"""Trilha de auditoria: só inserção, com antes e depois."""
from django.core.exceptions import PermissionDenied
from django.test import TestCase

from core.middleware import _local
from core.models import AuditLog
from core.testes_base import montar
from medicoes import servicos


class Auditoria(TestCase):
    def setUp(self):
        montar(self)

    def test_log_nao_pode_ser_alterado_nem_apagado(self):
        log = AuditLog.objects.first()
        log.acao = "adulterado"
        with self.assertRaises(PermissionDenied):
            log.save()
        with self.assertRaises(PermissionDenied):
            log.delete()

    def test_alteracao_grava_antes_e_depois_com_usuario(self):
        _local.usuario = self.pcp
        try:
            bm = servicos.criar_bm(self.contrato, self.competencia, self.pcp)
            servicos.salvar_avanco(bm, {self.itens["1.1"].pk: 25}, self.pcp)
        finally:
            _local.usuario = None
        log = AuditLog.objects.filter(tabela="item do BM", acao="alterar").latest("id")
        self.assertEqual(log.usuario, self.pcp)
        self.assertEqual(log.contrato_id, self.contrato.pk)
        mudancas = {c: (a, d) for c, a, d in log.mudancas()}
        self.assertEqual(mudancas["medida_atual"], ("0.0000", "25.0000"))


class AuditoriaReforcada(TestCase):
    """Item 7 da auditoria externa: lote, exclusões, administração e acesso."""

    def setUp(self):
        montar(self)

    def test_alteracao_em_lote_fica_no_log_com_o_mesmo_lote(self):
        from contratos.models import ItemContrato
        from core.middleware import operacao
        itens = ItemContrato.objects.filter(contrato=self.contrato)
        with operacao("teste lote") as lote:
            n = itens.update(descricao="Item ajustado")
        logs = AuditLog.objects.filter(lote=lote, acao="alterar")
        self.assertEqual(logs.count(), n)
        self.assertTrue(all(l.origem == "teste lote" for l in logs))

    def test_exclusao_em_lote_e_registrada(self):
        from datetime import date
        from faturamento.models import Lancamento
        for i in range(3):
            Lancamento.objects.create(contrato=self.contrato, competencia=date(2027, 1, 1), descricao=f"p{i}",
                                      valor_nf=100)
        Lancamento.objects.filter(descricao__startswith="p").delete()
        self.assertEqual(AuditLog.objects.filter(tabela="lançamento de faturamento", acao="excluir").count(), 3)

    def test_perfil_e_superusuario_ficam_no_log_sem_senha(self):
        from django.contrib.auth.models import User
        perfil = self.pcp.perfil
        perfil.perfis = ["pcp", "diretoria"]
        perfil.save()
        self.assertTrue(AuditLog.objects.filter(tabela="perfil do usuário", acao="alterar").exists())
        u = User.objects.get(pk=self.pcp.pk)
        u.is_superuser = True
        u.set_password("nova-senha-forte-123")
        u.save()
        log = AuditLog.objects.filter(tabela="usuário", acao="alterar").latest("id")
        self.assertEqual(dict((c, (a, d)) for c, a, d in log.mudancas())["is_superuser"], (False, True))
        self.assertEqual(log.depois["senha"], "alterada")
        self.assertNotIn("nova-senha", str(log.depois))

    def test_login_falho_registra_usuario_e_nunca_a_senha(self):
        self.client.post("/entrar/", {"username": "pcp", "password": "senha-errada-xyz"})
        log = AuditLog.objects.filter(acao="login_falhou").latest("id")
        self.assertEqual(log.registro, "pcp")
        self.assertNotIn("senha-errada", str(log.antes) + str(log.depois) + log.origem)

    def test_admin_nao_altera_nem_apaga_nf_emitida(self):
        from datetime import date
        from django.contrib.auth.models import User
        from faturamento.models import Lancamento
        nf = Lancamento.objects.create(contrato=self.contrato, tipo="faturado", competencia=date(2026, 10, 1),
                                       descricao="NF 9", valor_nf=1000, numero_nf="9")
        admin = User.objects.create_superuser("admin", "a@a.com", "senha-forte-admin-1")
        self.client.force_login(admin)
        r = self.client.post(f"/admin/faturamento/lancamento/{nf.pk}/delete/", {"post": "yes"})
        self.assertEqual(r.status_code, 403)
        self.assertTrue(Lancamento.objects.filter(pk=nf.pk).exists())


class SegurancaProducao(TestCase):
    """Item 9: produção não sobe com DEBUG ligado nem com chave fraca."""

    def _check(self, **env):
        import os
        import subprocess
        import sys
        base = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "RENDER", "RAILWAY"))}
        r = subprocess.run([sys.executable, "manage.py", "check"], env=base | env, capture_output=True, text=True)
        return r.returncode, r.stderr

    def test_sem_chave_nao_sobe(self):
        codigo, erro = self._check()
        self.assertNotEqual(codigo, 0)
        self.assertIn("DJANGO_SECRET_KEY", erro)

    def test_debug_em_hospedagem_nao_sobe(self):
        codigo, erro = self._check(DJANGO_DEBUG="1", RENDER="true")
        self.assertNotEqual(codigo, 0)
        self.assertIn("não é permitido em produção", erro)

    def test_producao_configurada_sobe(self):
        codigo, _ = self._check(DJANGO_SECRET_KEY="k" * 20 + "abcdefghij" * 4, DJANGO_ALLOWED_HOSTS="app.exemplo.com")
        self.assertEqual(codigo, 0)

    def test_local_com_debug_sobe(self):
        self.assertEqual(self._check(DJANGO_DEBUG="1")[0], 0)
