from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.pagination import PageNumberPagination
from rest_framework_simplejwt.authentication import JWTAuthentication
from django.db.models import Q

from app.permissions import DjangoModelPermissions

from app.exceptions import AppException

from .exceptions import BlockedContactError, ConversationStateError, WhatsappValidationError
from .models import Contact, Conversation, MediaFile, Message, MessageTemplate
from .serializers import (
    ContactSerializer,
    ConversationSerializer,
    ConversationUpdateSerializer,
    MessageSerializer,
    MessageTemplateSerializer,
    ReactionSerializer,
    SendMessageSerializer,
    StartTemplateSerializer,
    TransferSerializer,
)
from .services.contact import ContactService
from .services.conversation import ConversationService
from .services.events import InboxEventService
from .services.media import MediaService
from .services.outbound import OutboundMessageService
from .services.template import TemplateService
from .services.webhook import WebhookService


class InboxPagination(PageNumberPagination):
    page_size_query_param = 'page_size'
    max_page_size = 50


class QueryTokenJWTAuthentication(JWTAuthentication):
    def authenticate(self, request):
        header = self.get_header(request)
        if header is not None:
            return super().authenticate(request)
        raw_token = request.query_params.get('token')
        if not raw_token:
            return None
        validated = self.get_validated_token(raw_token)
        return self.get_user(validated), validated


class ContactViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Contact.objects.all().order_by('-created_at')
    serializer_class = ContactSerializer
    permission_classes = [IsAuthenticated, DjangoModelPermissions]
    pagination_class = InboxPagination

    def get_queryset(self):
        queryset = super().get_queryset()
        search = self.request.query_params.get('search')
        if search:
            queryset = queryset.filter(
                Q(wa_id__icontains=search)
                | Q(profile_name__icontains=search)
                | Q(internal_name__icontains=search)
            )
        return queryset

    @action(detail=True, methods=['post'])
    def block(self, request, pk=None):
        contact = self.get_object()
        ContactService.block(contact.wa_id)
        return Response(self.get_serializer(contact).data)

    @action(detail=True, methods=['post'])
    def unblock(self, request, pk=None):
        contact = self.get_object()
        ContactService.unblock(contact.wa_id)
        return Response(self.get_serializer(contact).data)


class MessageTemplateViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = MessageTemplate.objects.all().order_by('name', 'language')
    serializer_class = MessageTemplateSerializer
    permission_classes = [IsAuthenticated, DjangoModelPermissions]
    pagination_class = InboxPagination

    @action(detail=False, methods=['post'])
    def sync(self, request):
        templates = TemplateService.sync()
        return Response(self.get_serializer(templates, many=True).data)


