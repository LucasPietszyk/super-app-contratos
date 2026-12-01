from django.contrib import admin

from faturamento.models import Lancamento


@admin.register(Lancamento)
class LancamentoAdmin(admin.ModelAdmin):
    list_display = ("contrato", "competencia", "tipo", "descricao", "valor_nf", "descontos", "numero_nf", "bm")
    list_filter = ("tipo", "contrato")
    search_fields = ("descricao", "numero_nf", "contrato__codigo")

    def _nf(self, obj):
        return obj is not None and obj.tipo == Lancamento.Tipo.FATURADO

    def has_change_permission(self, request, obj=None):
        return not self._nf(obj) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not self._nf(obj) and super().has_delete_permission(request, obj)
