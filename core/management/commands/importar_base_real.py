"""Carrega a base real a partir do pacote JSON gerado das planilhas da empresa.

    python manage.py importar_base_real ../dados-superapp/base_real.json [--senha XXXX]

Roda uma vez por base: se a organização já existir, não faz nada. O arquivo fica fora do repositório
(dados reais não vão para o GitHub). BMs históricos entram já liberados, com os valores congelados
exatamente como foram emitidos.
"""
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from contratos import importacao
from contratos.models import BlocoFaturamento, Cliente, CondicaoComercial, Contrato, EmpresaFaturadora
from core.models import Organizacao, PerfilUsuario
from dominio import calculos as calc
from faturamento.models import Lancamento
from medicoes.models import BM, BMBloco, BMEvento, BMItem
from medicoes.servicos import folhas

D = Decimal


def mes(texto):
    ano, m = (int(x) for x in texto.split("-")[:2])
    return date(ano, m, 1)


class Command(BaseCommand):
    def execute(self, *args, **options):
        from core.middleware import operacao
        with operacao("comando importar_base_real"):
            return super().execute(*args, **options)

    help = "Importa a base real (contratos, itens, BMs históricos e previsão)."

    def add_arguments(self, parser):
        parser.add_argument("arquivo")
        parser.add_argument("--senha", default="superapp2026", help="Senha inicial dos usuários criados.")

    @transaction.atomic
    def handle(self, arquivo, senha, **kw):
        caminho = Path(arquivo)
        if not caminho.exists():
            raise CommandError(f"Arquivo não encontrado: {caminho}")
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        if Organizacao.objects.filter(nome=dados["organizacao"]).exists():
            self.stdout.write("Base real já carregada.")
            return
        org = Organizacao.objects.create(nome=dados["organizacao"])
        logo = Path(settings.BASE_DIR, "static", "img", "logo_i9tmg.png")
        empresas = {}
        for e in dados["empresas"]:
            empresas[e["nome"]] = EmpresaFaturadora.objects.create(
                organizacao=org, nome=e["nome"], logo=logo.read_bytes() if e.get("logo") and logo.exists() else None,
                logo_tipo="image/png" if e.get("logo") else "")
        for u in dados["usuarios"]:
            nome = u["nome"].split(" ", 1)
            user = User.objects.filter(username=u["login"]).first() or User.objects.create_user(
                u["login"], password=senha, first_name=nome[0], last_name=nome[1] if len(nome) > 1 else "")
            user.is_staff = user.is_superuser = bool(u.get("superuser"))
            user.save()
            PerfilUsuario.objects.update_or_create(usuario=user, defaults={"organizacao": org, "perfis": u["perfis"]})

        for c in dados["contratos"]:
            self._contrato(org, empresas, c)
        self.stdout.write(self.style.SUCCESS(
            f"Base real carregada: {len(dados['contratos'])} contratos. Usuário: "
            f"{', '.join(u['login'] for u in dados['usuarios'])} · senha inicial {senha} (troque em /admin)."))

    def _contrato(self, org, empresas, c):
        cli = c["cliente"]
        cliente, _ = Cliente.objects.get_or_create(organizacao=org, razao_social=cli["razao_social"],
                                                   cnpj=cli.get("cnpj", ""), unidade=cli.get("unidade", ""))
        valor = D(str(c["valor"]))
        contrato = Contrato.objects.create(
            organizacao=org, cliente=cliente, codigo=c["codigo"], titulo=c["titulo"], projeto=c.get("projeto", ""),
            pedido_compra=c.get("pedido_compra", ""), valor_bruto=valor, valor_liquido=valor,
            status=Contrato.Status.VIGENTE, modelo_bm=c.get("modelo_bm", "padrao"), local=c.get("local", ""))
        cond = c["condicao"]
        CondicaoComercial.objects.create(contrato=contrato, prazo_dias=cond["prazo"], dias_pagamento=cond["dias"],
                                         confirmada=cond["confirmada"], regra_faturamento_direto=cond.get("fd", ""),
                                         impostos=cond.get("impostos", ""))
        blocos = []
        for i, b in enumerate(c["blocos"], start=1):
            blocos.append(BlocoFaturamento.objects.create(
                contrato=contrato, ordem=i, nome=b["nome"], tipo=b["tipo"],
                empresa=empresas.get(b["empresa"]) or EmpresaFaturadora.objects.get_or_create(
                    organizacao=org, nome=b["empresa"])[0],
                valor_adiantamento=D(str(b["adiantamento"])), pct_amortizacao=D(str(b["am"])),
                pct_retencao=D(str(b["ret"])), rotulo_retencao=b.get("rotulo") or "Retenção contratual"))
        principal = blocos[0]

        # itens (EAP) pela mesma rotina da tela de importação
        mapa = {"codigo": 0, "descricao": 1, "unidade": 2, "quantidade": 3, "preco_unitario": 4, "valor": 5,
                "criterio": 6, "vinculo": 7}
        previa = importacao.analisar([list(x) for x in c["itens"]], mapa, valor)
        if previa.erros:
            raise CommandError(f"{c['codigo']}: {previa.erros}")
        importacao.gravar(contrato, previa, "Soma dos itens difere do valor do contrato (conferir)." if previa.diferenca else "")
        # tudo no bloco definido no pacote; o faturamento direto da Josapar entra como desconto direto no BM
        contrato.itens.update(bloco=principal)
        contrato.blocos.exclude(pk__in=[b.pk for b in blocos]).delete()

        revisao = contrato.revisao_vigente()
        por_codigo = {i.codigo: i for i in folhas(revisao)}
        bms = {}
        for b in c.get("bms", []):
            bms[b["numero"]] = self._bm_historico(contrato, principal, por_codigo, b)

        for l in c.get("lancamentos", []):
            Lancamento.objects.create(
                contrato=contrato, tipo=l["tipo"], competencia=mes(l["competencia"]), descricao=l["descricao"][:200],
                valor_nf=D(l["valor_nf"]), descontos=D(l.get("descontos") or "0"),
                obs_descontos=(l.get("obs_descontos") or "")[:200], bm=bms.get(l.get("bm")),
                numero_nf=l.get("numero_nf", ""), bloco=principal)

    def _bm_historico(self, contrato, bloco, por_codigo, b):
        med, dd, ret, am, liq = (D(b[k]) for k in ("medicao", "dd", "ret", "am", "liquido"))
        diferenca = calc.dinheiro(med - dd - ret - am) - liq
        if abs(diferenca) > D("0.05"):  # consolidação de BMs arredondados um a um pode diferir em centavos
            raise CommandError(f"{contrato.codigo} BM{b['numero']}: valores não fecham ({med} − {dd} − {ret} − {am} ≠ {liq}).")
        periodo = b.get("periodo") or [None, None]
        bm = BM.objects.create(
            contrato=contrato, numero=b["numero"], competencia=mes(b["competencia"]), status=BM.Status.LIBERADO,
            periodo_inicio=date.fromisoformat(periodo[0]) if periodo[0] else None,
            periodo_fim=date.fromisoformat(periodo[1]) if periodo[1] else None,
            desconto_direto=dd, medicao_aprovada=med, retencao=ret, amortizacao=am, liquido=liq,
            historico=b.get("historico", ""), observacoes=b.get("obs", ""))
        linhas = []
        for codigo, valor in b["itens"].items():
            item = por_codigo.get(codigo)
            if item is None:
                raise CommandError(f"{contrato.codigo}: item {codigo} do BM{b['numero']} não existe na EAP.")
            linhas.append([item, calc.dinheiro(D(valor))])
        # diferença de centavos do arredondamento por item vai para o maior item do BM
        dif = med - sum((v for _, v in linhas), D("0"))
        if linhas and dif:
            maior = max(linhas, key=lambda x: x[1])
            maior[1] += dif
        for item, valor in linhas:
            medida = (valor / item.valor * 100).quantize(D("0.0001")) if item.valor else D("0")
            BMItem.objects.create(bm=bm, item=item, medida_atual=medida, valor_atual=valor,
                                  medida_aceita=medida, valor_aceito=valor)
        BMBloco.objects.create(bm=bm, bloco=bloco, medicao=med, retencao=ret, amortizacao=am, a_receber=med - ret - am)
        BMEvento.objects.create(bm=bm, para_status=BM.Status.LIBERADO,
                                comentario="Importado do BM emitido (valores congelados como faturados).")
        return bm
