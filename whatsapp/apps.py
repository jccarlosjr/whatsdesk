from django.apps import AppConfig


class WhatsappConfig(AppConfig):
    name = 'whatsapp'

    def ready(self):
        from . import tasks  # noqa: F401
