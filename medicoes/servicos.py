"""Regras do boletim de medição. As views só chamam estas funções.

Fluxo: rascunho › revisão interna › enviado ao cliente › aprovado / parcial / devolvido › liberado.
BM aprovado é imutável; correção por estorno, que gera nova revisão.
"""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Max, Sum

from contratos.models import ItemContrato
from core.permissoes import exigir
from dominio import calculos as calc
from dominio.calculos import RegraViolada
from contratos.models import BlocoFaturamento
from medicoes.models import BM, BMBloco, BMEvento, BMItem

S = BM.Status


class ErrosDeMedicao(RegraViolada):
    def __init__(self, erros: dict):
        self.erros = erros
        super().__init__(f"{len(erros)} item(ns) com medição inválida.")


# --------------------------------------------------------------------------- leitura

def folhas(revisao):
    itens = list(revisao.itens.all())
    pais = {i.pai_id for i in itens if i.pai_id}
    for i in itens:
        i._eh_folha = i.pk not in pais
    return [i for i in itens if i._eh_folha]


def anteriores_por_item(bm) -> dict:
    """Medida e valor aceitos acumulados até o BM anterior (só BMs aprovados contam)."""
    linhas = (BMItem.objects
              .filter(bm__contrato=bm.contrato, bm__status__in=BM.APROVADOS, bm__numero__lt=bm.numero)
              .values("item_id")
              .annotate(medida=Sum("medida_aceita"), valor=Sum("valor_aceito")))
    return {l["item_id"]: (l["medida"] or Decimal("0"), l["valor"] or Decimal("0")) for l in linhas}


def blocos_do_contrato(contrato):
    """Blocos de faturamento; o primeiro próprio é o principal (recebe descontos sem dono)."""
    return list(contrato.blocos.select_related("empresa").order_by("ordem", "id"))


def bloco_principal(blocos):
    return next((b for b in blocos if not b.direto), blocos[0] if blocos else None)


def fonte_adiantamento(bloco, blocos):
    """De qual adiantamento o bloco amortiza. Faturamento direto sem adiantamento próprio usa o do
    bloco principal (caso Josapar: amortização sobre a medição total, inclusive o direto)."""
    principal = bloco_principal(blocos)
    if bloco.direto and not bloco.valor_adiantamento and principal is not None:
        return principal
    return bloco


def saldo_a_amortizar(bm, bloco, blocos=None) -> Decimal:
    """Adiantamento ainda não amortizado até o BM anterior, na fonte do bloco."""
    blocos = blocos if blocos is not None else blocos_do_contrato(bm.contrato)
    fonte = fonte_adiantamento(bloco, blocos)
    membros = [b.pk for b in blocos if fonte_adiantamento(b, blocos).pk == fonte.pk]
    amortizado = (BMBloco.objects.filter(bm__contrato=bm.contrato, bm__status__in=BM.APROVADOS,
                                         bm__numero__lt=bm.numero, bloco_id__in=membros)
                  .aggregate(t=Sum("amortizacao"))["t"] or Decimal("0"))
    return calc.dinheiro(fonte.valor_adiantamento - amortizado)


@dataclass
class Totais:
    proposto: Decimal
    aceito: Decimal | None
    glosa: Decimal


def totais(bm) -> Totais:
    agg = bm.itens.aggregate(p=Sum("valor_atual"), a=Sum("valor_aceito"), g=Sum("glosa"))
    return Totais(calc.dinheiro(agg["p"] or 0), calc.dinheiro(agg["a"]) if agg["a"] is not None else None,
                  calc.dinheiro(agg["g"] or 0))


@dataclass
class FechamentoBloco:
    bloco: BlocoFaturamento
    resumo: calc.ResumoBloco


