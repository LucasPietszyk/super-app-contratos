"""Carga de demonstração com dados FICTÍCIOS (regra do PRD: nada real fora de produção autorizada).

Cria organização, usuários por perfil (senha demo1234), um cliente e um contrato com EAP
parecida com um contrato de fabricação + montagem, condições comerciais e dois BMs:
BM1 liberado e BM2 em rascunho.

    python manage.py seed_demo            # cria se não existir
    python manage.py seed_demo --reset    # apaga a base de demonstração e recria
"""
from datetime import date
from pathlib import Path
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.core.management.base import BaseCommand
from django.db import transaction

from contratos import importacao
from contratos.models import BlocoFaturamento, Cliente, CondicaoComercial, Contrato, ContratoMembro, EmpresaFaturadora
from core.models import Organizacao, Perfil, PerfilUsuario
from medicoes import servicos

SENHA = "demo1234"
USUARIOS = [
    ("diretoria", "Diana Diretoria", [Perfil.DIRETORIA]),
    ("gestor", "Gustavo Gestor", [Perfil.GESTOR]),
    ("pcp", "Paula PCP", [Perfil.PCP]),
    ("obra", "Otávio Obra", [Perfil.OBRA]),
    ("comercial", "Carla Comercial", [Perfil.COMERCIAL]),
    ("financeiro", "Fábio Financeiro", [Perfil.FINANCEIRO]),
    ("suprimentos", "Sérgio Suprimentos", [Perfil.SUPRIMENTOS]),
]

# código, descrição, un, qtd, preço unit., valor, critério, faturamento
EAP = [
    ("1", "ENGENHARIA E DOCUMENTAÇÃO", "", "", "", 480000, "", ""),
    ("1.1", "Projeto básico e detalhamento", "vb", 1, 320000, 320000, "%", ""),
    ("1.2", "Data book e as built", "vb", 1, 160000, 160000, "%", ""),
    ("2", "FABRICAÇÃO", "", "", "", 6120000, "", ""),
    ("2.1", "Estrutura metálica do silo", "kg", 180000, 18.5, 3330000, "quantidade", ""),
    ("2.2", "Transportador de correia TC-01", "vb", 1, 1450000, 1450000, "%", ""),
    ("2.3", "Elevador de canecas EC-01 e EC-02", "un", 2, 670000, 1340000, "quantidade", ""),
    ("3", "MONTAGEM ELETROMECÂNICA", "", "", "", 3900000, "", ""),
    ("3.1", "Mobilização e canteiro", "vb", 1, 350000, 350000, "%", ""),
    ("3.2", "Montagem da estrutura", "kg", 180000, 12, 2160000, "quantidade", ""),
    ("3.3", "Montagem dos equipamentos", "vb", 1, 1390000, 1390000, "%", ""),
    ("4", "EQUIPAMENTOS — FATURAMENTO DIRETO", "", "", "", 1500000, "", "direto"),
    ("4.1", "Motorredutores", "un", 6, 125000, 750000, "quantidade", ""),
    ("4.2", "Painéis elétricos e inversores", "vb", 1, 750000, 750000, "%", ""),
]
TOTAL = Decimal("12000000.00")


