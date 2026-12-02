import hashlib
import hmac
import json
from datetime import timedelta

from channels.layers import channel_layers
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from app.asgi import application
from whatsapp.exceptions import ClosedConversationError, WhatsApp24hWindowExpiredError
from whatsapp.models import Contact, Conversation, Message, WebhookEvent
from whatsapp.services.contact import ContactService
from whatsapp.services.conversation import ConversationService
from whatsapp.services.inbound import InboundService
from whatsapp.services.message import MessageStatusService
from whatsapp.services.webhook import WebhookService
from app.celery import app as celery_app


LOC_MEM = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'inbox-tests',
    }
}
IN_MEMORY_CHANNELS = {
    'default': {
        'BACKEND': 'channels.layers.InMemoryChannelLayer',
    }
}


@override_settings(CACHES=LOC_MEM, CHANNEL_LAYERS=IN_MEMORY_CHANNELS)
class InboxRuleTests(TestCase):
    def setUp(self):
        cache.clear()
        channel_layers.backends.clear()
        self.user = get_user_model().objects.create_superuser(
            email='admin@example.com',
            password='password123',
            name='Admin',
        )
        self.contact = Contact.objects.create(wa_id='5511999999999', profile_name='Ana')
        self.conversation = Conversation.objects.create(
            contact=self.contact,
            status='active',
            last_inbound_at=timezone.now(),
        )

    def test_window_and_closed_conversation(self):
        self.assertTrue(ConversationService.meta_window_active(self.conversation))
        self.conversation.last_inbound_at = timezone.now() - timedelta(hours=25)
        self.conversation.save(update_fields=['last_inbound_at'])
        self.assertFalse(ConversationService.meta_window_active(self.conversation))
        with self.assertRaises(WhatsApp24hWindowExpiredError):
            ConversationService.ensure_free_text_allowed(self.conversation)

        self.conversation.status = 'closed'
        self.conversation.last_inbound_at = timezone.now()
        self.conversation.save(update_fields=['status', 'last_inbound_at'])
        with self.assertRaises(ClosedConversationError):
            ConversationService.ensure_free_text_allowed(self.conversation)

    def test_close_expired_limits_open_conversations(self):
        self.conversation.last_inbound_at = timezone.now() - timedelta(hours=25)
        self.conversation.save(update_fields=['last_inbound_at'])
        closed = ConversationService.close_expired()
        self.assertEqual(len(closed), 1)
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.status, 'closed')
        self.assertIsNone(self.conversation.closed_by_id)
        self.assertIsNotNone(self.conversation.closed_at)

    def test_dedup_cache(self):
        from whatsapp.services.cache import WebhookCache

        self.assertFalse(WebhookService.signature_is_valid(b'{}', ''))
        self.assertTrue(WebhookCache.acquire_message('wamid.1'))
        self.assertFalse(WebhookCache.acquire_message('wamid.1'))
        self.assertTrue(WebhookCache.acquire_message('wamid.1', 'media-1'))

    def test_status_rank_is_monotonic(self):
        message = Message.objects.create(
            conversation=self.conversation,
            wa_message_id='wamid.status',
            direction='outbound',
            type='text',
            content={'text': {'body': 'oi'}},
            status='sent',
        )
        self.assertEqual(
            MessageStatusService.apply(wa_message_id=message.wa_message_id, new_status='delivered'),
            'updated',
        )
        message.refresh_from_db()
        self.assertEqual(message.status, 'delivered')
        self.assertEqual(
            MessageStatusService.apply(wa_message_id=message.wa_message_id, new_status='sent'),
            'already_applied',
        )
        message.refresh_from_db()
        self.assertEqual(message.status, 'delivered')
        self.assertEqual(
            MessageStatusService.apply(wa_message_id='missing', new_status='read'),
            'not_found',
        )

    def test_blocked_contact_refuses_inbound(self):
        ContactService.block(self.contact.wa_id)
        result = InboundService.handle_message(
            {
                'from': self.contact.wa_id,
                'id': 'wamid.blocked',
                'type': 'text',
                'text': {'body': 'oi'},
            },
            {'contacts': []},
        )
        self.assertIsNone(result)
        self.assertFalse(Message.objects.filter(wa_message_id='wamid.blocked').exists())

    def test_tasks_are_registered(self):
        self.assertIn('whatsapp.tasks.CloseExpiredConversationsTask', celery_app.tasks)
        self.assertIn('whatsapp.tasks.ProcessInboundMessageTask', celery_app.tasks)
        self.assertIn('whatsapp.tasks.ProcessInboundMediaTask', celery_app.tasks)
        self.assertIn('whatsapp.tasks.ProcessStatusUpdateTask', celery_app.tasks)

    def test_webhook_and_inbox_http(self):
        client = APIClient()
        verify = client.get(
            '/whatsapp/webhooks/whatsapp/',
            {'hub.mode': 'subscribe', 'hub.verify_token': 'local-verify-token', 'hub.challenge': '123'},
        )
        self.assertEqual(verify.status_code, 200)
        self.assertEqual(verify.content, b'123')

        refused = client.get(
            '/whatsapp/webhooks/whatsapp/',
            {'hub.mode': 'subscribe', 'hub.verify_token': 'wrong', 'hub.challenge': '123'},
        )
        self.assertEqual(refused.status_code, 403)

        raw = json.dumps({'entry': []}).encode()
        bad = client.post(
            '/whatsapp/webhooks/whatsapp/',
            data=raw,
            content_type='application/json',
            HTTP_X_HUB_SIGNATURE_256='sha256=deadbeef',
        )
        self.assertEqual(bad.status_code, 403)
        self.assertEqual(WebhookEvent.objects.count(), 0)

        from django.conf import settings
        digest = hmac.new(settings.WHATSAPP_APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        good = client.post(
            '/whatsapp/webhooks/whatsapp/',
            data=raw,
            content_type='application/json',
            HTTP_X_HUB_SIGNATURE_256=f'sha256={digest}',
        )
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.json()['status'], 'received')
        self.assertEqual(WebhookEvent.objects.count(), 1)

        anonymous = client.get('/whatsapp/conversations/')
        self.assertEqual(anonymous.status_code, 401)
        client.force_authenticate(self.user)
        listing = client.get('/whatsapp/conversations/')
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()['count'], 1)

        self.conversation.last_inbound_at = timezone.now() - timedelta(hours=30)
        self.conversation.save(update_fields=['last_inbound_at'])
        expired = client.post(
            f'/whatsapp/conversations/{self.conversation.id}/messages/',
            {'type': 'text', 'body': 'olá'},
            format='json',
        )
        self.assertEqual(expired.status_code, 400)

        self.conversation.status = 'closed'
        self.conversation.last_inbound_at = timezone.now()
        self.conversation.save(update_fields=['status', 'last_inbound_at'])
        closed = client.post(
            f'/whatsapp/conversations/{self.conversation.id}/messages/',
            {'type': 'text', 'body': 'olá'},
            format='json',
        )
        self.assertEqual(closed.status_code, 400)
        self.assertIn('encerrada', closed.json()['detail'].lower())

@override_settings(CACHES=LOC_MEM, CHANNEL_LAYERS=IN_MEMORY_CHANNELS)
class InboxSocketTests(TransactionTestCase):
    def setUp(self):
        channel_layers.backends.clear()
        self.user = get_user_model().objects.create_superuser(
            email='socket@example.com',
            password='password123',
            name='Socket',
        )
        self.token = str(AccessToken.for_user(self.user))

    async def test_websocket_token(self):
        headers = [(b'origin', b'http://localhost')]
        communicator = WebsocketCommunicator(
            application,
            f'/ws/inbox/?token={self.token}',
            headers=headers,
        )
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        await communicator.disconnect()

        rejected = WebsocketCommunicator(
            application,
            '/ws/inbox/?token=invalid',
            headers=headers,
        )
        connected, _ = await rejected.connect()
        self.assertFalse(connected)
