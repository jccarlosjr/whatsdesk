import hashlib
import subprocess

from asgiref.sync import async_to_sync

from ..exceptions import WhatsappValidationError
from app.services.storage import S3Storage, StorageService

from ..models import MediaFile
from .events import InboxEventService
from .validators import ValidatorsService
from .whatsapp import WhatsappClient


class AudioConverter:
    @staticmethod
    def to_ogg(file_bytes, filename, content_type):
        name = filename or 'audio'
        mime = (content_type or '').split(';', 1)[0].strip().lower()
        if mime != 'audio/webm' and not name.lower().endswith('.webm'):
            return file_bytes, name, content_type or 'application/octet-stream'
        completed = subprocess.run(
            ['ffmpeg', '-y', '-i', 'pipe:0', '-c:a', 'libopus', '-f', 'ogg', 'pipe:1'],
            input=file_bytes,
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0 or not completed.stdout:
            detail = completed.stderr.decode('utf-8', errors='replace')[-500:]
            raise WhatsappValidationError(f'Falha ao converter áudio para ogg. {detail}')
        stem = name.rsplit('.', 1)[0] or 'audio'
        return completed.stdout, f'{stem}.ogg', 'audio/ogg'


class MediaService:
    @staticmethod
    def upload(file):
        raw = file.read()
        filename = getattr(file, 'name', None) or 'upload'
        content_type = getattr(file, 'content_type', None) or 'application/octet-stream'
        raw, filename, content_type = AudioConverter.to_ogg(raw, filename, content_type)
        ValidatorsService.validate_media_file(len(raw), content_type)

        client = WhatsappClient.from_settings()
        media_id = async_to_sync(client.upload_media)(filename, raw, content_type)
        digest = hashlib.sha256(raw).hexdigest()
        storage = S3Storage()
        async_to_sync(storage.ensure_bucket_exists)()
        storage_key = StorageService.build_media_storage_key('whatsapp', 'outbound', digest, filename)
        async_to_sync(storage.upload_file)(raw, storage_key, content_type)
        media_file = MediaFile.objects.create(
            wa_media_id=media_id,
            storage_key=storage_key,
            mime_type=content_type,
            file_size=len(raw),
            sha256=digest,
            direction='outbound',
            status='downloaded',
        )
        return {'media_id': media_id, 'media_file_id': str(media_file.id)}

    @staticmethod
    def store_inbound(message, wa_media_id):
        media_file = MediaFile.objects.filter(message=message, wa_media_id=wa_media_id).first()
        if media_file is None:
            media_file = MediaFile.objects.create(
                message=message,
                wa_media_id=wa_media_id,
                mime_type='application/octet-stream',
                direction='inbound',
                status='pending',
            )

        client = WhatsappClient.from_settings()
        metadata = async_to_sync(client.get_media_metadata)(wa_media_id)
        download_url = metadata.get('url')
        if not download_url:
            raise WhatsappValidationError('A Meta não retornou a URL da mídia.')
        file_bytes = async_to_sync(client.download_media_bytes)(download_url)
        digest = hashlib.sha256(file_bytes).hexdigest()
        expected = metadata.get('sha256')
        if expected and expected != digest:
            raise WhatsappValidationError('O hash da mídia não confere com o informado pela Meta.')

        mime_type = metadata.get('mime_type') or media_file.mime_type or 'application/octet-stream'
        storage = S3Storage()
        async_to_sync(storage.ensure_bucket_exists)()
        storage_key = StorageService.build_media_storage_key(
            'whatsapp',
            'inbound',
            str(message.id),
            wa_media_id,
        )
        async_to_sync(storage.upload_file)(file_bytes, storage_key, mime_type)
        media_file.storage_key = storage_key
        media_file.mime_type = mime_type
        media_file.file_size = len(file_bytes)
        media_file.sha256 = digest
        media_file.status = 'downloaded'
        media_file.save(update_fields=['storage_key', 'mime_type', 'file_size', 'sha256', 'status'])
        InboxEventService.publish(
            'media.ready',
            {
                'id': str(media_file.id),
                'message_id': str(message.id),
                'conversation_id': str(message.conversation_id),
                'wa_media_id': wa_media_id,
                'mime_type': mime_type,
                'status': media_file.status,
            },
        )
        return media_file

    @staticmethod
    def presigned_url(media_file):
        storage = S3Storage()
        return async_to_sync(storage.generate_presigned_url)(media_file.storage_key)

    @staticmethod
    def open_stream(media_file):
        storage = S3Storage()
        return async_to_sync(storage.download_file)(media_file.storage_key)
