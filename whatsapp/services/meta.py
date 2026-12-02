WHATSAPP_TEXT_MAX_CHARS = 4096

class MetaOutBoundService:

    @staticmethod
    def format_agent_outbound_text(sender: str, body: str) -> str:
        """
        Prefix shown at the client app. Enter at the meta limit count.
        """
        return f"*_{sender}_*\n{body}"

    @staticmethod
    def outbound_text_limit_detail(sender: str, body: str) -> str | None:
        """
        Returns a string with the character count and limit for the outbound message.
        """
        formatted = MetaOutBoundService.format_agent_outbound_text(sender, body)
        length = len(formatted)
        if length <= WHATSAPP_TEXT_MAX_CHARS:
            return None
        excess = length - WHATSAPP_TEXT_MAX_CHARS
        return (
            "The message is too long for whatsapp."
            f"The sent text has {length} characters, which exceeds the limit of {WHATSAPP_TEXT_MAX_CHARS} characters by {excess} characters."
            f"{excess} characters must be removed from the message."
        )

    @staticmethod
    def friendly_outbound_text_failure(
        sender: str,
        body: str,
        error: Exception,
    ) -> str | None:
        """
        Translate the outbound text failure message when the precheck is not enough.
        """
        raw = str(error).lower()
        if not any(
            token in raw
            for token in (
            "4096",
            "too long",
            "characters long",
            "message is too long",
            "text too long",
            "longa demais",
            )
        ):
            return None
        return MetaOutBoundService.outbound_text_limit_detail(sender, body) or (
            "The message is too long for whatsapp. The limit is 4096 characters. Please reduce the message length."
        )
