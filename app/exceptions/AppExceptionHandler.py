from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler

from app.exceptions import AppException


class AppExceptionHandler:
    @staticmethod
    def handle(exc, context):
        if isinstance(exc, AppException):
            return Response({'detail': exc.message}, status=exc.status_code)
        if isinstance(exc, ValidationError):
            return Response({'detail': exc.messages}, status=status.HTTP_400_BAD_REQUEST)
        return exception_handler(exc, context)


handle = AppExceptionHandler.handle
