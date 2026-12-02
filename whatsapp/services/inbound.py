from django.db import IntegrityError, transaction
from django.utils import timezone

from ..models import MediaFile, Message
from .cache import WebhookCache
from .contact import ContactService
from .conversation import ConversationService
from .events import InboxEventService
from .message import MessageStatusService
from .whatsapp import WhatsappMedia

MEDIA_TYPES = {'image', 'audio', 'video', 'document', 'sticker'}


class RoutingLockError(Exception):
    pass


class InboundService:
    @classmethod
    def handle_message(cls, payload_message, metadata):
        wa_id = str(payload_message.get('from') or '')
        if not wa_id:
            return None
        if not WebhookCache.acquire_routing_lock(wa_id):
            raise RoutingLockError(wa_id)
        try:
            if ContactService.is_blocked(wa_id):
                return None
            return cls._handle_locked(payload_message, metadata or {}, wa_id)
        finally:
            WebhookCache.release_routing_lock(wa_id)

    @classmethod
    def _handle_locked(cls, payload_message, metadata, wa_id):
        profile_name = cls._profile_name(metadata, wa_id)
        contact = ContactService.upsert(wa_id, profile_name)
        message_type = payload_message.get('type') or 'text'

        if message_type == 'reaction':
            return cls._apply_reaction(contact, payload_message, wa_id)

        conversation = ConversationService.get_or_create_open(contact)
        wa_message_id = payload_message.get('id') or ''
        if not wa_message_id:
            return None
        existing = Message.objects.filter(wa_message_id=wa_message_id).first()
        if existing is not None:
            return existing

        now = timezone.now()
        preview = cls._preview(message_type, payload_message)
        try:
            with transaction.atomic():
                message = Message.objects.create(
                    conversation=conversation,
                    wa_message_id=wa_message_id,
                    direction='inbound',
                    type=message_type,
                    content=payload_message,
                    status='',
                )
                cls._create_pending_media(message, message_type, payload_message)
                conversation.unread_count = (conversation.unread_count or 0) + 1
                conversation.last_inbound_at = now
                if conversation.first_inbound_at is None:
                    conversation.first_inbound_at = now
                conversation.last_message_preview = ConversationService.preview(preview)
                conversation.last_message_at = now
                conversation.save(update_fields=[
                    'unread_count',
                    'last_inbound_at',
                    'first_inbound_at',
                    'last_message_preview',
                    'last_message_at',
                ])
        except IntegrityError:
            return Message.objects.filter(wa_message_id=wa_message_id).first()

        if conversation.assigned_user_id is None and conversation.status != 'closed':
            conversation = ConversationService.assign_next(conversation)

        InboxEventService.publish('message.new', cls._message_payload(message))
        InboxEventService.publish(
            'conversation.updated',
            ConversationService.to_payload(conversation),
        )
        return message

    @classmethod
    def _apply_reaction(cls, contact, payload_message, wa_id):
        reaction = payload_message.get('reaction') or {}
        target = Message.objects.filter(wa_message_id=reaction.get('message_id') or '').first()
        if target is None:
            return None
        emoji = reaction.get('emoji') or ''
        content = dict(target.content or {})
        reactions = [
            item for item in content.get('reactions') or []
            if item.get('wa_id') != wa_id
        ]
        if emoji:
            reactions.append({'wa_id': wa_id, 'emoji': emoji})
        content['reactions'] = reactions
        target.content = content
        target.save(update_fields=['content'])
        conversation = target.conversation
        InboxEventService.publish('conversation.updated', ConversationService.to_payload(conversation))
        return target

    @staticmethod
    def handle_status(status_payload):
        return MessageStatusService.apply(
            wa_message_id=str((status_payload or {}).get('id') or ''),
            new_status=str((status_payload or {}).get('status') or ''),
        )

    @staticmethod
    def _profile_name(metadata, wa_id):
        for contact in metadata.get('contacts') or []:
            if str(contact.get('wa_id') or '') == wa_id:
                profile = contact.get('profile') or {}
                return profile.get('name') or ''
        return ''

    @staticmethod
    def _preview(message_type, payload_message):
        if message_type == 'text':
            body = (payload_message.get('text') or {}).get('body')
            if isinstance(body, str):
                return body
        return WhatsappMedia.inbound_display_text(message_type, payload_message)

    @staticmethod
    def _create_pending_media(message, message_type, payload_message):
        if message_type not in MEDIA_TYPES:
            return None
        block = payload_message.get(message_type) or {}
        if not isinstance(block, dict):
            return None
        wa_media_id = block.get('id')
        if not wa_media_id:
            return None
        return MediaFile.objects.create(
            message=message,
            wa_media_id=wa_media_id,
            mime_type=block.get('mime_type') or 'application/octet-stream',
            sha256=block.get('sha256') or '',
            direction='inbound',
            status='pending',
        )

    @staticmethod
    def _message_payload(message):
        return {
            'id': str(message.id),
            'conversation_id': str(message.conversation_id),
            'wa_message_id': message.wa_message_id,
            'direction': message.direction,
            'type': message.type,
            'content': message.content,
            'status': message.status,
            'sent_by': None,
            'created_at': message.created_at.isoformat(),
        }