def fechamento_blocos(bm, usar_aceito: bool | None = None) -> list[FechamentoBloco]:
    """Medição, retenção e amortização de cada bloco. BM aprovado: valores congelados."""
    blocos = blocos_do_contrato(bm.contrato)
    if bm.medicao_aprovada is not None and usar_aceito is None:
        congelados = {b.bloco_id: b for b in bm.blocos_resumo.all()}
        return [FechamentoBloco(b, calc.ResumoBloco(c.medicao, c.retencao, c.amortizacao, b.direto))
                for b in blocos if (c := congelados.get(b.pk))]
    campo = "valor_aceito" if usar_aceito else "valor_atual"
    principal = bloco_principal(blocos)
    por_bloco = dict(bm.itens.values_list("item__bloco_id").annotate(t=Sum(campo)))
    sem_bloco = por_bloco.pop(None, None) or Decimal("0")
    saldos = {}  # saldo de adiantamento por fonte, consumido na ordem dos blocos
    resultado = {}
    for b in sorted(blocos, key=lambda x: (x is not principal, x.ordem, x.pk)):
        fonte = fonte_adiantamento(b, blocos)
        if fonte.pk not in saldos:
            saldos[fonte.pk] = saldo_a_amortizar(bm, b, blocos)
        medicao = (por_bloco.get(b.pk) or Decimal("0")) + (sem_bloco if b is principal else Decimal("0"))
        r = calc.resumo_bloco(medicao, b.pct_retencao, b.pct_amortizacao, saldos[fonte.pk], direto=b.direto)
        saldos[fonte.pk] -= r.amortizacao
        resultado[b.pk] = FechamentoBloco(b, r)
    return [resultado[b.pk] for b in blocos]


def resumo_financeiro(bm) -> calc.ResumoBM:
    """Aprovado: valores congelados. Em andamento: calculado sobre o proposto."""
    if bm.medicao_aprovada is not None:
        fechamento = fechamento_blocos(bm)
        fd = sum((f.resumo.medicao for f in fechamento if f.resumo.direto), Decimal("0"))
        return calc.ResumoBM(bm.medicao_aprovada, bm.desconto_direto, bm.retencao or 0, bm.amortizacao or 0,
                             calc.dinheiro(fd))
    return calc.consolidar([f.resumo for f in fechamento_blocos(bm, usar_aceito=False)], bm.desconto_direto)


def a_receber_por_empresa(bm, fechamento=None) -> list[tuple[str, Decimal]]:
    """Quanto cada empresa recebe neste BM. Descontos do faturamento direto e o desconto direto
    (NFs de terceiros) entram na NF da empresa principal."""
    fechamento = fechamento if fechamento is not None else fechamento_blocos(bm)
    blocos = [f.bloco for f in fechamento]
    principal = bloco_principal(blocos)
    nome_principal = (principal.empresa.nome if principal and principal.empresa else
                      principal.nome if principal else "Empresa")
    contas: dict[str, Decimal] = {}
    for f in fechamento:
        dono = (f.bloco.empresa.nome if f.bloco.empresa and not f.bloco.direto else nome_principal)
        contas[dono] = contas.get(dono, Decimal("0")) + f.resumo.a_receber
    contas[nome_principal] = contas.get(nome_principal, Decimal("0")) - bm.desconto_direto
    return [(nome, calc.dinheiro(v)) for nome, v in contas.items()]


@dataclass
class LinhaGrade:
    bm_item: BMItem
    item: ItemContrato
    anterior_medida: Decimal
    anterior_valor: Decimal

    @property
    def acumulado_valor(self):
        valor = self.bm_item.valor_aceito if self.bm_item.valor_aceito is not None else self.bm_item.valor_atual
        return calc.dinheiro(self.anterior_valor + valor)

    @property
    def acumulado_medida(self):
        medida = self.bm_item.medida_aceita if self.bm_item.medida_aceita is not None else self.bm_item.medida_atual
        return self.anterior_medida + medida

    @property
    def residual(self):
        return calc.dinheiro(self.item.valor - self.acumulado_valor)

    @property
    def pct_acumulado(self):
        return (self.acumulado_valor / self.item.valor * 100) if self.item.valor else Decimal("0")

    @property
    def saldo_medida(self):
        return self.item.capacidade() - self.anterior_medida


def grade(bm):
    """Linhas do BM agrupadas por pacote (pai do item), na ordem da EAP."""
    anteriores = anteriores_por_item(bm)
    linhas = []
    for bi in bm.itens.select_related("item", "item__pai").order_by("item__ordem"):
        med, val = anteriores.get(bi.item_id, (Decimal("0"), Decimal("0")))
        linhas.append(LinhaGrade(bi, bi.item, med, val))
    grupos = defaultdict(list)
    ordem = []
    for linha in linhas:
        chave = linha.item.pai
        if chave not in grupos:
            ordem.append(chave)
        grupos[chave].append(linha)
    return [(pai, grupos[pai]) for pai in ordem]


# --------------------------------------------------------------------------- escrita

def _evento(bm, de, para, usuario, comentario=""):
    BMEvento.objects.create(bm=bm, de_status=de, para_status=para, usuario=usuario, comentario=comentario)


