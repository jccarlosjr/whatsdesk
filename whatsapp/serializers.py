from django.contrib.auth import get_user_model
from rest_framework import serializers

from accounts.models import Department

from .models import Contact, Conversation, Message, MessageTemplate
from .services.contact import ContactService
from .services.conversation import ConversationService


class ContactSerializer(serializers.ModelSerializer):
    is_blocked = serializers.SerializerMethodField()

    class Meta:
        model = Contact
        fields = [
            'id',
            'channel',
            'wa_id',
            'internal_name',
            'profile_name',
            'profile_pic_url',
            'meta_synced_at',
            'email',
            'company',
            'document',
            'notes_summary',
            'opted_out_at',
            'is_blocked',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields

    def get_is_blocked(self, obj):
        return ContactService.is_blocked(obj.wa_id)


class ConversationSerializer(serializers.ModelSerializer):
    contact = ContactSerializer(read_only=True)
    meta_window_active = serializers.SerializerMethodField()
    assigned_user_name = serializers.SerializerMethodField()
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Conversation
        fields = [
            'id',
            'contact',
            'assigned_user',
            'assigned_user_name',
            'assigned_at',
            'department',
            'status',
            'unread_count',
            'is_read',
            'last_message_preview',
            'last_message_at',
            'last_inbound_at',
            'first_inbound_at',
            'first_response_at',
            'closed_at',
            'closed_by',
            'meta_window_active',
            'created_at',
        ]
        read_only_fields = fields

    def get_meta_window_active(self, obj):
        return ConversationService.meta_window_active(obj)

    def get_assigned_user_name(self, obj):
        if obj.assigned_user_id is None:
            return None
        return obj.assigned_user.name

    def get_is_read(self, obj):
        return obj.unread_count == 0


class MessageSerializer(serializers.ModelSerializer):
    media_file_id = serializers.SerializerMethodField()
    media_status = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = [
            'id',
            'conversation',
            'wa_message_id',
            'direction',
            'type',
            'content',
            'status',
            'sent_by',
            'media_file_id',
            'media_status',
            'created_at',
        ]

    def _media(self, obj):
        prefetched = getattr(obj, '_prefetched_objects_cache', {})
        if 'media_files' in prefetched:
            files = list(prefetched['media_files'])
            return files[0] if files else None
        return obj.media_files.order_by('created_at').first()

    def get_media_file_id(self, obj):
        media = self._media(obj)
        return str(media.id) if media is not None else None

    def get_media_status(self, obj):
        media = self._media(obj)
        return media.status if media is not None else None


class MessageTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = MessageTemplate
        fields = [
            'id',
            'name',
            'business_account_id',
            'meta_template_id',
            'language',
            'category',
            'status',
            'components',
            'variable_bindings',
            'created_at',
            'updated_at',
        ]


class SendMessageSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=['text', 'image', 'audio', 'video', 'document', 'template'])
    body = serializers.CharField(required=False, allow_blank=True, default='')
    media_id = serializers.CharField(required=False, allow_blank=True, default='')
    media_file_id = serializers.UUIDField(required=False, allow_null=True)
    filename = serializers.CharField(required=False, allow_blank=True, default='')
    template_name = serializers.CharField(required=False, allow_blank=True, default='')
    language_code = serializers.CharField(required=False, allow_blank=True, default='')
    components = serializers.JSONField(required=False)
    reply_to_message_id = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        message_type = attrs['type']
        if message_type == 'text' and not (attrs.get('body') or '').strip():
            raise serializers.ValidationError({'body': 'Texto obrigatório.'})
        if message_type in {'image', 'audio', 'video', 'document'} and not attrs.get('media_id'):
            raise serializers.ValidationError({'media_id': 'Mídia obrigatória.'})
        if message_type == 'template' and not attrs.get('template_name'):
            raise serializers.ValidationError({'template_name': 'Template obrigatório.'})
        if message_type == 'template' and not attrs.get('language_code'):
            raise serializers.ValidationError({'language_code': 'Idioma obrigatório.'})
        return attrs


class ReactionSerializer(serializers.Serializer):
    emoji = serializers.CharField(required=False, allow_blank=True, default='')


class TransferSerializer(serializers.Serializer):
    department_id = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
        required=False,
        allow_null=True,
    )
    assigned_user_id = serializers.PrimaryKeyRelatedField(
        queryset=get_user_model().objects.all(),
        required=False,
        allow_null=True,
    )


class ConversationUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=['waiting', 'active', 'closed'], required=False)
    assigned_user_id = serializers.PrimaryKeyRelatedField(
        queryset=get_user_model().objects.all(),
        required=False,
        allow_null=True,
    )
    department_id = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
        required=False,
        allow_null=True,
    )


class StartTemplateSerializer(serializers.Serializer):
    wa_id = serializers.CharField()
    template_name = serializers.CharField()
    language_code = serializers.CharField()
    components = serializers.JSONField(required=False)
