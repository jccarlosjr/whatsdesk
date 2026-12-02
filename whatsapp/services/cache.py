from django.core.cache import cache


class WebhookCache:
    MESSAGE_TTL = 86400
    STATUS_TTL = 86400
    LOCK_TTL = 30

    @staticmethod
    def acquire_message(wa_message_id, media_id=''):
        key = f'dedup:msg:{wa_message_id}:{media_id}'
        return cache.add(key, 1, timeout=WebhookCache.MESSAGE_TTL)

    @staticmethod
    def acquire_status(wa_message_id, status):
        key = f'dedup:status:{wa_message_id}:{status}'
        return cache.add(key, 1, timeout=WebhookCache.STATUS_TTL)

    @staticmethod
    def acquire_routing_lock(wa_id):
        return cache.add(f'lock:routing:{wa_id}', 1, timeout=WebhookCache.LOCK_TTL)

    @staticmethod
    def release_routing_lock(wa_id):
        cache.delete(f'lock:routing:{wa_id}')