@transaction.atomic
def criar_bm(contrato, competencia, usuario, periodo_inicio=None, periodo_fim=None):
    exigir(usuario, "elaborar_bm")
    # Trava a linha do contrato: duas criações simultâneas esperam uma pela outra.
    type(contrato).objects.select_for_update().filter(pk=contrato.pk).first()
    if contrato.bms.filter(status__in=BM.ABERTOS).exists():
        raise RegraViolada("Já existe um BM em andamento neste contrato. Conclua ou devolva antes de abrir outro.")
    revisao = contrato.revisao_vigente()
    if revisao is None:
        raise RegraViolada("O contrato ainda não tem itens aprovados. Importe a EAP antes de medir.")
    numero = (contrato.bms.aggregate(m=Max("numero"))["m"] or 0) + 1
    try:
        with transaction.atomic():
            bm = BM.objects.create(contrato=contrato, numero=numero, competencia=competencia.replace(day=1),
                                   periodo_inicio=periodo_inicio, periodo_fim=periodo_fim)
    except IntegrityError:
        raise RegraViolada("Outro BM acabou de ser aberto neste contrato. Atualize a página.")
    BMItem.objects.bulk_create([BMItem(bm=bm, item=i) for i in folhas(revisao)])
    _evento(bm, "", S.RASCUNHO, usuario, "BM criado")
    return bm


@transaction.atomic
def salvar_avanco(bm, medidas: dict, usuario, versao=None, desconto_direto=None, modo="periodo",
                  observacoes: dict | None = None):
    """Grava o avanço por item. Recusa tudo se algum item passar do saldo.

    modo "periodo": a medida é o quanto avançou no período.
    modo "acumulado": a medida é onde o item está agora (ex.: 60% fabricado); o período é calculado
    tirando o que já foi medido nos BMs aprovados.
    """
    exigir(usuario, "elaborar_bm")
    bm = BM.objects.select_for_update().select_related("contrato").get(pk=bm.pk)
    if not bm.editavel:
        raise RegraViolada("Só BM em rascunho pode ser editado. Aprovado só muda por estorno.")
    if versao not in (None, "") and str(versao) != str(bm.versao):
        raise RegraViolada("Outra pessoa salvou este BM enquanto você editava. Recarregue a página.")
    anteriores = anteriores_por_item(bm)
    observacoes = observacoes or {}
    erros, alterados = {}, []
    for bi in bm.itens.select_related("item"):
        item = bi.item
        ant_medida, ant_valor = anteriores.get(bi.item_id, (Decimal("0"), Decimal("0")))
        mudou = False
        if bi.item_id in medidas:
            bruto = medidas[bi.item_id]
            try:
                if modo == "acumulado":
                    acumulado = ant_medida if bruto in (None, "") else calc.quantidade(bruto)
                    if acumulado < ant_medida:
                        unidade = "%" if item.criterio == item.Criterio.PERCENTUAL else ""
                        raise RegraViolada(f"Acumulado menor que o já medido ({ant_medida.normalize()}{unidade}). "
                                           "Para reduzir, estorne o BM anterior.")
                    medida = calc.quantidade(acumulado - ant_medida)
                else:
                    medida = calc.quantidade(bruto or 0)
                calc.validar_saldo(item.criterio, item.quantidade, ant_medida, medida)
            except RegraViolada as e:
                erros[bi.item_id] = str(e)
                continue
            except Exception:
                erros[bi.item_id] = "Número inválido."
                continue
            valor = calc.valor_medido_item(item.criterio, medida, item.preco_unitario, item.valor)
            if medida and ant_medida + medida == item.capacidade():
                valor = calc.dinheiro(item.valor - ant_valor)  # última medição fecha o item sem sobra de centavos
            if medida != bi.medida_atual or valor != bi.valor_atual:
                bi.medida_atual, bi.valor_atual = medida, valor
                mudou = True
        if bi.item_id in observacoes:
            obs = (observacoes[bi.item_id] or "").strip()[:300]
            if obs != bi.observacao:
                bi.observacao = obs
                mudou = True
        if mudou:
            alterados.append(bi)
    if erros:
        raise ErrosDeMedicao(erros)
    for bi in alterados:
        bi.save()
    if desconto_direto is not None:
        dd = calc.dinheiro(desconto_direto)
        if dd < 0:
            raise RegraViolada("Desconto direto não pode ser negativo.")
        bm.desconto_direto = dd
    bm.versao += 1
    bm.save()
    return bm


