from django.contrib.auth.models import Permission
from django.db.models import Q


def actor_permission_ids(user):
    """Ids que o ator pode conceder, vindos dos grupos e das permissões diretas. None significa sem limite."""
    if not getattr(user, 'is_authenticated', False):
        return set()
    if user.is_superuser:
        return None

    return set(
        Permission.objects.filter(Q(user=user) | Q(group__user=user))
        .values_list('id', flat=True)
        .distinct()
    )
