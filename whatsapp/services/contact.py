from django.utils import timezone

from ..models import Contact


class ContactService:
    @staticmethod
    def upsert(wa_id, profile_name=''):
        contact, _created = Contact.objects.get_or_create(
            wa_id=wa_id,
            defaults={
                'channel': 'whatsapp',
                'profile_name': profile_name or None,
            },
        )
        if profile_name and contact.profile_name != profile_name:
            contact.profile_name = profile_name
            contact.save(update_fields=['profile_name', 'updated_at'])
        return contact

    @staticmethod
    def is_blocked(wa_id):
        return Contact.objects.filter(wa_id=wa_id, blocked_at__isnull=False).exists()

    @staticmethod
    def block(wa_id):
        contact = Contact.objects.filter(wa_id=wa_id).first()
        if contact is None:
            return None
        if contact.blocked_at is None:
            contact.blocked_at = timezone.now()
            contact.save(update_fields=['blocked_at', 'updated_at'])
        return contact

    @staticmethod
    def unblock(wa_id):
        Contact.objects.filter(wa_id=wa_id, blocked_at__isnull=False).update(
            blocked_at=None,
            updated_at=timezone.now(),
        )

    @staticmethod
    def display_name(contact):
        return contact.internal_name or contact.profile_name or contact.wa_id
