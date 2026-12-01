"""Previsão de faturamento e recebimento.

Cada valor carrega a sua origem, para separar o que é firme do que é estimativa:
  faturado        NF emitida (lançamento do tipo faturado)
  bm_aprovado     BM aprovado/liberado ainda sem NF lançada — firme, vira NF
  bm_em_aprovacao BM em rascunho, revisão interna ou com o cliente — provável
  projecao        projeção lançada à mão (estimativa)
  projecao_a_reprogramar  parte da projeção que o BM do mês não cobriu (soma, mas pede reprogramação)

O BM do mês abate a projeção pelo valor (D23): a parte coberta vira "substituída" e não soma; a sobra fica no
mês como "a reprogramar". BM em rascunho não abate e não soma (aparece só como informação).
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.conf import settings

from dominio import calculos as calc
from faturamento.models import Lancamento
from medicoes import servicos as bm_servicos
from medicoes.models import BM

ZERO = Decimal("0")
ORIGENS = [
    ("faturado", "Faturado (NF emitida)"),
    ("bm_aprovado", "BM aprovado, NF a emitir"),
    ("bm_em_aprovacao", "BM em aprovação"),
    ("projecao", "Projeção"),
    ("projecao_a_reprogramar", "Projeção a reprogramar"),
]
FIRMES = {"faturado", "bm_aprovado"}
NAO_SOMAM = {"projecao_substituida", "bm_rascunho"}
ROTULO = dict(ORIGENS) | {"projecao_substituida": "Projeção substituída pelo BM",
                          "bm_rascunho": "BM em rascunho (não soma; vale a projeção)"}


def dia_nf():
    return int(getattr(settings, "DIA_NF_PADRAO", 25))


def mes(d: date) -> date:
    return d.replace(day=1)


def somar_meses(d: date, n: int) -> date:
    a, m = divmod(d.month - 1 + n, 12)
    return date(d.year + a, m + 1, 1)


@dataclass
class Linha:
    contrato: object
    origem: str
    competencia: date
    descricao: str
    faturamento: Decimal
    recebimento: Decimal
    data_recebimento: date
    ref: object = None  # Lancamento ou BM
    recebido: bool = False

    @property
    def rotulo(self):
        return ROTULO[self.origem]

    @property
    def firme(self):
        return self.origem in FIRMES

    @property
    def soma(self):
        return self.origem not in NAO_SOMAM


def _prazo(contrato):
    cond = getattr(contrato, "condicoes", None)
    return (cond.prazo_dias if cond else 30), (cond.dias_pagamento if cond else [])


def data_recebimento(contrato, competencia, data_nf=None):
    prazo, dias = _prazo(contrato)
    base = data_nf or competencia.replace(day=min(dia_nf(), 28))
    return calc.vencimento(base, prazo, dias)


def linhas_do_contrato(contrato):
    linhas = []
    bms = list(contrato.bms.exclude(status__in=(BM.Status.DEVOLVIDO, BM.Status.ESTORNADO)))
    nfs_de_bm = {}  # bm_id -> soma das NFs lançadas
    for l in contrato.lancamentos.filter(tipo=Lancamento.Tipo.FATURADO).exclude(bm=None):
        nfs_de_bm[l.bm_id] = nfs_de_bm.get(l.bm_id, ZERO) + l.valor_nf

    # Valor que cada mês já tem em BM (fora rascunho): é o que abate a projeção daquele mês.
    cobertura = defaultdict(lambda: ZERO)
    for b in bms:
        if b.status == BM.Status.RASCUNHO:
            origem, valor = "bm_rascunho", bm_servicos.resumo_financeiro(b).liquido
        elif b.pk in nfs_de_bm:
            cobertura[mes(b.competencia)] += nfs_de_bm[b.pk]
            continue  # a NF já está nas linhas de faturado
        elif b.status in BM.APROVADOS:
            origem, valor = "bm_aprovado", b.liquido or ZERO
        else:
            origem, valor = "bm_em_aprovacao", bm_servicos.resumo_financeiro(b).liquido
        valor = calc.dinheiro(valor)
        if origem != "bm_rascunho":
            cobertura[mes(b.competencia)] += valor
        linhas.append(Linha(contrato, origem, mes(b.competencia), f"{b.rotulo} · {b.get_status_display().lower()}",
                            valor, valor, data_recebimento(contrato, mes(b.competencia)), b))
    meses_com_bm = {mes(b.competencia) for b in bms if b.status != BM.Status.RASCUNHO}

    for l in contrato.lancamentos.select_related("bm").order_by("competencia", "id"):
        fat, receber = calc.dinheiro(l.valor_nf), calc.dinheiro(l.valor_receber)
        quando = l.recebido_em or l.data_recebimento or data_recebimento(contrato, l.competencia, l.data_nf)
        m = mes(l.competencia)
        if l.tipo == Lancamento.Tipo.FATURADO:
            linhas.append(Linha(contrato, "faturado", m, l.descricao, fat, receber, quando, l, bool(l.recebido_em)))
            continue
        if m not in meses_com_bm:
            linhas.append(Linha(contrato, "projecao", m, l.descricao, fat, receber, quando, l))
            continue
        coberto = min(fat, cobertura[m])
        cobertura[m] -= coberto
        rec_coberto = calc.dinheiro(receber * coberto / fat) if fat else ZERO
        if coberto:
            linhas.append(Linha(contrato, "projecao_substituida", m, l.descricao, coberto, rec_coberto, quando, l))
        if fat - coberto:
            linhas.append(Linha(contrato, "projecao_a_reprogramar", m, f"{l.descricao} · não coberta pelo BM do mês",
                                fat - coberto, receber - rec_coberto, quando, l))
    return sorted(linhas, key=lambda x: (x.competencia, x.origem))


@dataclass
class Previsao:
    meses: list
    linhas_contrato: list  # [(contrato, {mes|"antes"|"depois": [Linha]})]
    totais: dict  # origem -> {chave: valor}
    visao: str

    def chaves(self):
        return ["antes"] + self.meses + ["depois"]


def montar(contratos, inicio: date, n_meses: int = 7, visao: str = "faturamento") -> Previsao:
    meses = [somar_meses(mes(inicio), i) for i in range(n_meses)]
    primeiro, ultimo = meses[0], meses[-1]

    def chave(linha):
        d = linha.competencia if visao == "faturamento" else mes(linha.data_recebimento)
        return "antes" if d < primeiro else "depois" if d > ultimo else d

    tabela, totais = [], defaultdict(lambda: defaultdict(lambda: ZERO))
    for c in contratos:
        celulas = defaultdict(list)
        for ln in linhas_do_contrato(c):
            k = chave(ln)
            celulas[k].append(ln)
            if ln.soma:
                totais[ln.origem][k] += ln.faturamento if visao == "faturamento" else ln.recebimento
        tabela.append((c, celulas))
    return Previsao(meses, tabela, totais, visao)


def valor(linhas, visao):
    return sum((l.faturamento if visao == "faturamento" else l.recebimento for l in linhas if l.soma), ZERO)
