from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)


@transaction.atomic
def revoke_user_sessions_by_id(user_id):
    """Invalida access tokens já emitidos e coloca os refresh tokens na blacklist."""
    user_model = get_user_model()
    user_model.objects.filter(pk=user_id).update(token_version=F('token_version') + 1)
    outstanding = OutstandingToken.objects.filter(user_id=user_id)
    for outstanding_token in outstanding:
        BlacklistedToken.objects.get_or_create(token=outstanding_token)
