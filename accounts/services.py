from rest_framework.exceptions import ValidationError


def deactivate_user(actor, user):
    if actor.pk == user.pk:
        raise ValidationError('You cannot delete your own user.')
    user.is_active = False
    user.save(update_fields=['is_active'])
