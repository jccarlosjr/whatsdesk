from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.contrib.auth import get_user_model


class InboxEventService:
    EVENT_TYPE = 'inbox.event'

    @staticmethod
    def group_name(user_id):
        return f'user_{user_id}'

    @classmethod
    def publish(cls, event, payload):
        channel_layer = get_channel_layer()
        if channel_layer is None:
            return
        user_ids = get_user_model().objects.filter(is_active=True).values_list('id', flat=True)
        message = {
            'type': cls.EVENT_TYPE,
            'event': event,
            'data': payload,
        }
        sender = async_to_sync(channel_layer.group_send)
        for user_id in user_ids:
            sender(cls.group_name(user_id), message)
