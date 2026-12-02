from celery import Task

from app.celery import app as celery_app


class ProcessInboundMessageTask(Task):
    name = 'whatsapp.tasks.ProcessInboundMessageTask'

    def run(self, message, metadata):
        from whatsapp.services.inbound import InboundService, RoutingLockError

        try:
            saved = InboundService.handle_message(message, metadata)
        except RoutingLockError as exc:
            raise self.retry(exc=exc, countdown=1, max_retries=5)
        if saved is None:
            return None
        pending_ids = list(
            saved.media_files.filter(status='pending').values_list('id', flat=True)
        )
        for media_file_id in pending_ids:
            process_inbound_media.delay(str(media_file_id))
        return str(saved.id)


class ProcessInboundMediaTask(Task):
    name = 'whatsapp.tasks.ProcessInboundMediaTask'

    def run(self, media_file_id):
        from whatsapp.models import MediaFile
        from whatsapp.services.media import MediaService

        media = MediaFile.objects.select_related('message').get(pk=media_file_id)
        MediaService.store_inbound(media.message, media.wa_media_id)
        return str(media.id)


class ProcessStatusUpdateTask(Task):
    name = 'whatsapp.tasks.ProcessStatusUpdateTask'

    def run(self, status_payload):
        from whatsapp.services.inbound import InboundService

        return InboundService.handle_status(status_payload)


class CloseExpiredConversationsTask(Task):
    name = 'whatsapp.tasks.CloseExpiredConversationsTask'

    def run(self):
        from whatsapp.services.conversation import ConversationService
        from whatsapp.services.events import InboxEventService

        closed = ConversationService.close_expired()
        for conversation in closed:
            InboxEventService.publish(
                'conversation.updated',
                ConversationService.to_payload(conversation),
            )
        return len(closed)


process_inbound_message = celery_app.register_task(ProcessInboundMessageTask())
process_inbound_media = celery_app.register_task(ProcessInboundMediaTask())
process_status_update = celery_app.register_task(ProcessStatusUpdateTask())
close_expired_conversations = celery_app.register_task(CloseExpiredConversationsTask())
