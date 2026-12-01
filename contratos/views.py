from collections import defaultdict
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from contratos import importacao
from contratos.models import BlocoFaturamento, Contrato, EmpresaFaturadora
from contratos.indicadores import indicadores
from core.models import AuditLog
from core.permissoes import contrato_ou_404, contratos_visiveis, exigir, pode
from dominio.calculos import RegraViolada
from medicoes.models import BM, BMItem

ABAS = [("resumo", "Resumo"), ("itens", "Itens"), ("bm", "BM"), ("faturamento", "Faturamento"),
        ("custos", "Custos"), ("aditivos", "Aditivos"), ("documentos", "Documentos"), ("historico", "Histórico")]
EM_BREVE = {"custos": "Etapa 4 — orçamento, realizado, compromissos e EAC.",
            "aditivos": "Etapa 2 (P2) — aditivos e pleitos.",
            "documentos": "Etapa 1 (próxima entrega) — anexos do contrato e evidências."}


@login_required
def lista(request):
    status = request.GET.get("status", "")
    qs = contratos_visiveis(request.user).select_related("cliente")
    if status:
        qs = qs.filter(status=status)
    linhas = [(c, indicadores(c)) for c in qs]
    return render(request, "contratos/lista.html", {"linhas": linhas, "status": status})


def _arvore(contrato):
    """Itens da revisão vigente com medido acumulado e residual; pacotes somam os filhos."""
    revisao = contrato.revisao_vigente()
    if not revisao:
        return [], None
    itens = list(revisao.itens.order_by("ordem"))
    medido = dict(BMItem.objects.filter(bm__contrato=contrato, bm__status__in=BM.APROVADOS)
                  .values_list("item_id").annotate(t=Sum("valor_aceito")))
    filhos = defaultdict(list)
    for i in itens:
        filhos[i.pai_id].append(i)

    def total(i):
        if not filhos[i.pk]:
            return i.valor, medido.get(i.pk) or Decimal("0")
        v = m = Decimal("0")
        for f in filhos[i.pk]:
            fv, fm = total(f)
            v, m = v + fv, m + fm
        return v, m

    linhas = []
    for i in itens:
        v, m = total(i)
        linhas.append({"item": i, "folha": not filhos[i.pk], "valor": v, "medido": m, "residual": v - m,
                       "pct": (m / v * 100) if v else Decimal("0")})
    return linhas, revisao


@login_required
def detalhe(request, pk):
    contrato = contrato_ou_404(request.user, pk)
    aba = request.GET.get("aba", "resumo")
    if aba not in dict(ABAS):
        aba = "resumo"
    ctx = {"c": contrato, "aba": aba, "abas": ABAS, "em_breve": EM_BREVE.get(aba),
           "ind": indicadores(contrato), "ver_margem": pode(request.user, "ver_margem"),
           "condicoes": getattr(contrato, "condicoes", None) if pode(request.user, "ver_condicoes") else None}
    ctx["blocos"] = list(contrato.blocos.select_related("empresa"))
    if aba == "itens":
        ctx["arvore"], ctx["revisao"] = _arvore(contrato)
        ctx["empresas"] = EmpresaFaturadora.objects.filter(organizacao=contrato.organizacao, ativa=True)
        ctx["pode_mover_pacote"] = not contrato.bms.exists()
        ctx["tipos_bloco"] = BlocoFaturamento.Tipo.choices
    if aba in ("bm", "resumo"):
        ctx["bms"] = contrato.bms.order_by("-numero", "-revisao")
        ctx["bm_aberto"] = contrato.bms.filter(status__in=BM.ABERTOS).first()
    if aba == "faturamento":
        from faturamento.servicos import linhas_do_contrato
        ctx["linhas_fat"] = linhas_do_contrato(contrato)
        ctx["bms_sem_nf"] = [b for b in contrato.bms.filter(status=BM.Status.LIBERADO).order_by("-numero")
                             if not b.lancamentos.filter(tipo="faturado").exists()]
        ctx["tot_fat"] = {
            "faturado": sum((l.faturamento for l in ctx["linhas_fat"] if l.origem == "faturado"), Decimal("0")),
            "firme": sum((l.faturamento for l in ctx["linhas_fat"] if l.firme), Decimal("0")),
            "projecao": sum((l.faturamento for l in ctx["linhas_fat"] if l.origem in ("projecao", "projecao_a_reprogramar", "bm_em_aprovacao")),
                            Decimal("0")),
        }
    if aba == "historico":
        ctx["logs"] = AuditLog.objects.filter(contrato_id=contrato.pk).select_related("usuario")[:200]
    if aba == "resumo":
        ctx["membros"] = contrato.membros.select_related("usuario", "usuario__perfil")
    return render(request, "contratos/detalhe.html", ctx)


