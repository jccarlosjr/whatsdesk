from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.db.models import F, Max
from django.utils import timezone

from ..exceptions import (
    BlockedContactError,
    ClosedConversationError,
    ConversationStateError,
    WhatsApp24hWindowExpiredError,
)
from ..models import META_WINDOW_SECONDS, OPEN_CONVERSATION_STATUSES, Conversation
from .contact import ContactService
from .events import InboxEventService

PREVIEW_MAX_CHARS = 500


class ConversationService:
    @staticmethod
    def meta_window_active(conversation):
        if conversation.last_inbound_at is None:
            return False
        return timezone.now() - conversation.last_inbound_at <= timedelta(seconds=META_WINDOW_SECONDS)

    @staticmethod
    def _open_for(contact):
        return (
            Conversation.objects.filter(contact=contact, status__in=OPEN_CONVERSATION_STATUSES)
            .order_by('-created_at')
            .first()
        )

    @classmethod
    def get_or_create_open(cls, contact):
        current = cls._open_for(contact)
        if current is not None:
            return current

        last = Conversation.objects.filter(contact=contact).order_by('-created_at').first()
        if last is not None and last.status == 'closed' and cls.meta_window_active(last):
            last.status = 'active' if last.assigned_user_id else 'waiting'
            last.closed_at = None
            last.closed_by = None
            try:
                last.save(update_fields=['status', 'closed_at', 'closed_by'])
                return last
            except IntegrityError:
                current = cls._open_for(contact)
                if current is not None:
                    return current
                raise

        try:
            return Conversation.objects.create(contact=contact, status='waiting')
        except IntegrityError:
            current = cls._open_for(contact)
            if current is not None:
                return current
            raise

    @classmethod
    def close_expired(cls):
        now = timezone.now()
        limit = now - timedelta(seconds=META_WINDOW_SECONDS)
        conversations = list(
            Conversation.objects.select_related('contact', 'assigned_user', 'department')
            .filter(status__in=OPEN_CONVERSATION_STATUSES, last_inbound_at__lt=limit)
            .order_by('last_inbound_at')[:200]
        )
        for conversation in conversations:
            conversation.status = 'closed'
            conversation.closed_at = now
            conversation.closed_by = None
            conversation.save(update_fields=['status', 'closed_at', 'closed_by'])
        return conversations

    @staticmethod
    def assign_next(conversation):
        if conversation.department_id is None:
            return conversation
        user = (
            get_user_model().objects.filter(
                is_active=True,
                department_id=conversation.department_id,
            )
            .annotate(last_assigned_at=Max('assigned_conversations__assigned_at'))
            .order_by(F('last_assigned_at').asc(nulls_first=True), 'email')
            .first()
        )
        if user is None:
            return conversation
        conversation.assigned_user = user
        conversation.assigned_at = timezone.now()
        conversation.status = 'active'
        conversation.save(update_fields=['assigned_user', 'assigned_at', 'status'])
        return conversation

    @staticmethod
    def _assignee_matches(conversation, user):
        if user is None or conversation.department_id is None:
            return False
        return user.department_id == conversation.department_id

    @classmethod
    def assume(cls, conversation, actor):
        if getattr(actor, 'department_id', None) is None:
            return False
        if conversation.department_id is None:
            conversation.department_id = actor.department_id
        elif conversation.department_id != actor.department_id:
            return False
        conversation.assigned_user = actor
        conversation.assigned_at = timezone.now()
        conversation.status = 'active'
        return True

    @classmethod
    def mark_read(cls, conversation):
        conversation.unread_count = 0
        conversation.save(update_fields=['unread_count'])
        InboxEventService.publish('conversation.updated', cls.to_payload(conversation))
        return conversation

    @classmethod
    def update(cls, conversation, *, actor, **changes):
        if conversation.status == 'closed' and changes.get('status') not in (None, 'closed') and 'status' in changes:
            raise ConversationStateError('Conversa encerrada não pode ser reaberta por este método.')

        update_fields = []
        if 'status' in changes and changes['status'] is not None:
            conversation.status = changes['status']
            update_fields.append('status')
            if changes['status'] == 'closed':
                conversation.closed_at = timezone.now()
                conversation.closed_by = actor
                update_fields.extend(['closed_at', 'closed_by'])
        if 'department' in changes:
            conversation.department = changes['department']
            update_fields.append('department')
        if 'assigned_user' in changes:
            conversation.assigned_user = changes['assigned_user']
            update_fields.append('assigned_user')
            if changes['assigned_user'] is not None:
                conversation.assigned_at = timezone.now()
                update_fields.append('assigned_at')
                if conversation.status == 'waiting':
                    conversation.status = 'active'
                    update_fields.append('status')
            else:
                conversation.assigned_at = None
                update_fields.append('assigned_at')
        assignee = conversation.assigned_user
        user_was_set = 'assigned_user' in changes and changes['assigned_user'] is not None
        if assignee is not None and not cls._assignee_matches(conversation, assignee):
            if user_was_set:
                raise ConversationStateError('O usuário não pertence ao departamento da conversa.')
            conversation.assigned_user = None
            conversation.assigned_at = None
            update_fields.extend(['assigned_user', 'assigned_at'])
            if conversation.status == 'active':
                conversation.status = 'waiting'
                update_fields.append('status')
        if update_fields:
            conversation.save(update_fields=list(dict.fromkeys(update_fields)))
        InboxEventService.publish('conversation.updated', cls.to_payload(conversation))
        return conversation

    @classmethod
    def reopen(cls, conversation, actor):
        if ContactService.is_blocked(conversation.contact.wa_id):
            raise BlockedContactError()
        if not cls.meta_window_active(conversation):
            raise WhatsApp24hWindowExpiredError()
        other_open = Conversation.objects.filter(
            contact_id=conversation.contact_id,
            status__in=OPEN_CONVERSATION_STATUSES,
        ).exclude(pk=conversation.pk).exists()
        if other_open:
            raise ConversationStateError('Já existe uma conversa aberta para este contato.')
        if not cls.assume(conversation, actor):
            raise ConversationStateError('O usuário não pertence ao departamento da conversa.')
        conversation.closed_at = None
        conversation.closed_by = None
        conversation.save(update_fields=[
            'status',
            'assigned_user',
            'assigned_at',
            'department',
            'closed_at',
            'closed_by',
        ])
        InboxEventService.publish('conversation.updated', cls.to_payload(conversation))
        return conversation

    @classmethod
    def transfer(cls, conversation, *, department, assigned_user):
        conversation.department = department
        update_fields = ['department']
        if assigned_user is not None:
            if not cls._assignee_matches(conversation, assigned_user):
                raise ConversationStateError('O usuário não pertence ao departamento da conversa.')
            conversation.assigned_user = assigned_user
            conversation.assigned_at = timezone.now()
            conversation.status = 'active'
            update_fields.extend(['assigned_user', 'assigned_at', 'status'])
        elif conversation.assigned_user_id is not None:
            assignee = conversation.assigned_user
            if not cls._assignee_matches(conversation, assignee):
                conversation.assigned_user = None
                conversation.assigned_at = None
                update_fields.extend(['assigned_user', 'assigned_at'])
                if conversation.status != 'closed':
                    conversation.status = 'waiting'
                    update_fields.append('status')
        conversation.save(update_fields=list(dict.fromkeys(update_fields)))
        InboxEventService.publish('conversation.updated', cls.to_payload(conversation))
        return conversation

    @staticmethod
    def preview(text):
        text = text or ''
        if len(text) <= PREVIEW_MAX_CHARS:
            return text
        return text[:PREVIEW_MAX_CHARS - 1] + '...'

    @classmethod
    def to_payload(cls, conversation):
        contact = conversation.contact
        assigned = conversation.assigned_user
        return {
            'id': str(conversation.id),
            'status': conversation.status,
            'unread_count': conversation.unread_count,
            'is_read': conversation.unread_count == 0,
            'assigned_at': conversation.assigned_at.isoformat() if conversation.assigned_at else None,
            'last_message_preview': conversation.last_message_preview,
            'last_message_at': conversation.last_message_at.isoformat() if conversation.last_message_at else None,
            'last_inbound_at': conversation.last_inbound_at.isoformat() if conversation.last_inbound_at else None,
            'contact': {
                'id': str(contact.id),
                'wa_id': contact.wa_id,
                'profile_name': contact.profile_name,
                'internal_name': contact.internal_name,
                'display_name': ContactService.display_name(contact),
            },
            'is_blocked': ContactService.is_blocked(contact.wa_id),
            'assigned_user_id': str(conversation.assigned_user_id) if conversation.assigned_user_id else None,
            'assigned_user_name': assigned.name if assigned is not None else None,
            'meta_window_active': cls.meta_window_active(conversation),
            'department_id': str(conversation.department_id) if conversation.department_id else None,
        }

    @staticmethod
    def ensure_free_text_allowed(conversation):
        if conversation.status == 'closed':
            raise ClosedConversationError()
        if not ConversationService.meta_window_active(conversation):
            raise WhatsApp24hWindowExpiredError()