class Command(BaseCommand):
    def execute(self, *args, **options):
        from core.middleware import operacao
        with operacao("comando seed_demo"):
            return super().execute(*args, **options)

    help = "Cria dados fictícios de demonstração."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true")

    @transaction.atomic
    def handle(self, *args, reset=False, **kw):
        if Organizacao.objects.filter(nome="Empresa Demonstração").exists():
            if not reset:
                self.stdout.write("Base de demonstração já existe (use --reset para recriar).")
                return
            self.stdout.write("Para recriar, apague o arquivo db.sqlite3 e rode migrate + seed_demo.")
            return

        org = Organizacao.objects.create(nome="Empresa Demonstração", cnpj="00.000.000/0001-00")
        usuarios = {}
        perms_contratos = Permission.objects.filter(content_type__app_label="contratos")
        for login, nome, perfis in USUARIOS:
            primeiro, sobrenome = nome.split(" ", 1)
            u = User.objects.create_user(login, password=SENHA, first_name=primeiro, last_name=sobrenome)
            if login == "diretoria":
                u.is_staff = u.is_superuser = True
            elif login in ("gestor", "comercial"):
                u.is_staff = True
            u.save()
            if login in ("gestor", "comercial"):
                u.user_permissions.set(perms_contratos)
            PerfilUsuario.objects.create(usuario=u, organizacao=org, perfis=[str(p) for p in perfis])
            usuarios[login] = u

        logo = Path(settings.BASE_DIR, "static", "img", "logo_i9tmg.png")
        i9 = EmpresaFaturadora.objects.create(organizacao=org, nome="I9TMG Projetos Industriais",
                                              logo=logo.read_bytes() if logo.exists() else None, logo_tipo="image/png")
        praf = EmpresaFaturadora.objects.create(organizacao=org, nome="PRAF Industrial")

        cliente = Cliente.objects.create(organizacao=org, razao_social="Cliente Alfa Alimentos S.A. (fictício)",
                                         cnpj="11.111.111/0001-11", unidade="Unidade Industrial Sul")
        contrato = Contrato.objects.create(
            organizacao=org, cliente=cliente, codigo="DEMO-001", titulo="Silo, transportador e elevadores — Unidade Sul",
            projeto="Ampliação de armazenagem", pedido_compra="PC-4500012345", responsavel=usuarios["gestor"],
            data_inicio=date(2026, 3, 1), data_fim=date(2027, 5, 31), valor_bruto=TOTAL, valor_liquido=TOTAL,
            custo_orcado=Decimal("8900000.00"), status=Contrato.Status.VIGENTE, modelo_bm=Contrato.ModeloBM.PADRAO,
            local="Cidade Exemplo/RS", assinatura_empresa="Responsável I9TMG (exemplo)",
            assinatura_cliente="Responsável do cliente (exemplo)")
        CondicaoComercial.objects.create(
            contrato=contrato, prazo_dias=15, dias_pagamento=[1, 3],
            regra_faturamento_direto="Pacote 4 faturado pelo fornecedor direto ao cliente; retenção e amortização "
                                     "do direto descontadas na NF da I9TMG.",
            confirmada=True)
        bloco_i9 = BlocoFaturamento.objects.create(
            contrato=contrato, ordem=1, nome="I9TMG Projetos Industriais", empresa=i9,
            valor_adiantamento=Decimal("2400000.00"), pct_amortizacao=Decimal("25"), pct_retencao=Decimal("5"))
        bloco_praf = BlocoFaturamento.objects.create(
            contrato=contrato, ordem=2, nome="PRAF Industrial", empresa=praf,
            valor_adiantamento=Decimal("585000.00"), pct_amortizacao=Decimal("15"), pct_retencao=Decimal("5"))
        BlocoFaturamento.objects.create(contrato=contrato, ordem=3, nome="Faturamento direto",
                                        tipo=BlocoFaturamento.Tipo.DIRETO, pct_amortizacao=Decimal("25"),
                                        pct_retencao=Decimal("5"))
        for login in ("gestor", "pcp", "obra", "comercial", "financeiro"):
            ContratoMembro.objects.create(contrato=contrato, usuario=usuarios[login])

        # Segundo contrato, sem itens: para demonstrar a importação e o isolamento por contrato.
        cliente2 = Cliente.objects.create(organizacao=org, razao_social="Cliente Beta Fertilizantes Ltda. (fictício)",
                                          unidade="Unidade Norte")
        c2 = Contrato.objects.create(
            organizacao=org, cliente=cliente2, codigo="DEMO-002", titulo="Retrofit de correias — Unidade Norte",
            valor_bruto=Decimal("1850000.00"), valor_liquido=Decimal("1850000.00"), custo_orcado=Decimal("1480000.00"),
            status=Contrato.Status.VIGENTE, modelo_bm=Contrato.ModeloBM.PADRAO, responsavel=usuarios["gestor"])
        CondicaoComercial.objects.create(contrato=c2, prazo_dias=28, dias_pagamento=[], confirmada=False)
        BlocoFaturamento.objects.create(contrato=c2, ordem=1, nome="I9TMG Projetos Industriais", empresa=i9,
                                        pct_retencao=Decimal("10"))
        ContratoMembro.objects.create(contrato=c2, usuario=usuarios["gestor"])

        linhas = [[str(c), d, u, q, p, v, cr, f] for c, d, u, q, p, v, cr, f in EAP]
        mapa = {"codigo": 0, "descricao": 1, "unidade": 2, "quantidade": 3, "preco_unitario": 4, "valor": 5,
                "criterio": 6, "vinculo": 7}
        previa = importacao.analisar(linhas, mapa, TOTAL)
        assert not previa.erros, previa.erros
        importacao.gravar(contrato, previa, "")

        # pacote 3 (montagem) é faturado pela PRAF
        contrato.itens_vigentes().filter(codigo__startswith="3").update(bloco=bloco_praf)
        itens = {i.codigo: i for i in contrato.itens_vigentes()}
        gestor, pcp = usuarios["gestor"], usuarios["pcp"]

        bm1 = servicos.criar_bm(contrato, date(2026, 9, 1), pcp, date(2026, 9, 1), date(2026, 9, 30))
        servicos.salvar_avanco(bm1, {itens["1.1"].pk: 60, itens["2.1"].pk: 42000, itens["2.2"].pk: 20,
                                     itens["3.1"].pk: 100, itens["4.1"].pk: 2},
                               pcp, desconto_direto=Decimal("0"),
                               observacoes={itens["2.1"].pk: "42 t fabricadas em Curitiba",
                                            itens["3.1"].pk: "Canteiro montado"})
        servicos.transicionar(bm1, "enviar_revisao", pcp)
        servicos.transicionar(bm1, "enviar_cliente", gestor)
        servicos.transicionar(bm1, "aprovar", gestor, "Aprovado por e-mail do cliente em 08/10/2026.")
        servicos.transicionar(bm1, "liberar", gestor)

        bm2 = servicos.criar_bm(contrato, date(2026, 10, 1), pcp, date(2026, 10, 1), date(2026, 10, 31))
        servicos.salvar_avanco(bm2, {itens["1.1"].pk: 30, itens["1.2"].pk: 20, itens["2.1"].pk: 55000,
                                     itens["2.2"].pk: 35, itens["2.3"].pk: 1, itens["3.2"].pk: 18000},
                               pcp, desconto_direto=Decimal("0"),
                               observacoes={itens["2.3"].pk: "EC-01 pronto, aguardando pintura"})

        self.stdout.write(self.style.SUCCESS(
            f"Demonstração criada: {len(USUARIOS)} usuários (senha {SENHA}), 2 contratos, BM1 liberado e BM2 em rascunho."))