@login_required
def importar_eap(request, pk):
    contrato = contrato_ou_404(request.user, pk)
    exigir(request.user, "importar_eap")
    if request.method == "POST" and request.FILES.get("arquivo"):
        arquivo = request.FILES["arquivo"]
        if not arquivo.name.lower().endswith((".xlsx", ".xlsm")):
            messages.error(request, "Envie uma planilha .xlsx ou .xlsm.")
        else:
            try:
                cabecalho, linhas = importacao.ler_planilha(arquivo)
            except Exception:
                messages.error(request, "Não foi possível ler a planilha. Confira se é um arquivo do Excel válido.")
            else:
                request.session[f"eap_{pk}"] = {"arquivo": arquivo.name, "cabecalho": cabecalho, "linhas": linhas,
                                                "mapa": importacao.mapear_auto(cabecalho)}
                return redirect("previa_eap", pk=pk)
    return render(request, "contratos/importar.html", {"c": contrato, "tem_bm": contrato.bms.exists()})


@login_required
def previa_eap(request, pk):
    contrato = contrato_ou_404(request.user, pk)
    exigir(request.user, "importar_eap")
    dados = request.session.get(f"eap_{pk}")
    if not dados:
        return redirect("importar_eap", pk=pk)
    if request.method == "POST":
        mapa = {}
        for campo in importacao.CAMPOS:
            v = request.POST.get(f"col_{campo}", "")
            if v != "":
                mapa[campo] = int(v)
        dados["mapa"] = mapa
        request.session[f"eap_{pk}"] = dados
        previa = importacao.analisar(dados["linhas"], mapa, contrato.valor_bruto)
        if request.POST.get("acao") == "confirmar":
            try:
                revisao = importacao.gravar(contrato, previa, request.POST.get("justificativa", ""))
            except RegraViolada as e:
                messages.error(request, str(e))
            else:
                del request.session[f"eap_{pk}"]
                messages.success(request, f"{len(previa.itens)} itens importados na revisão {revisao.numero}.")
                return redirect(f"/contratos/{pk}/?aba=itens")
    previa = importacao.analisar(dados["linhas"], dados["mapa"], contrato.valor_bruto)
    return render(request, "contratos/previa.html", {
        "c": contrato, "dados": dados, "previa": previa, "campos": importacao.CAMPOS,
        "obrigatorios": importacao.OBRIGATORIOS, "justificativa": request.POST.get("justificativa", "")})


@require_GET
@login_required
def api_resumo(request, pk):
    """Resumo do contrato em JSON. Custo e margem só saem para quem pode ver (T15)."""
    contrato = contrato_ou_404(request.user, pk)
    ind = indicadores(contrato)
    dados = {"codigo": contrato.codigo, "titulo": contrato.titulo, "cliente": str(contrato.cliente),
             "valor_vigente": str(ind.vigente), "medido_aprovado": str(ind.medido),
             "residual_a_medir": str(ind.residual_a_medir), "liberado_liquido": str(ind.liberado_liquido),
             "bms_abertos": ind.bms_abertos}
    if pode(request.user, "ver_margem"):
        dados.update({"custo_orcado": str(ind.custo_orcado), "resultado_orcado": str(ind.resultado_orcado),
                      "margem_orcada": str(ind.margem_orcada)})
    return JsonResponse(dados)


