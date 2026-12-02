from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from app.permissions import DjangoModelPermissions
from .models import Department
from .serializers import DepartmentSerializer, GroupSerializer, MeSerializer, PermissionSerializer, UserSerializer
from .services import deactivate_user


class AccountPagination(PageNumberPagination):
    page_size_query_param = 'page_size'
    max_page_size = 50


class DepartmentViewSet(viewsets.ModelViewSet):
    queryset = Department.objects.order_by('name')
    serializer_class = DepartmentSerializer
    permission_classes = [IsAuthenticated, DjangoModelPermissions]
    pagination_class = AccountPagination


class UserViewSet(viewsets.ModelViewSet):
    queryset = get_user_model().objects.select_related('department').prefetch_related(
        'groups__permissions__content_type',
    )
    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated, DjangoModelPermissions]

    def get_permissions(self):
        if self.action == 'me':
            return [IsAuthenticated()]
        return super().get_permissions()

    @action(detail=False, methods=['get', 'patch'])
    def me(self, request):
        if request.method == 'GET':
            return Response(MeSerializer(request.user).data)

        serializer = MeSerializer(
            request.user,
            data=request.data,
            partial=True,
            context={'request': request},
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def perform_destroy(self, instance):
        deactivate_user(self.request.user, instance)


class GroupViewSet(viewsets.ModelViewSet):
    queryset = Group.objects.prefetch_related('permissions__content_type').order_by('name')
    serializer_class = GroupSerializer
    permission_classes = [IsAuthenticated, DjangoModelPermissions]


class PermissionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Permission.objects.select_related('content_type').order_by(
        'content_type__app_label',
        'codename',
    )
    serializer_class = PermissionSerializer
    permission_classes = [IsAuthenticated, DjangoModelPermissions]
