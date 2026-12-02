from django.db import transaction
from django.utils import timezone
from asgiref.sync import async_to_sync

from ..exceptions import BlockedContactError, WhatsappValidationError

from ..models import MediaFile, Message
from .contact import ContactService
from .conversation import ConversationService
from .events import InboxEventService
from .meta import MetaOutBoundService
from .template import TemplateService
from .whatsapp import WhatsappClient


FREE_TEXT_TYPES = {'text', 'image', 'audio', 'video', 'document'}


class OutboundMessageService:
    @classmethod
    def send(
        cls,
        conversation,
        actor,
        *,
        type,
        body='',
        media_id='',
        filename='',
        template_name='',
        language_code='',
        components=None,
        reply_to_message_id=None,
        emoji='',
        target_message=None,
        media_file_id=None,
    ):
        contact = conversation.contact
        if ContactService.is_blocked(contact.wa_id):
            raise BlockedContactError()

        if type == 'reaction' or target_message is not None:
            return cls._send_reaction(conversation, actor, emoji=emoji, target_message=target_message)

        if type in FREE_TEXT_TYPES:
            ConversationService.ensure_free_text_allowed(conversation)
        elif type != 'template':
            raise WhatsappValidationError('Tipo de mensagem não suportado.')

        reply_to = cls._reply_message(conversation, reply_to_message_id)
        context_id = reply_to.wa_message_id if reply_to is not None else None
        client = WhatsappClient.from_settings()

        if type == 'text':
            sender = getattr(actor, 'name', None) or getattr(actor, 'email', '')
            formatted = MetaOutBoundService.format_agent_outbound_text(sender, body or '')
            limit_detail = MetaOutBoundService.outbound_text_limit_detail(sender, body or '')
            if limit_detail:
                raise WhatsappValidationError(limit_detail)
            response = async_to_sync(client.send_text)(
                contact.wa_id,
                formatted,
                context_message_id=context_id,
            )
            content = {'text': {'body': formatted}, 'body': body or ''}
            preview = body or ''
        elif type == 'template':
            template = TemplateService.get_approved(template_name, language_code)
            response = async_to_sync(client.send_template)(
                contact.wa_id,
                template.name,
                template.language,
                components or [],
            )
            content = {
                'template': {
                    'name': template.name,
                    'language': template.language,
                    'components': components or [],
                }
            }
            preview = template.name
        else:
            if not media_id:
                raise WhatsappValidationError('Mídia obrigatória.')
            media_file = cls._media_file(media_id, media_file_id)
            response = async_to_sync(client.send_media)(
                contact.wa_id,
                media_id,
                type,
                filename or None,
                context_message_id=context_id,
                mime_type=media_file.mime_type if media_file is not None else None,
            )
            content = {type: {'id': media_id, 'filename': filename or ''}}
            preview = filename or type
        wa_message_id = cls._wa_message_id(response)
        return cls._store_outbound(
            conversation,
            actor,
            type=type,
            content=content,
            preview=preview,
            wa_message_id=wa_message_id,
            media_id=media_id,
            media_file_id=media_file_id,
        )

    @classmethod
    def _send_reaction(cls, conversation, actor, *, emoji, target_message):
        if target_message is None:
            raise WhatsappValidationError('Mensagem alvo da reação é obrigatória.')
        if target_message.conversation_id != conversation.id:
            raise WhatsappValidationError('A mensagem não pertence a esta conversa.')
        if ContactService.is_blocked(conversation.contact.wa_id):
            raise BlockedContactError()
        client = WhatsappClient.from_settings()
        async_to_sync(client.send_reaction)(
            conversation.contact.wa_id,
            target_message.wa_message_id,
            emoji or '',
        )
        content = dict(target_message.content or {})
        reactions = [
            item for item in content.get('reactions') or []
            if str(item.get('user_id')) != str(actor.id)
        ]
        if emoji:
            reactions.append({'user_id': str(actor.id), 'emoji': emoji})
        content['reactions'] = reactions
        target_message.content = content
        target_message.save(update_fields=['content'])
        InboxEventService.publish('conversation.updated', ConversationService.to_payload(conversation))
        return target_message

    @staticmethod
    def _reply_message(conversation, reply_to_message_id):
        if not reply_to_message_id:
            return None
        message = Message.objects.filter(pk=reply_to_message_id, conversation=conversation).first()
        if message is None:
            raise WhatsappValidationError('Mensagem de resposta não encontrada nesta conversa.')
        return message

    @staticmethod
    def _media_file(media_id, media_file_id):
        if media_file_id:
            media_file = MediaFile.objects.filter(pk=media_file_id).first()
            if media_file is None:
                raise WhatsappValidationError('Arquivo de mídia não encontrado.')
            return media_file
        if media_id:
            return MediaFile.objects.filter(wa_media_id=media_id).order_by('-created_at').first()
        return None

    @staticmethod
    def _wa_message_id(response):
        messages = response.get('messages') or []
        if not messages or not messages[0].get('id'):
            raise WhatsappValidationError('A Meta não retornou o identificador da mensagem.')
        return messages[0]['id']

    @classmethod
    def _store_outbound(
        cls,
        conversation,
        actor,
        *,
        type,
        content,
        preview,
        wa_message_id,
        media_id,
        media_file_id,
    ):
        now = timezone.now()
        with transaction.atomic():
            update_fields = [
                'last_message_preview',
                'last_message_at',
                'first_response_at',
            ]
            if conversation.assigned_user_id is None and ConversationService.assume(conversation, actor):
                update_fields.extend(['assigned_user', 'assigned_at', 'status', 'department'])
            conversation.last_message_preview = ConversationService.preview(preview)
            conversation.last_message_at = now
            if conversation.first_response_at is None:
                conversation.first_response_at = now
            conversation.save(update_fields=update_fields)
            message = Message.objects.create(
                conversation=conversation,
                wa_message_id=wa_message_id,
                direction='outbound',
                type=type,
                content=content,
                status='sent',
                sent_by=actor,
            )
            media_file = cls._media_file(media_id, media_file_id) if media_id or media_file_id else None
            if media_file is not None:
                media_file.message = message
                media_file.save(update_fields=['message'])
            payload = ConversationService.to_payload(conversation)
            message_payload = {
                'id': str(message.id),
                'conversation_id': str(conversation.id),
                'wa_message_id': message.wa_message_id,
                'direction': message.direction,
                'type': message.type,
                'content': message.content,
                'status': message.status,
                'sent_by': str(message.sent_by_id) if message.sent_by_id else None,
                'created_at': message.created_at.isoformat(),
            }
            transaction.on_commit(lambda: InboxEventService.publish('message.new', message_payload))
            transaction.on_commit(lambda: InboxEventService.publish('conversation.updated', payload))
        return message
