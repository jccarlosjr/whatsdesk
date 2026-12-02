import json
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

from .services.events import InboxEventService


class InboxConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        query = parse_qs(self.scope.get('query_string', b'').decode())
        raw_token = (query.get('token') or [None])[0]
        user = await self._user_from_token(raw_token)
        if user is None:
            await self.close()
            return
        self.user = user
        self.group_name = InboxEventService.group_name(user.id)
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        group_name = getattr(self, 'group_name', None)
        if group_name and self.channel_layer is not None:
            await self.channel_layer.group_discard(group_name, self.channel_name)

    async def inbox_event(self, event):
        await self.send(text_data=json.dumps({
            'event': event.get('event'),
            'data': event.get('data'),
        }))

    @database_sync_to_async
    def _user_from_token(self, raw_token):
        if not raw_token:
            return None
        try:
            access = AccessToken(raw_token)
        except TokenError:
            return None
        user_model = get_user_model()
        user_id = access.get('user_id')
        try:
            user = user_model.objects.get(pk=user_id)
        except user_model.DoesNotExist:
            return None
        if not user.is_active:
            return None
        token_version = access.get('token_version')
        if token_version is not None and token_version != user.token_version:
            return None
        return user