def _nova_revisao(bm, usuario, motivo):
    nova = BM.objects.create(contrato=bm.contrato, numero=bm.numero,
                             revisao=(bm.contrato.bms.filter(numero=bm.numero).aggregate(m=Max("revisao"))["m"] or 0) + 1,
                             origem=bm, competencia=bm.competencia, periodo_inicio=bm.periodo_inicio,
                             periodo_fim=bm.periodo_fim, desconto_direto=bm.desconto_direto)
    BMItem.objects.bulk_create([BMItem(bm=nova, item_id=bi.item_id, medida_atual=bi.medida_atual,
                                       valor_atual=bi.valor_atual, observacao=bi.observacao)
                                for bi in bm.itens.all()])
    _evento(nova, "", S.RASCUNHO, usuario, f"Nova revisão do {bm.rotulo}: {motivo}")
    return nova


TRANSICOES = {
    # ação: (permissão, status de origem, status de destino)
    "enviar_revisao": ("elaborar_bm", {S.RASCUNHO}, S.REVISAO),
    "devolver_rascunho": ("revisar_bm", {S.REVISAO}, S.RASCUNHO),
    "enviar_cliente": ("revisar_bm", {S.REVISAO}, S.ENVIADO),
    "aprovar": ("registrar_resposta_cliente", {S.ENVIADO}, None),
    "devolver": ("registrar_resposta_cliente", {S.ENVIADO}, S.DEVOLVIDO),
    "liberar": ("liberar_bm", {S.APROVADO, S.PARCIAL}, S.LIBERADO),
    "estornar": ("estornar_bm", {S.APROVADO, S.PARCIAL, S.LIBERADO}, S.ESTORNADO),
}


@transaction.atomic
def transicionar(bm, acao, usuario, comentario="", aceitos: dict | None = None):
    """Muda o status pelo fluxo. Devolve (bm, nova_revisao ou None)."""
    if acao not in TRANSICOES:
        raise RegraViolada("Ação desconhecida.")
    permissao, origens, destino = TRANSICOES[acao]
    exigir(usuario, permissao)
    bm = BM.objects.select_for_update().select_related("contrato").get(pk=bm.pk)
    if bm.status not in origens:
        raise RegraViolada(f"Não é possível '{acao}' um BM com status {bm.get_status_display().lower()}.")
    de = bm.status
    nova = None

    if acao == "enviar_revisao" and totais(bm).proposto <= 0:
        raise RegraViolada("O BM está zerado. Lance o avanço antes de enviar.")

    if acao == "aprovar":
        aceitos = aceitos or {}
        algum_glosado = False
        for bi in bm.itens.all():
            aceito = calc.dinheiro(aceitos.get(bi.item_id, bi.valor_atual))
            bi.glosa = calc.glosa(bi.valor_atual, aceito)
            bi.valor_aceito = aceito
            bi.medida_aceita = (calc.quantidade(bi.medida_atual * aceito / bi.valor_atual)
                                if bi.valor_atual else Decimal("0"))
            algum_glosado = algum_glosado or bi.glosa > 0
            bi.save()
        destino = S.PARCIAL if algum_glosado else S.APROVADO
        fechamento = fechamento_blocos(bm, usar_aceito=True)
        for f in fechamento:
            BMBloco.objects.create(bm=bm, bloco=f.bloco, medicao=f.resumo.medicao, retencao=f.resumo.retencao,
                                   amortizacao=f.resumo.amortizacao, a_receber=f.resumo.a_receber)
        resumo = calc.consolidar([f.resumo for f in fechamento], bm.desconto_direto)
        bm.medicao_aprovada, bm.retencao = resumo.medicao, resumo.retencao
        bm.amortizacao, bm.liquido = resumo.amortizacao, resumo.liquido

    if acao in ("devolver", "estornar") and not comentario.strip():
        raise RegraViolada("Informe o motivo.")

    if acao == "estornar" and bm.contrato.bms.filter(numero__gt=bm.numero).exclude(
            status__in=(S.DEVOLVIDO, S.ESTORNADO)).exists():
        raise RegraViolada("Só o último BM pode ser estornado. Há BMs posteriores neste contrato.")

    bm.status = destino
    bm.save()
    _evento(bm, de, destino, usuario, comentario)
    if acao in ("devolver", "estornar"):
        nova = _nova_revisao(bm, usuario, comentario)
    return bm, nova
