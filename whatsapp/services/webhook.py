import hashlib
import hmac

from django.conf import settings

from app.exceptions import AppException

from ..models import WebhookEvent
from .cache import WebhookCache
from .inbound import InboundService


class WebhookService:
    @staticmethod
    def verify(mode, token, challenge):
        expected = settings.WHATSAPP_VERIFY_TOKEN
        if mode == 'subscribe' and expected and token == expected:
            return challenge
        raise AppException('Verificação do webhook recusada.', status_code=403)

    @staticmethod
    def signature_is_valid(raw_body, header):
        secret = settings.WHATSAPP_APP_SECRET or ''
        if not secret or not header or not isinstance(raw_body, (bytes, bytearray)):
            return False
        digest = hmac.new(secret.encode(), bytes(raw_body), hashlib.sha256).hexdigest()
        expected = f'sha256={digest}'
        return hmac.compare_digest(expected, header.strip())

    @classmethod
    def receive(cls, payload):
        from whatsapp.tasks import process_inbound_message, process_status_update

        entries = payload.get('entry') or []
        if not entries:
            WebhookEvent.objects.create(
                channel='whatsapp',
                event_type='unknown',
                payload=payload,
            )
            return

        for entry in entries:
            for change in entry.get('changes') or []:
                value = change.get('value') or {}
                messages = value.get('messages') or []
                statuses = value.get('statuses') or []
                field = change.get('field') or ''
                if messages:
                    event_type = field or 'messages'
                elif statuses:
                    event_type = field or 'statuses'
                else:
                    event_type = field or 'messages'
                WebhookEvent.objects.create(
                    channel='whatsapp',
                    event_type=event_type,
                    payload=change,
                )
                metadata = {
                    'metadata': value.get('metadata') or {},
                    'contacts': value.get('contacts') or [],
                }
                for message in messages:
                    wa_message_id = message.get('id') or ''
                    if not wa_message_id:
                        continue
                    media_id = cls._media_id(message)
                    if WebhookCache.acquire_message(wa_message_id, media_id):
                        process_inbound_message.delay(message, metadata)
                for status_payload in statuses:
                    status_id = status_payload.get('id') or ''
                    status_name = status_payload.get('status') or ''
                    if not WebhookCache.acquire_status(status_id, status_name):
                        continue
                    result = InboundService.handle_status(status_payload)
                    if result == 'not_found':
                        process_status_update.apply_async(args=[status_payload], countdown=5)

    @staticmethod
    def _media_id(message):
        for key in ('image', 'audio', 'video', 'document', 'sticker'):
            block = message.get(key) or {}
            if isinstance(block, dict) and block.get('id'):
                return str(block['id'])
        return ''