@login_required
@require_POST
def configurar_faturamento(request, pk):
    """Empresas que faturam o contrato: blocos, adiantamento, retenção, pacotes e assinaturas."""
    contrato = contrato_ou_404(request.user, pk)
    exigir(request.user, "editar_contrato")
    from django.db import transaction
    try:
        with transaction.atomic():
            Contrato.objects.select_for_update().filter(pk=contrato.pk).first()  # serializa com a criação de BM
            nova = request.POST.get("nova_empresa", "").strip()
            if nova:
                EmpresaFaturadora.objects.get_or_create(organizacao=contrato.organizacao, nome=nova[:200])
            empresas = {str(e.pk): e for e in EmpresaFaturadora.objects.filter(organizacao=contrato.organizacao)}
            for b in contrato.blocos.all():
                if f"b{b.pk}_nome" not in request.POST:
                    continue  # bloco não veio no formulário: fica como está
                if request.POST.get(f"b{b.pk}_remover") and not b.itens.exists() and not b.bms.exists():
                    b.delete()
                    continue
                b.nome = request.POST.get(f"b{b.pk}_nome", b.nome).strip()[:120] or b.nome
                b.tipo = request.POST.get(f"b{b.pk}_tipo", b.tipo)
                b.empresa = empresas.get(request.POST.get(f"b{b.pk}_empresa", "")) if b.tipo == "proprio" else None
                b.valor_adiantamento = importacao.numero(request.POST.get(f"b{b.pk}_adiantamento", "0"))
                b.pct_amortizacao = importacao.numero(request.POST.get(f"b{b.pk}_amortizacao", "0"))
                b.pct_retencao = importacao.numero(request.POST.get(f"b{b.pk}_retencao", "0"))
                b.rotulo_retencao = (request.POST.get(f"b{b.pk}_rotulo", "") or b.rotulo_retencao).strip()[:80]
                b.full_clean(exclude=["contrato"])
                b.save()
            novo_nome = request.POST.get("novo_bloco", "").strip()
            if novo_nome:
                tipo = request.POST.get("novo_tipo", "proprio")
                empresa = empresas.get(request.POST.get("novo_empresa", "")) if tipo == "proprio" else None
                if tipo == "proprio" and empresa is None:
                    raise RegraViolada("Escolha a empresa que emite a NF do novo bloco.")
                BlocoFaturamento.objects.create(contrato=contrato, nome=novo_nome[:120], tipo=tipo, empresa=empresa,
                                                ordem=(contrato.blocos.count() + 1))
            blocos = {str(b.pk): b for b in contrato.blocos.all()}
            mudou_pacote = False
            for chave, valor in request.POST.items():
                if not chave.startswith("pacote_") or valor not in blocos:
                    continue
                item = contrato.itens_vigentes().filter(pk=int(chave[7:])).first()
                if item is None or item.bloco_id == int(valor):
                    continue
                if contrato.bms.exists():
                    raise RegraViolada("O contrato já tem BM: mudar um pacote de empresa agora só por aditivo.")
                for it in contrato.itens_vigentes().filter(codigo__startswith=item.codigo):
                    if it.pk == item.pk or it.codigo.startswith(item.codigo + "."):
                        it.bloco = blocos[valor]
                        it.save()
                mudou_pacote = True
            for campo in ("local", "assinatura_empresa", "assinatura_cliente"):
                if campo in request.POST:
                    setattr(contrato, campo, request.POST[campo].strip()[:120])
            contrato.save()
    except (RegraViolada, ValueError) as e:
        messages.error(request, str(e))
    except Exception as e:  # ValidationError do full_clean
        messages.error(request, "Confira os valores: " + "; ".join(getattr(e, "messages", [str(e)])))
    else:
        messages.success(request, "Faturamento do contrato atualizado." + (" Pacotes movidos." if mudou_pacote else ""))
    return redirect(f"/contratos/{pk}/?aba=itens")

