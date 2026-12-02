from asgiref.sync import async_to_sync
from django.conf import settings

from ..exceptions import WhatsappValidationError

from ..models import MessageTemplate
from .whatsapp import WhatsappClient


class TemplateService:
    @staticmethod
    def sync():
        business_account_id = settings.WHATSAPP_BUSINESS_ACCOUNT_ID
        if not business_account_id:
            raise WhatsappValidationError('WHATSAPP_BUSINESS_ACCOUNT_ID não está configurado.')

        client = WhatsappClient.from_settings()
        templates = async_to_sync(client.list_message_templates)(business_account_id)
        saved = []
        for item in templates:
            language = item.get('language')
            if isinstance(language, dict):
                language = language.get('code') or 'pt_BR'
            language = language or 'pt_BR'
            name = item.get('name')
            if not name:
                continue
            template, _created = MessageTemplate.objects.update_or_create(
                name=name,
                language=language,
                defaults={
                    'business_account_id': business_account_id,
                    'meta_template_id': str(item.get('id') or ''),
                    'category': item.get('category') or 'UTILITY',
                    'status': item.get('status') or 'APPROVED',
                    'components': item.get('components'),
                },
            )
            saved.append(template)
        return saved

    @staticmethod
    def get_approved(name, language):
        template = MessageTemplate.objects.filter(
            name=name,
            language=language,
            status='APPROVED',
        ).first()
        if template is None:
            raise WhatsappValidationError('Template aprovado não encontrado.')
        return template
