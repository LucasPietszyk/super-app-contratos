from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Acesso e auditoria"

    def ready(self):
        from core.auditoria import conectar
        conectar()
