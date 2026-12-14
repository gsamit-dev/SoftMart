import filecmp
import shutil
from pathlib import Path

from django.conf import settings
from django.db import migrations


def _move_software_files(source_root, destination_root):
    for relative_directory in ('products/files', 'soft_products/files'):
        source_directory = source_root / relative_directory
        if not source_directory.exists():
            continue
        for source in source_directory.rglob('*'):
            if not source.is_file():
                continue
            destination = destination_root / source.relative_to(source_root)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                if not filecmp.cmp(source, destination, shallow=False):
                    raise RuntimeError(f'Conflicting software file already exists at {destination}')
                source.unlink()
            else:
                shutil.move(str(source), str(destination))


def move_legacy_software_files(apps, schema_editor):
    # This data migration changes real media files. A test database has no
    # corresponding media storage, so never move/delete the developer's files
    # while Django creates its temporary test database.
    connection = schema_editor.connection
    test_database_name = connection.creation._get_test_db_name()
    if connection.settings_dict.get('NAME') == test_database_name:
        return
    _move_software_files(Path(settings.MEDIA_ROOT), Path(settings.PRIVATE_MEDIA_ROOT))


def restore_legacy_software_files(apps, schema_editor):
    connection = schema_editor.connection
    test_database_name = connection.creation._get_test_db_name()
    if connection.settings_dict.get('NAME') == test_database_name:
        return
    _move_software_files(Path(settings.PRIVATE_MEDIA_ROOT), Path(settings.MEDIA_ROOT))


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('catalog', '0006_alter_product_file'),
        ('products', '0009_alter_softproduct_file'),
    ]

    operations = [
        migrations.RunPython(move_legacy_software_files, restore_legacy_software_files),
    ]
