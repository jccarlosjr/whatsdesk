from django.db import models
import uuid


class Contact(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    channel = models.CharField(max_length=20, null=False, blank=False, default='whatsapp')
    wa_id = models.CharField(max_length=64, null=False, blank=False, unique=True)
    internal_name = models.CharField(max_length=255, null=True, blank=True)
    profile_name = models.CharField(max_length=255, null=True, blank=True)
    profile_pic_url = models.URLField(max_length=512, null=True, blank=True)
    meta_synced_at = models.DateTimeField(null=True, blank=True)
    email = models.EmailField(max_length=255, null=True, blank=True)
    company = models.CharField(max_length=255, null=True, blank=True)
    document = models.CharField(max_length=50, null=True, blank=True)
    notes_summary = models.TextField(null=True, blank=True)
    opted_out_at = models.DateTimeField(null=True, blank=True)
    blocked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.internal_name or self.profile_name or self.wa_id


class ConversationStatus(models.TextChoices):
    WAITING = 'waiting', 'Waiting'
    ACTIVE = 'active', 'Active'
    CLOSED = 'closed', 'Closed'


class MessageDirection(models.TextChoices):
    INBOUND = 'inbound', 'Inbound'
    OUTBOUND = 'outbound', 'Outbound'


class MessageStatus(models.TextChoices):
    EMPTY = '', 'Empty'
    FAILED = 'failed', 'Failed'
    SENT = 'sent', 'Sent'
    DELIVERED = 'delivered', 'Delivered'
    READ = 'read', 'Read'


class MediaStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    DOWNLOADED = 'downloaded', 'Downloaded'


OPEN_CONVERSATION_STATUSES = (ConversationStatus.WAITING, ConversationStatus.ACTIVE)
META_WINDOW_SECONDS = 24 * 3600


class Conversation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name='conversations')
    assigned_user = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_conversations',
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    department = models.ForeignKey(
        'accounts.Department',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='conversations',
    )
    status = models.CharField(
        max_length=20,
        null=False,
        blank=False,
        choices=ConversationStatus.choices,
        default=ConversationStatus.WAITING,
    )
    unread_count = models.PositiveIntegerField(default=0)
    last_message_preview = models.TextField(null=True, blank=True)
    last_message_at = models.DateTimeField(null=True, blank=True)
    last_inbound_at = models.DateTimeField(null=True, blank=True)
    first_inbound_at = models.DateTimeField(null=True, blank=True)
    first_response_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='closed_conversations',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=['last_message_at'],
                name='ix_conv_last_message',
            ),
            models.Index(
                fields=['status'],
                name='ix_conv_status',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=ConversationStatus.values),
                name='ck_conversation_status',
            ),
            models.UniqueConstraint(
                fields=['contact'],
                condition=models.Q(status__in=OPEN_CONVERSATION_STATUSES),
                name='uniq_open_conversation_per_contact',
            ),
        ]

    def __str__(self):
        return f'{self.contact_id} {self.status}'


class Message(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    wa_message_id = models.CharField(max_length=255, null=False, blank=False, unique=True)
    direction = models.CharField(
        max_length=20,
        null=False,
        blank=False,
        choices=MessageDirection.choices,
        default=MessageDirection.INBOUND,
    )
    type = models.CharField(max_length=50, null=False, blank=False, default='text')
    content = models.JSONField(default=dict)
    status = models.CharField(
        max_length=20,
        blank=True,
        choices=MessageStatus.choices,
        default=MessageStatus.EMPTY,
    )
    sent_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_messages',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=['conversation', 'created_at'],
                name='ix_msg_conv_created',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(direction__in=MessageDirection.values),
                name='ck_message_direction',
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=MessageStatus.values),
                name='ck_message_status',
            ),
        ]


class WebhookEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    channel = models.CharField(max_length=20, null=False, blank=False, default='whatsapp')
    event_type = models.CharField(max_length=100, null=False, blank=False)
    payload = models.JSONField(null=True, blank=True)
    error = models.TextField(null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    created_at = models.DateTimeField(auto_now_add=True)


class MediaFile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    message = models.ForeignKey(
        Message,
        on_delete=models.CASCADE,
        related_name='media_files',
        null=True,
        blank=True,
    )
    wa_media_id = models.CharField(max_length=255, null=False, blank=False)
    storage_key = models.CharField(max_length=1024, null=False, blank=True, default='')
    mime_type = models.CharField(max_length=255, null=False, blank=False)
    file_size = models.PositiveIntegerField(null=False, blank=False, default=0)
    sha256 = models.CharField(max_length=64, null=False, blank=True, default='')
    direction = models.CharField(
        max_length=20,
        null=False,
        blank=False,
        choices=MessageDirection.choices,
    )
    status = models.CharField(
        max_length=20,
        null=False,
        blank=False,
        choices=MediaStatus.choices,
        default=MediaStatus.PENDING,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(direction__in=MessageDirection.values),
                name='ck_media_direction',
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=MediaStatus.values),
                name='ck_media_status',
            ),
        ]


class MessageTemplate(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255, null=False, blank=False)
    business_account_id = models.CharField(max_length=64, null=False, blank=False)
    meta_template_id = models.CharField(max_length=64, null=False, blank=False)
    language = models.CharField(max_length=20, null=False, blank=False, default='pt_BR')
    category = models.CharField(max_length=50, null=False, blank=False, default='UTILITY')
    status = models.CharField(max_length=20, null=False, blank=False, default='APPROVED')
    components = models.JSONField(null=True, blank=True)
    variable_bindings = models.JSONField(null=True, blank=True, default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['name', 'language'],
                name='uniq_template_name_language',
            ),
        ]
