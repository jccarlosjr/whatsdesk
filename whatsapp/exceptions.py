from rest_framework import status

from app.exceptions import DomainException


class WhatsappValidationError(DomainException):
    """Exception raised when the payload parameters sent to the WhatsApp API are invalid."""
    def __init__(self, message: str = "Invalid payload parameters sent to the WhatsApp API.", status_code: int = 400):
        super().__init__(message, status_code=status.HTTP_400_BAD_REQUEST)


class WhatsAppRateLimitError(DomainException):
    """Exceção disparada quando o rate limit da API Cloud do WhatsApp é atingido (código 131056)."""

    def __init__(
        self,
        message: str = "Limite de taxa do WhatsApp atingido. Tente novamente mais tarde.",
    ):
        super().__init__(message, status_code=status.HTTP_429_TOO_MANY_REQUESTS)


class WhatsApp24hWindowExpiredError(DomainException):
    """Exceção disparada quando tenta-se enviar texto livre fora da janela de 24 horas (código 131047)."""

    def __init__(
        self,
        message: str = "Janela de atendimento de 24 horas expirada. Envie um template pré-aprovado.",
    ):
        super().__init__(message, status_code=status.HTTP_400_BAD_REQUEST)


class WhatsAppInvalidNumberError(DomainException):
    """Exceção disparada quando o número de telefone não é um WhatsApp válido (código 131026)."""

    def __init__(self, message: str = "O número fornecido não é um WhatsApp válido."):
        super().__init__(message, status_code=status.HTTP_400_BAD_REQUEST)


class BlockedContactError(DomainException):
    def __init__(self, message: str = "Contato bloqueado."):
        super().__init__(message, status_code=status.HTTP_400_BAD_REQUEST)


class ClosedConversationError(DomainException):
    def __init__(self, message: str = "Conversa encerrada não aceita texto livre."):
        super().__init__(message, status_code=status.HTTP_400_BAD_REQUEST)


class ConversationStateError(DomainException):
    def __init__(self, message: str = "Não foi possível alterar a conversa."):
        super().__init__(message, status_code=status.HTTP_400_BAD_REQUEST)
