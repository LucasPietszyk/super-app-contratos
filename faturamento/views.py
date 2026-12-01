from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from contratos.importacao import numero
from core.permissoes import contrato_ou_404, contratos_visiveis, exigir
from faturamento import servicos
from faturamento.models import Lancamento
from medicoes.models import BM


def _mes(texto, padrao):
    try:
        ano, m = (int(x) for x in texto.split("-")[:2])
        return date(ano, m, 1)
    except (ValueError, AttributeError):
        return padrao


@login_required
def previsao(request):
    exigir(request.user, "ver_previsao")
    visao = request.GET.get("visao", "faturamento")
    visao = visao if visao in ("faturamento", "recebimento") else "faturamento"
    hoje = date.today().replace(day=1)
    inicio = _mes(request.GET.get("inicio", ""), hoje)
    try:
        n = max(3, min(18, int(request.GET.get("meses", 7))))
    except ValueError:
        n = 7
    contratos = contratos_visiveis(request.user).select_related("cliente", "condicoes").exclude(status="encerrado")
    p = servicos.montar(contratos, inicio, n, visao)
    linhas = []
    for c, celulas in p.linhas_contrato:
        cel = []
        for k in p.chaves():
            itens = celulas.get(k, [])
            por_origem = {}
            for ln in itens:
                chave = ln.origem
                v = ln.faturamento if visao == "faturamento" else ln.recebimento
                if not v:
                    continue  # ex.: liberação de retenção não tem NF, só recebimento
                por_origem.setdefault(chave, [0, []])
                por_origem[chave][0] += v
                por_origem[chave][1].append(ln)
            cel.append({"total": servicos.valor(itens, visao), "partes": por_origem})
        total = sum((x["total"] for x in cel[1:-1]), 0)
        linhas.append({"c": c, "cel": cel, "total": total})
    chaves = p.chaves()
    totais = []
    for origem, rotulo in servicos.ORIGENS:
        vals = [p.totais[origem].get(k, 0) for k in chaves]
        totais.append({"origem": origem, "rotulo": rotulo, "vals": vals, "periodo": sum(vals[1:-1], 0)})
    firme = [sum(t["vals"][i] for t in totais if t["origem"] in servicos.FIRMES) for i in range(len(chaves))]
    geral = [sum(t["vals"][i] for t in totais) for i in range(len(chaves))]
    barras = []
    maximo = max(geral[1:-1] or [0]) or 1
    for i, m in enumerate(p.meses, start=1):
        partes = [(t["origem"], t["vals"][i], float(t["vals"][i]) / float(maximo) * 100) for t in totais]
        barras.append({"mes": m, "partes": partes, "total": geral[i]})
    return render(request, "faturamento/previsao.html", {
        "p": p, "linhas": linhas, "totais": totais, "firme": firme, "geral": geral, "chaves": chaves,
        "visao": visao, "inicio": inicio, "n": n, "barras": barras, "origens": servicos.ORIGENS,
        "periodo_firme": sum(firme[1:-1], 0), "periodo_geral": sum(geral[1:-1], 0)})


@login_required
@require_POST
def lancar(request, contrato_pk):
    contrato = contrato_ou_404(request.user, contrato_pk)
    exigir(request.user, "lancar_faturamento")
    volta = f"/contratos/{contrato.pk}/?aba=faturamento"
    try:
        tipo = request.POST.get("tipo", Lancamento.Tipo.PROJECAO)
        if tipo not in Lancamento.Tipo.values:
            raise ValueError("Tipo inválido.")
        competencia = _mes(request.POST.get("competencia", ""), None)
        if competencia is None:
            raise ValueError("Informe o mês.")
        valor = numero(request.POST.get("valor_nf", "0"))
        if valor < 0:
            raise ValueError("Valor não pode ser negativo.")
        data_nf = None
        if request.POST.get("data_nf"):
            data_nf = date.fromisoformat(request.POST["data_nf"])
        with transaction.atomic():
            bm = None
            if request.POST.get("bm"):
                # Trava o BM: duas NFs lançadas ao mesmo tempo não passam pela checagem juntas.
                bm = BM.objects.select_for_update().filter(pk=request.POST["bm"], contrato=contrato).first()
                if bm is None:
                    raise Http404()
                if tipo != Lancamento.Tipo.FATURADO:
                    raise ValueError("Só NF emitida (faturado) pode ser ligada a um BM.")
                if bm.status != BM.Status.LIBERADO:
                    raise ValueError(f"O {bm.rotulo} está {bm.get_status_display().lower()}: "
                                     "só BM liberado para faturamento recebe NF.")
                if bm.lancamentos.filter(tipo=Lancamento.Tipo.FATURADO).exists():
                    raise ValueError(f"O {bm.rotulo} já tem NF lançada.")
            _criar_lancamento(request, contrato, tipo, competencia, valor, bm, data_nf)
    except (ValueError, TypeError) as e:
        messages.error(request, str(e) or "Confira os valores.")
        return redirect(volta)
    messages.success(request, "Lançamento registrado.")
    return redirect(volta)


def _criar_lancamento(request, contrato, tipo, competencia, valor, bm, data_nf):
    Lancamento.objects.create(
        contrato=contrato, tipo=tipo, competencia=competencia,
        descricao=(request.POST.get("descricao", "").strip() or ("NF" if tipo == "faturado" else "Projeção"))[:200],
        valor_nf=valor, descontos=numero(request.POST.get("descontos", "0")),
        obs_descontos=request.POST.get("obs_descontos", "").strip()[:200], bm=bm,
        numero_nf=request.POST.get("numero_nf", "").strip()[:30], data_nf=data_nf)


@login_required
@require_POST
def excluir(request, pk):
    lanc = Lancamento.objects.filter(pk=pk).select_related("contrato").first()
    if lanc is None:
        raise Http404()
    contrato = contrato_ou_404(request.user, lanc.contrato_id)
    exigir(request.user, "lancar_faturamento")
    if lanc.tipo != Lancamento.Tipo.PROJECAO:
        messages.error(request, "NF emitida não se apaga aqui; corrija pelo cancelamento da NF.")
    else:
        lanc.delete()
        messages.success(request, "Projeção removida.")
    return redirect(f"/contratos/{contrato.pk}/?aba=faturamento")
