"""Sinais de auditoria (item 7 da auditoria externa).

- Exclusões de modelos Auditado: uma a uma, em lote (QuerySet.delete, admin) e em cascata.
- Cadastros de acesso que não herdam Auditado: usuário, perfis, organização e acesso a contratos.
- Entrada, saída e tentativa de login (nunca grava senha).
"""
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete, pre_save
from django.forms.models import model_to_dict

from core.models import AuditLog, Auditado, _contrato, _serializar, registrar

CAMPOS_USUARIO = ["username", "first_name", "last_name", "email", "is_active", "is_staff", "is_superuser"]


def _foto(instancia):
    if isinstance(instancia, get_user_model()):
        dados = model_to_dict(instancia, fields=CAMPOS_USUARIO)
        dados["senha"] = instancia.password[-12:] if instancia.password else ""  # só para detectar troca
        return dados
    return _serializar(instancia)


def _sem_senha(foto):
    if foto and "senha" in foto:
        foto = dict(foto)
        foto["senha"] = "definida" if foto["senha"] else "vazia"
    return foto


def antes_de_excluir(sender, instance, **kwargs):
    instance._auditoria_antes = _foto(instance)
    instance._auditoria_pk = instance.pk
    instance._auditoria_contrato = _contrato(instance)


def depois_de_excluir(sender, instance, **kwargs):
    registrar(instance, "excluir", _sem_senha(getattr(instance, "_auditoria_antes", None)), None,
              getattr(instance, "_auditoria_contrato", None), getattr(instance, "_auditoria_pk", instance.pk))


def antes_de_salvar(sender, instance, **kwargs):
    anterior = sender._base_manager.filter(pk=instance.pk).first() if instance.pk else None
    instance._auditoria_antes = _foto(anterior) if anterior else None


def depois_de_salvar(sender, instance, created, **kwargs):
    antes, depois = getattr(instance, "_auditoria_antes", None), _foto(instance)
    if antes == depois:
        return
    trocou = bool(antes and "senha" in antes and antes.get("senha") != depois.get("senha"))
    antes, depois = _sem_senha(antes), _sem_senha(depois)
    if trocou:
        antes, depois = dict(antes, senha="anterior"), dict(depois, senha="alterada")
    registrar(instance, "criar" if created else "alterar", antes, depois, _contrato(instance))


def permissoes_do_usuario(sender, instance, action, pk_set, **kwargs):
    if action in ("post_add", "post_remove", "post_clear"):
        campo = "grupos" if sender is get_user_model().groups.through else "permissões"
        registrar(instance, "alterar", None, {campo: action.replace("post_", ""), "ids": sorted(pk_set or [])})


def entrou(sender, request, user, **kwargs):
    AuditLog.objects.create(usuario=user, tabela="acesso", registro=str(user.pk), acao="login",
                            origem=f"{request.method} {request.path}"[:200] if request else "")


def saiu(sender, request, user, **kwargs):
    if user is not None:
        AuditLog.objects.create(usuario=user, tabela="acesso", registro=str(user.pk), acao="logout")


def falhou(sender, credentials, request=None, **kwargs):
    nome = str(credentials.get("username", ""))[:40]  # a senha nunca é gravada
    AuditLog.objects.create(tabela="acesso", registro=nome, acao="login_falhou",
                            origem=f"{request.method} {request.path}"[:200] if request else "")


def conectar():
    User = get_user_model()
    acesso = [User, apps.get_model("core", "PerfilUsuario"), apps.get_model("core", "Organizacao"),
              apps.get_model("contratos", "ContratoMembro")]
    for modelo in apps.get_models():
        if issubclass(modelo, Auditado) or modelo in acesso:
            uid = f"auditoria-{modelo._meta.label}"
            pre_delete.connect(antes_de_excluir, sender=modelo, dispatch_uid=uid + "-pre-del")
            post_delete.connect(depois_de_excluir, sender=modelo, dispatch_uid=uid + "-post-del")
    for modelo in acesso:
        uid = f"auditoria-{modelo._meta.label}"
        pre_save.connect(antes_de_salvar, sender=modelo, dispatch_uid=uid + "-pre-save")
        post_save.connect(depois_de_salvar, sender=modelo, dispatch_uid=uid + "-post-save")
    m2m_changed.connect(permissoes_do_usuario, sender=User.groups.through, dispatch_uid="auditoria-grupos")
    m2m_changed.connect(permissoes_do_usuario, sender=User.user_permissions.through, dispatch_uid="auditoria-perms")
    user_logged_in.connect(entrou, dispatch_uid="auditoria-login")
    user_logged_out.connect(saiu, dispatch_uid="auditoria-logout")
    user_login_failed.connect(falhou, dispatch_uid="auditoria-login-falhou")
