from django.contrib.auth import get_user_model
from django.utils.translation import gettext_lazy as gl
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

from accounts.sessions import revoke_user_sessions_by_id


class EmailTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['token_version'] = user.token_version
        token['email'] = user.email
        token['group_ids'] = list(user.groups.values_list('id', flat=True))
        return token

    def validate(self, attrs):
        data = super().validate(attrs)
        data['user'] = { # type: ignore
            'id': self.user.id, # type: ignore
            'email': self.user.email, # type: ignore
            'name': self.user.name, # type: ignore
            'department_id': str(self.user.department_id) if self.user.department_id else None, # type: ignore
            'group_ids': list(self.user.groups.values_list('id', flat=True)), # type: ignore
        }
        return data


class ReplayProtectedTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        raw_refresh = attrs['refresh']
        try:
            refresh = self.token_class(raw_refresh)
        except TokenError:
            self._revoke_family_if_replay(raw_refresh)
            raise

        user_id = refresh.payload.get(api_settings.USER_ID_CLAIM) # type: ignore
        user = None
        if user_id:
            user_model = get_user_model()
            try:
                user = user_model.objects.get(**{api_settings.USER_ID_FIELD: user_id}) # type: ignore
            except user_model.DoesNotExist as exc:
                raise AuthenticationFailed(
                    self.error_messages['no_active_account'],
                    'no_active_account',
                ) from exc

            if not api_settings.USER_AUTHENTICATION_RULE(user): # type: ignore
                raise AuthenticationFailed(
                    self.error_messages['no_active_account'],
                    'no_active_account',
                )

            if refresh.get('token_version') != user.token_version:
                raise TokenError(gl('The token is invalid.'))

        data = {'access': str(refresh.access_token)}

        if api_settings.ROTATE_REFRESH_TOKENS:
            if api_settings.BLACKLIST_AFTER_ROTATION:
                try:
                    refresh.blacklist()
                except AttributeError:
                    pass

            refresh.set_jti()
            refresh.set_exp()
            refresh.set_iat()
            refresh.outstand()
            data['refresh'] = str(refresh)

        return data

    def _revoke_family_if_replay(self, raw_refresh):
        try:
            unverified = self.token_class(raw_refresh, verify=False)
        except TokenError:
            return

        jti = unverified.payload.get(api_settings.JTI_CLAIM) # type: ignore
        if not jti or not BlacklistedToken.objects.filter(token__jti=jti).exists():
            return

        user_id = unverified.payload.get(api_settings.USER_ID_CLAIM) # type: ignore
        if user_id:
            revoke_user_sessions_by_id(user_id)
