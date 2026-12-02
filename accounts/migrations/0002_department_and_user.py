import django.db.models.deletion
import uuid
from django.db import migrations, models


def move_department_table(apps, schema_editor):
    Department = apps.get_model('whatsapp', 'Department')
    group = Department._meta.get_field('group')
    schema_editor.remove_field(Department, group)
    schema_editor.alter_db_table(Department, 'whatsapp_department', 'accounts_department')


def restore_department_table(apps, schema_editor):
    Department = apps.get_model('whatsapp', 'Department')
    schema_editor.alter_db_table(Department, 'accounts_department', 'whatsapp_department')
    group = Department._meta.get_field('group')
    schema_editor.add_field(Department, group)


def repoint_department_content_type(apps, schema_editor):
    ContentType = apps.get_model('contenttypes', 'ContentType')
    content_type = ContentType.objects.filter(app_label='whatsapp', model='department').first()
    if content_type is None:
        return
    Permission = apps.get_model('auth', 'Permission')
    clash = ContentType.objects.filter(app_label='accounts', model='department').exclude(pk=content_type.pk).first()
    if clash is not None:
        Permission.objects.filter(content_type=clash).delete()
        clash.delete()
    content_type.app_label = 'accounts'
    content_type.save(update_fields=['app_label'])


def restore_department_content_type(apps, schema_editor):
    ContentType = apps.get_model('contenttypes', 'ContentType')
    content_type = ContentType.objects.filter(app_label='accounts', model='department').first()
    if content_type is None:
        return
    content_type.app_label = 'whatsapp'
    content_type.save(update_fields=['app_label'])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0001_initial'),
        ('whatsapp', '0001_initial'),
        ('contenttypes', '0002_remove_content_type_name'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name='Department',
                    fields=[
                        ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                        ('name', models.CharField(max_length=100, unique=True)),
                        ('description', models.TextField(blank=True, null=True)),
                        ('created_at', models.DateTimeField(auto_now_add=True)),
                        ('updated_at', models.DateTimeField(auto_now=True)),
                    ],
                    options={
                        'ordering': ['name'],
                    },
                ),
            ],
            database_operations=[
                migrations.RunPython(move_department_table, restore_department_table),
            ],
        ),
        migrations.RunPython(repoint_department_content_type, restore_department_content_type),
        migrations.RemoveField(
            model_name='user',
            name='first_name',
        ),
        migrations.RemoveField(
            model_name='user',
            name='last_name',
        ),
        migrations.AddField(
            model_name='user',
            name='department',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='users',
                to='accounts.department',
            ),
        ),
    ]
