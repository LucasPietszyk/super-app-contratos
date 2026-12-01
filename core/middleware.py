"""Guarda o usuário e a operação da requisição para a auditoria registrar quem alterou, de onde e em que lote."""
import threading
import uuid
from contextlib import contextmanager

_local = threading.local()


def usuario_atual():
    usuario = getattr(_local, "usuario", None)
    return usuario if usuario is not None and usuario.is_authenticated else None


def lote_atual():
    """Identificador da operação (uma requisição ou um comando): agrupa tudo que ela gravou no log."""
    return getattr(_local, "lote", None)


def origem_atual():
    return getattr(_local, "origem", "")


@contextmanager
def operacao(origem: str):
    """Abre um lote de auditoria fora de uma requisição (comandos, rotinas)."""
    anterior = (getattr(_local, "lote", None), getattr(_local, "origem", ""))
    _local.lote, _local.origem = uuid.uuid4(), origem[:200]
    try:
        yield _local.lote
    finally:
        _local.lote, _local.origem = anterior


class UsuarioAtualMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        _local.usuario = getattr(request, "user", None)
        _local.lote, _local.origem = uuid.uuid4(), f"{request.method} {request.path}"[:200]
        try:
            return self.get_response(request)
        finally:
            _local.usuario, _local.lote, _local.origem = None, None, ""
