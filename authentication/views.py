from rest_framework_simplejwt.views import (
    TokenBlacklistView as SimpleTokenBlacklistView,
    TokenObtainPairView as SimpleTokenObtainPairView,
    TokenRefreshView as SimpleTokenRefreshView,
)

from .throttles import LoginRateThrottle, RefreshRateThrottle


class TokenObtainPairView(SimpleTokenObtainPairView):
    throttle_classes = [LoginRateThrottle]


class TokenRefreshView(SimpleTokenRefreshView):
    throttle_classes = [RefreshRateThrottle]


class TokenBlacklistView(SimpleTokenBlacklistView):
    throttle_classes = [RefreshRateThrottle]
