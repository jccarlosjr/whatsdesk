from rest_framework.throttling import AnonRateThrottle


class LoginRateThrottle(AnonRateThrottle):
    """Limita tentativas repetidas de login por IP."""

    scope = 'auth_login'


class RefreshRateThrottle(AnonRateThrottle):
    """Limita rajadas de refresh e de reutilização de token por IP."""

    scope = 'auth_refresh'