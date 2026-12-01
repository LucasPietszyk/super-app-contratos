"""Organização, perfis de acesso e log de auditoria."""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models, transaction
from django.forms.models import model_to_dict

from core.middleware import lote_atual, origem_atual, usuario_atual


class Organizacao(models.Model):
    nome = models.CharField(max_length=200)
    cnpj = models.CharField(max_length=20, blank=True)

    class Meta:
        verbose_name = "organização"
        verbose_name_plural = "organizações"

    def __str__(self):
        return self.nome


class Perfil(models.TextChoices):
    DIRETORIA = "diretoria", "Diretoria"
    GESTOR = "gestor", "Gestor de contrato"
    PCP = "pcp", "PCP / Planejamento"
    OBRA = "obra", "Coordenação de obra"
    COMERCIAL = "comercial", "Comercial"
    SUPRIMENTOS = "suprimentos", "Suprimentos"
    FINANCEIRO = "financeiro", "Financeiro"


class PerfilUsuario(models.Model):  # auditado por sinal (core.auditoria): perfis são permissões de acesso
    """Uma pessoa pode ter mais de um perfil (hipótese H5)."""
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="perfil")
    organizacao = models.ForeignKey(Organizacao, on_delete=models.PROTECT)
    perfis = models.JSONField(default=list, help_text="Lista de perfis: " + ", ".join(Perfil.values))

    class Meta:
        verbose_name = "perfil do usuário"
        verbose_name_plural = "perfis dos usuários"

    def __str__(self):
        nomes = [Perfil(p).label for p in self.perfis if p in Perfil.values]
        return f"{self.usuario} · {', '.join(nomes) or 'sem perfil'}"


def _serializar(instancia):
    dados = model_to_dict(instancia)
    for chave, valor in list(dados.items()):
        if isinstance(valor, Decimal):
            dados[chave] = str(valor)
        elif hasattr(valor, "isoformat"):
            dados[chave] = valor.isoformat()
        elif isinstance(valor, (list, tuple)) and valor and hasattr(valor[0], "pk"):
            dados[chave] = [v.pk for v in valor]
        elif isinstance(valor, (bytes, bytearray, memoryview)):
            dados[chave] = f"<arquivo de {len(bytes(valor))} bytes>"
    for campo in instancia._meta.concrete_fields:  # binários não editáveis ficam fora do model_to_dict
        if campo.get_internal_type() == "BinaryField" and campo.name not in dados:
            valor = getattr(instancia, campo.attname, None)
            dados[campo.name] = f"<arquivo de {len(bytes(valor))} bytes>" if valor else None
    return dados


class AuditLog(models.Model):
    """Registro imutável: só aceita inserção."""
    quando = models.DateTimeField(auto_now_add=True, db_index=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    tabela = models.CharField(max_length=80)
    registro = models.CharField(max_length=40)
    acao = models.CharField(max_length=20)  # criar, alterar, excluir, login, login_falhou, logout
    antes = models.JSONField(null=True, blank=True)
    depois = models.JSONField(null=True, blank=True)
    contrato_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    lote = models.UUIDField(null=True, blank=True, db_index=True,
                            help_text="Mesma operação (requisição ou comando): agrupa alterações em lote.")
    origem = models.CharField(max_length=200, blank=True, help_text="Tela, admin ou comando que gravou.")

    class Meta:
        ordering = ["-quando", "-id"]
        verbose_name = "registro de auditoria"
        verbose_name_plural = "auditoria"

    def save(self, *args, **kwargs):
        if self.pk:
            raise PermissionDenied("O log de auditoria não pode ser alterado.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("O log de auditoria não pode ser excluído.")

    def mudancas(self):
        antes, depois = self.antes or {}, self.depois or {}
        campos = sorted(set(antes) | set(depois))
        return [(c, antes.get(c), depois.get(c)) for c in campos if antes.get(c) != depois.get(c)]


def registrar(instancia, acao, antes, depois, contrato_id=None, registro=None):
    """Grava uma linha no log com usuário, lote e origem da operação atual."""
    return AuditLog.objects.create(
        usuario=usuario_atual(), tabela=str(instancia._meta.verbose_name), registro=str(registro or instancia.pk),
        acao=acao, antes=antes, depois=depois, contrato_id=contrato_id, lote=lote_atual(), origem=origem_atual())


def _contrato(instancia):
    f = getattr(instancia, "contrato_auditoria", None)
    return f() if f else getattr(instancia, "contrato_id", None)


class AuditadoQuerySet(models.QuerySet):
    """Operações em lote também deixam rastro, linha a linha, no mesmo lote."""

    def update(self, **kwargs):
        with transaction.atomic(using=self.db):
            antes = {o.pk: _serializar(o) for o in self._chain()}
            n = super().update(**kwargs)
            for o in self.model._base_manager.using(self.db).filter(pk__in=list(antes)):
                depois = _serializar(o)
                if depois != antes[o.pk]:
                    registrar(o, "alterar", antes[o.pk], depois, _contrato(o))
        return n

    def bulk_create(self, objs, *args, **kwargs):
        with transaction.atomic(using=self.db):
            criados = super().bulk_create(objs, *args, **kwargs)
            for o in criados:
                if o.pk is not None:
                    registrar(o, "criar", None, _serializar(o), _contrato(o))
        return criados

    def bulk_update(self, objs, fields, *args, **kwargs):
        objs = list(objs)
        with transaction.atomic(using=self.db):
            pks = [o.pk for o in objs]
            antes = {o.pk: _serializar(o) for o in self.model._base_manager.using(self.db).filter(pk__in=pks)}
            n = super().bulk_update(objs, fields, *args, **kwargs)
            for o in self.model._base_manager.using(self.db).filter(pk__in=pks):
                depois = _serializar(o)
                if depois != antes.get(o.pk):
                    registrar(o, "alterar", antes.get(o.pk), depois, _contrato(o))
        return n


class Auditado(models.Model):
    """Grava antes/depois no AuditLog a cada criação ou alteração.

    Exclusões (uma a uma, em lote, pelo admin ou em cascata) são registradas pelos sinais de core.auditoria;
    update/bulk_create/bulk_update pelo AuditadoQuerySet.
    """

    objects = AuditadoQuerySet.as_manager()

    class Meta:
        abstract = True

    def contrato_auditoria(self):
        return getattr(self, "contrato_id", None)

    def save(self, *args, **kwargs):
        antes = None
        if self.pk:
            anterior = type(self)._base_manager.filter(pk=self.pk).first()
            antes = _serializar(anterior) if anterior else None
        super().save(*args, **kwargs)
        depois = _serializar(self)
        if antes != depois:
            registrar(self, "alterar" if antes else "criar", antes, depois, self.contrato_auditoria())
        return self
