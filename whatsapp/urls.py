from django.urls import path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register('contacts', views.ContactViewSet, basename='contact')
router.register('templates', views.MessageTemplateViewSet, basename='messagetemplate')
router.register('conversations', views.ConversationViewSet, basename='conversation')
router.register('media', views.MediaViewSet, basename='media')

urlpatterns = router.urls + [
    path('webhooks/whatsapp/', views.WebhookAPIView.as_view(), name='whatsapp-webhook'),
]
