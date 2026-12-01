"""Boletins de medição (BM), itens medidos e histórico de status."""
from django.conf import settings
from django.db import models

from contratos.models import DINHEIRO, QTD, BlocoFaturamento, Contrato, ItemContrato
from core.models import Auditado


class BM(Auditado):
    class Status(models.TextChoices):
        RASCUNHO = "rascunho", "Rascunho"
        REVISAO = "revisao", "Revisão interna"
        ENVIADO = "enviado", "Enviado ao cliente"
        APROVADO = "aprovado", "Aprovado"
        PARCIAL = "parcial", "Parcialmente aprovado"
        DEVOLVIDO = "devolvido", "Devolvido"
        LIBERADO = "liberado", "Liberado para faturamento"
        ESTORNADO = "estornado", "Estornado"

    ABERTOS = (Status.RASCUNHO, Status.REVISAO, Status.ENVIADO)
    APROVADOS = (Status.APROVADO, Status.PARCIAL, Status.LIBERADO)

    contrato = models.ForeignKey(Contrato, on_delete=models.PROTECT, related_name="bms")
    numero = models.PositiveIntegerField("número")
    revisao = models.PositiveIntegerField("revisão", default=0)
    origem = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="revisoes",
                               help_text="BM devolvido ou estornado que deu origem a esta revisão.")
    competencia = models.DateField("competência", help_text="Sempre o dia 1 do mês.")
    periodo_inicio = models.DateField("início do período", null=True, blank=True)
    periodo_fim = models.DateField("fim do período", null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RASCUNHO)
    desconto_direto = models.DecimalField("desconto direto (notas de terceiros)", default=0, **DINHEIRO)
    observacoes = models.TextField("observações", blank=True)
    historico = models.CharField("rótulo de histórico importado", max_length=60, blank=True,
                                 help_text="Ex.: BM01 a BM10 (consolidado). Vazio nos BMs feitos no app.")
    versao = models.PositiveIntegerField(default=0, help_text="Controle de edição simultânea.")
    # Valores congelados na aprovação: vale o que foi emitido, não um recálculo posterior.
    medicao_aprovada = models.DecimalField(null=True, blank=True, **DINHEIRO)
    retencao = models.DecimalField("retenção", null=True, blank=True, **DINHEIRO)
    amortizacao = models.DecimalField("amortização do adiantamento", null=True, blank=True, **DINHEIRO)
    liquido = models.DecimalField("valor líquido (NF)", null=True, blank=True, **DINHEIRO)

    class Meta:
        verbose_name = "boletim de medição"
        verbose_name_plural = "boletins de medição"
        ordering = ["contrato", "numero", "revisao"]
        constraints = [
            models.UniqueConstraint(fields=["contrato", "numero", "revisao"], name="bm_numero_unico"),
            # Um BM em andamento por contrato, garantido também pelo banco (corrida entre dois cliques).
            models.UniqueConstraint(fields=["contrato"], condition=models.Q(status__in=["rascunho", "revisao", "enviado"]),
                                    name="bm_um_aberto_por_contrato"),
        ]

    def __str__(self):
        rev = f" rev. {self.revisao}" if self.revisao else ""
        return f"BM{self.numero}{rev} · {self.contrato.codigo}"

    @property
    def rotulo(self):
        if self.historico:
            return self.historico
        return f"BM{self.numero}" + (f" rev. {self.revisao}" if self.revisao else "")

    @property
    def editavel(self):
        return self.status == self.Status.RASCUNHO

    @property
    def aprovado(self):
        return self.status in self.APROVADOS


class BMItem(Auditado):
    bm = models.ForeignKey(BM, on_delete=models.CASCADE, related_name="itens")
    item = models.ForeignKey(ItemContrato, on_delete=models.PROTECT, related_name="medicoes")
    medida_atual = models.DecimalField("medida do período", default=0, help_text="Quantidade ou %.", **QTD)
    valor_atual = models.DecimalField("valor proposto", default=0, **DINHEIRO)
    medida_aceita = models.DecimalField(null=True, blank=True, **QTD)
    valor_aceito = models.DecimalField("valor aceito", null=True, blank=True, **DINHEIRO)
    glosa = models.DecimalField(default=0, **DINHEIRO)
    observacao = models.CharField("observação", max_length=300, blank=True)

    class Meta:
        verbose_name = "item do BM"
        verbose_name_plural = "itens do BM"
        constraints = [models.UniqueConstraint(fields=["bm", "item"], name="bm_item_unico")]

    def contrato_auditoria(self):
        return BM.objects.filter(pk=self.bm_id).values_list("contrato_id", flat=True).first()


class BMBloco(models.Model):
    """Fechamento de cada bloco (empresa) no BM, congelado na aprovação."""
    bm = models.ForeignKey(BM, on_delete=models.CASCADE, related_name="blocos_resumo")
    bloco = models.ForeignKey(BlocoFaturamento, on_delete=models.PROTECT, related_name="bms")
    medicao = models.DecimalField(**DINHEIRO)
    retencao = models.DecimalField("retenção", **DINHEIRO)
    amortizacao = models.DecimalField("amortização", **DINHEIRO)
    a_receber = models.DecimalField(**DINHEIRO)

    class Meta:
        verbose_name = "fechamento do bloco no BM"
        verbose_name_plural = "fechamentos dos blocos no BM"
        constraints = [models.UniqueConstraint(fields=["bm", "bloco"], name="bm_bloco_unico")]

    def save(self, *args, **kwargs):
        if self.pk:
            raise PermissionError("Fechamento de BM aprovado não se altera; use estorno.")
        super().save(*args, **kwargs)


class BMEvento(models.Model):
    bm = models.ForeignKey(BM, on_delete=models.CASCADE, related_name="eventos")
    de_status = models.CharField(max_length=10, blank=True)
    para_status = models.CharField(max_length=10)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    quando = models.DateTimeField(auto_now_add=True)
    comentario = models.TextField(blank=True)

    class Meta:
        ordering = ["quando", "id"]
        verbose_name = "evento do BM"
        verbose_name_plural = "eventos do BM"

    @property
    def para_rotulo(self):
        return BM.Status(self.para_status).label
