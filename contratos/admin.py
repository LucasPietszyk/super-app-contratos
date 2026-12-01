from django import forms
from django.contrib import admin

from contratos.models import (BlocoFaturamento, Cliente, CondicaoComercial, Contrato, ContratoMembro,
                              ContratoRevisao, EmpresaFaturadora, ItemContrato)


class EmpresaForm(forms.ModelForm):
    arquivo_logo = forms.FileField(label="Logo (PNG ou JPG)", required=False,
                                   help_text="Aparece no cabeçalho do BM desta empresa.")

    class Meta:
        model = EmpresaFaturadora
        fields = ("organizacao", "nome", "cnpj", "ativa")

    def clean_arquivo_logo(self):
        f = self.cleaned_data.get("arquivo_logo")
        if f and f.content_type not in ("image/png", "image/jpeg"):
            raise forms.ValidationError("Envie PNG ou JPG.")
        if f and f.size > 2 * 1024 * 1024:
            raise forms.ValidationError("Logo com até 2 MB.")
        return f

    def save(self, commit=True):
        empresa = super().save(commit=False)
        f = self.cleaned_data.get("arquivo_logo")
        if f:
            empresa.logo, empresa.logo_tipo = f.read(), f.content_type
        if commit:
            empresa.save()
        return empresa


@admin.register(EmpresaFaturadora)
class EmpresaAdmin(admin.ModelAdmin):
    form = EmpresaForm
    list_display = ("nome", "cnpj", "ativa", "tem_logo")

    @admin.display(boolean=True, description="logo")
    def tem_logo(self, obj):
        return bool(obj.logo)


class BlocoInline(admin.TabularInline):
    model = BlocoFaturamento
    extra = 0
    fields = ("ordem", "nome", "tipo", "empresa", "valor_adiantamento", "pct_amortizacao", "pct_retencao",
              "rotulo_retencao")


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    list_display = ("razao_social", "unidade", "cnpj", "organizacao")
    search_fields = ("razao_social", "cnpj")


class CondicaoInline(admin.StackedInline):
    model = CondicaoComercial
    extra = 0


class MembroInline(admin.TabularInline):
    model = ContratoMembro
    extra = 1


@admin.register(Contrato)
class ContratoAdmin(admin.ModelAdmin):
    list_display = ("codigo", "titulo", "cliente", "status", "modelo_bm", "valor_bruto")
    list_filter = ("status", "modelo_bm")
    search_fields = ("codigo", "titulo", "cliente__razao_social")
    inlines = [BlocoInline, CondicaoInline, MembroInline]


@admin.register(ContratoRevisao)
class ContratoRevisaoAdmin(admin.ModelAdmin):
    list_display = ("contrato", "numero", "origem", "valor_total", "aprovada", "aprovada_em")
    readonly_fields = ("aprovada_em",)

    # Revisão já aprovada é histórico contratual: muda só por nova revisão (aditivo), nunca pelo admin.
    def has_change_permission(self, request, obj=None):
        return (obj is None or obj.aprovada_em is None) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return (obj is None or obj.aprovada_em is None) and super().has_delete_permission(request, obj)


@admin.register(ItemContrato)
class ItemContratoAdmin(admin.ModelAdmin):
    list_display = ("codigo", "descricao", "contrato", "revisao", "unidade", "quantidade", "valor", "criterio")
    list_filter = ("contrato", "criterio", "vinculo_financeiro")
    search_fields = ("codigo", "descricao")

    # Item de revisão aprovada ou já medido não se edita pelo admin.
    def _travado(self, obj):
        return obj is not None and (obj.revisao.aprovada_em is not None or obj.medicoes.exists())

    def has_change_permission(self, request, obj=None):
        return not self._travado(obj) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not self._travado(obj) and super().has_delete_permission(request, obj)