class ConversationViewSet(viewsets.ModelViewSet):
    queryset = Conversation.objects.select_related(
        'contact',
        'assigned_user',
        'department',
    ).order_by('-last_message_at')
    serializer_class = ConversationSerializer
    permission_classes = [IsAuthenticated, DjangoModelPermissions]
    pagination_class = InboxPagination

    def list(self, request, *args, **kwargs):
        ConversationService.close_expired()
        return super().list(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        raise AppException(
            'Use o envio de template para iniciar uma conversa.',
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        conversation = self.get_object()
        serializer = ConversationUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = {}
        if 'status' in serializer.validated_data:
            changes['status'] = serializer.validated_data['status']
        if 'assigned_user_id' in serializer.validated_data:
            changes['assigned_user'] = serializer.validated_data['assigned_user_id']
        if 'department_id' in serializer.validated_data:
            changes['department'] = serializer.validated_data['department_id']
        ConversationService.update(conversation, actor=request.user, **changes)
        conversation.refresh_from_db()
        return Response(self.get_serializer(conversation).data)

    @action(detail=True, methods=['get', 'post'], url_path='messages')
    def messages(self, request, pk=None):
        conversation = self.get_object()
        if request.method == 'GET':
            queryset = conversation.messages.prefetch_related('media_files').order_by('created_at')
            page = self.paginate_queryset(queryset)
            serializer = MessageSerializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = SendMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        message = OutboundMessageService.send(
            conversation,
            request.user,
            **serializer.validated_data,
        )
        return Response(MessageSerializer(message).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path=r'messages/(?P<message_id>[^/.]+)/reactions')
    def react(self, request, pk=None, message_id=None):
        conversation = self.get_object()
        target = get_object_or_404(Message, pk=message_id, conversation=conversation)
        serializer = ReactionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        message = OutboundMessageService.send(
            conversation,
            request.user,
            type='reaction',
            emoji=serializer.validated_data.get('emoji') or '',
            target_message=target,
        )
        return Response(MessageSerializer(message).data)

    @action(detail=True, methods=['patch'])
    def read(self, request, pk=None):
        conversation = self.get_object()
        ConversationService.mark_read(conversation)
        return Response(self.get_serializer(conversation).data)

    @action(detail=True, methods=['post'])
    def reopen(self, request, pk=None):
        conversation = self.get_object()
        ConversationService.reopen(conversation, request.user)
        conversation.refresh_from_db()
        return Response(self.get_serializer(conversation).data)

    @action(detail=True, methods=['patch'])
    def transfer(self, request, pk=None):
        conversation = self.get_object()
        serializer = TransferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        department = conversation.department
        assigned_user = None
        if 'department_id' in serializer.validated_data:
            department = serializer.validated_data['department_id']
        if 'assigned_user_id' in serializer.validated_data:
            assigned_user = serializer.validated_data['assigned_user_id']
        ConversationService.transfer(
            conversation,
            department=department,
            assigned_user=assigned_user,
        )
        conversation.refresh_from_db()
        return Response(self.get_serializer(conversation).data)

    @action(detail=False, methods=['post'], url_path='start_with_template')
    def start_with_template(self, request):
        serializer = StartTemplateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if ContactService.is_blocked(data['wa_id']):
            raise BlockedContactError()
        contact = ContactService.upsert(data['wa_id'])
        conversation = ConversationService.get_or_create_open(contact)
        OutboundMessageService.send(
            conversation,
            request.user,
            type='template',
            template_name=data['template_name'],
            language_code=data['language_code'],
            components=data.get('components') or [],
        )
        conversation.refresh_from_db()
        return Response(self.get_serializer(conversation).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='restart_with_template')
    def restart_with_template(self, request, pk=None):
        conversation = self.get_object()
        serializer = StartTemplateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if ContactService.is_blocked(conversation.contact.wa_id):
            raise BlockedContactError()
        if data['wa_id'] != conversation.contact.wa_id:
            raise WhatsappValidationError('O wa_id não corresponde ao contato da conversa.')
        OutboundMessageService.send(
            conversation,
            request.user,
            type='template',
            template_name=data['template_name'],
            language_code=data['language_code'],
            components=data.get('components') or [],
        )
        if not ConversationService.assume(conversation, request.user):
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
        InboxEventService.publish('conversation.updated', ConversationService.to_payload(conversation))
        return Response(self.get_serializer(conversation).data)


class MediaViewSet(viewsets.ViewSet):
    queryset = MediaFile.objects.all()
    authentication_classes = [QueryTokenJWTAuthentication]
    permission_classes = [IsAuthenticated, DjangoModelPermissions]
    pagination_class = InboxPagination

    def get_queryset(self):
        return self.queryset

    @action(detail=False, methods=['post'], url_path='upload')
    def upload(self, request):
        upload = request.FILES.get('file')
        if upload is None:
            raise WhatsappValidationError('Arquivo obrigatório.')
        return Response(MediaService.upload(upload), status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'], url_path='url')
    def url(self, request, pk=None):
        media = get_object_or_404(self.get_queryset(), pk=pk)
        if media.status == 'pending':
            return Response({'detail': 'Mídia pendente.'}, status=status.HTTP_202_ACCEPTED)
        return Response({'url': MediaService.presigned_url(media)})

    @action(detail=True, methods=['get'], url_path='stream')
    def stream(self, request, pk=None):
        media = get_object_or_404(self.get_queryset(), pk=pk)
        if media.status == 'pending':
            return Response({'detail': 'Mídia pendente.'}, status=status.HTTP_202_ACCEPTED)
        payload, content_type = MediaService.open_stream(media)
        response = HttpResponse(payload, content_type=content_type or media.mime_type)
        response['Content-Length'] = len(payload)
        return response


class WebhookAPIView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        challenge = WebhookService.verify(
            request.query_params.get('hub.mode'),
            request.query_params.get('hub.verify_token'),
            request.query_params.get('hub.challenge'),
        )
        return HttpResponse(challenge or '', content_type='text/plain')

    def post(self, request):
        raw_body = request.body
        header = request.headers.get('X-Hub-Signature-256', '')
        if not WebhookService.signature_is_valid(raw_body, header):
            return Response({'detail': 'Assinatura inválida.'}, status=status.HTTP_403_FORBIDDEN)
        WebhookService.receive(request.data)
        return Response({'status': 'received'})
