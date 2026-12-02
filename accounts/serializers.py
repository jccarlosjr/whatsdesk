
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from app.rbac import actor_permission_ids
from .sessions import revoke_user_sessions_by_id

from .models import Department


class PermissionSerializer(serializers.ModelSerializer):
    app_label = serializers.CharField(source='content_type.app_label', read_only=True)
    model = serializers.CharField(source='content_type.model', read_only=True)

    class Meta:
        model = Permission
        fields = ['id', 'name', 'codename', 'app_label', 'model']


class GroupSerializer(serializers.ModelSerializer):
    permissions = PermissionSerializer(many=True, read_only=True)
    permission_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Permission.objects.all(),
        source='permissions',
        write_only=True,
        required=False,
    )

    class Meta:
        model = Group
        fields = ['id', 'name', 'permissions', 'permission_ids']

    def validate_permission_ids(self, permissions):
        self._reject_escalation(permissions)
        return permissions

    def _reject_escalation(self, permissions):
        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        if actor is None or not actor.is_authenticated or actor.is_superuser:
            return

        allowed = actor_permission_ids(actor)
        incoming = {permission.id for permission in permissions}
        if not incoming <= allowed: # type: ignore
            raise serializers.ValidationError(
                'You cannot grant permissions that you do not have.'
            )


class DepartmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Department
        fields = [
            'id',
            'name',
            'description',
            'created_at',
            'updated_at',
        ]


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False)
    groups = GroupSerializer(many=True, read_only=True)
    department_id = serializers.PrimaryKeyRelatedField(
        source='department',
        queryset=Department.objects.all(),
        required=False,
        allow_null=True,
    )
    group_ids = serializers.PrimaryKeyRelatedField(
        source='groups',
        many=True,
        queryset=Group.objects.all(),
        required=False,
        write_only=True,
    )

    class Meta:
        model = get_user_model()
        fields = [
            'id',
            'email',
            'name',
            'password',
            'department_id',
            'groups',
            'group_ids',
            'is_active',
            'is_staff',
            'is_superuser',
            'date_joined',
            'last_login',
        ]
        read_only_fields = ['id', 'date_joined', 'last_login']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        if actor is None or not actor.is_superuser:
            for field_name in ('is_staff', 'is_superuser'):
                self.fields[field_name].read_only = True

    def validate_email(self, value):
        return get_user_model().objects.normalize_email(value)

    def validate_password(self, value):
        validate_password(value, self.instance)
        return value

    def validate(self, attrs):
        if self.instance is None and not attrs.get('password'):
            raise serializers.ValidationError({'password': 'This field is required.'})
        self._reject_group_escalation(attrs.get('groups', serializers.empty))
        return attrs

    def _reject_group_escalation(self, groups):
        if groups is serializers.empty:
            return

        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        if actor is None or not actor.is_authenticated or actor.is_superuser:
            return

        allowed = actor_permission_ids(actor)
        incoming = set(
            Permission.objects.filter(group__in=groups).values_list('id', flat=True)
        )
        if not incoming <= allowed: # type: ignore
            raise serializers.ValidationError({
                'group_ids': 'You cannot assign a group with permissions that you do not have.'
            })

    def create(self, validated_data):
        password = validated_data.pop('password')
        groups = validated_data.pop('groups', None)
        user = get_user_model().objects.create_user(password=password, **validated_data)
        if groups is not None:
            user.groups.set(groups)
        return user

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        groups = validated_data.pop('groups', serializers.empty)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if password:
            instance.set_password(password)
        instance.save()
        if groups is not serializers.empty:
            instance.groups.set(groups)
        if password:
            revoke_user_sessions_by_id(instance.pk)
        return instance


class MeSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False)
    groups = GroupSerializer(many=True, read_only=True)
    department_id = serializers.PrimaryKeyRelatedField(source='department', read_only=True)

    class Meta:
        model = get_user_model()
        fields = ['id', 'email', 'name', 'department_id', 'groups', 'password']
        read_only_fields = ['id', 'email', 'department_id', 'groups']

    def validate_password(self, value):
        validate_password(value, self.instance)
        return value

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if password:
            instance.set_password(password)
        instance.save()
        if password:
            revoke_user_sessions_by_id(instance.pk)
        return instance
