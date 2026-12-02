from django.contrib import admin

from .models import (
    Contact,
    Conversation,
    MediaFile,
    Message,
    MessageTemplate,
    WebhookEvent,
)


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = ('wa_id', 'profile_name', 'internal_name', 'channel')
    search_fields = ('wa_id', 'profile_name', 'internal_name')


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ('id', 'contact', 'status', 'assigned_user', 'last_message_at')
    list_filter = ('status',)


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ('wa_message_id', 'direction', 'type', 'status', 'created_at')
    search_fields = ('wa_message_id',)


@admin.register(WebhookEvent)
class WebhookEventAdmin(admin.ModelAdmin):
    list_display = ('event_type', 'channel', 'received_at')


@admin.register(MediaFile)
class MediaFileAdmin(admin.ModelAdmin):
    list_display = ('wa_media_id', 'direction', 'status', 'mime_type')


@admin.register(MessageTemplate)
class MessageTemplateAdmin(admin.ModelAdmin):
    list_display = ('name', 'language', 'status', 'category')
    search_fields = ('name',)
