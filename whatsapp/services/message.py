from typing import Literal

from django.db import transaction

from ..models import Message
from .events import InboxEventService


MessageStatusApplyResult = Literal[
    "updated",
    "already_applied",
    "not_found",
]

MESSAGE_STATUS_RANK: dict[str, int] = {
    "failed": 0,
    "sent": 1,
    "delivered": 2,
    "read": 3,
}


class MessageStatusService:

    @staticmethod
    def message_status_rank(status_value: str | None) -> int:
        return MESSAGE_STATUS_RANK.get(status_value or "", 0)

    @classmethod
    def apply(
        cls,
        *,
        wa_message_id: str,
        new_status: str,
    ) -> MessageStatusApplyResult:
        if not new_status or not wa_message_id:
            return "not_found"

        message = cls._get_message(wa_message_id=wa_message_id)
        if message is None:
            return "not_found"

        if MessageStatusService.message_status_rank(new_status) <= MessageStatusService.message_status_rank(
            message.status
        ):
            return "already_applied"

        with transaction.atomic():
            message.status = new_status
            message.save(update_fields=["status"])
            message_id = str(message.id)
            conversation_id = str(message.conversation_id)
            stored_wa_message_id = message.wa_message_id

            transaction.on_commit(
                lambda: InboxEventService.publish(
                    'message.status_updated',
                    {
                        'id': message_id,
                        'conversation': conversation_id,
                        'wa_message_id': stored_wa_message_id,
                        'status': new_status,
                    },
                )
            )

        return "updated"

    @staticmethod
    def _get_message(*, wa_message_id: str) -> Message | None:
        return Message.objects.filter(wa_message_id=wa_message_id).first()
