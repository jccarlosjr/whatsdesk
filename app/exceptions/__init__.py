class AppException(Exception):
    """Base class for all exceptions in the application."""
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class DomainException(AppException):
    """Base class for domain-specific exceptions."""
    pass
