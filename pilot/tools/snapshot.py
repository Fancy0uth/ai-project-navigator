"""Private Django/PostgreSQL snapshots. Restore only a trusted archive into a new, empty instance."""

import argparse
import io
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import django
from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.management import call_command
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "siteconfig.settings")
django.setup()
Group = apps.get_model("auth", "Group")
User = apps.get_model("auth", "User")
Attachment = apps.get_model("flow", "Attachment")


def version():
    return sorted(name for app, name in MigrationRecorder(connection).applied_migrations() if app == "flow")


class SnapshotEncoder(DjangoJSONEncoder):
    def default(self, value):
        # The browser JSON encoder truncates fractions to milliseconds, while PostgreSQL stores microseconds.
        if isinstance(value, datetime):
            return value.isoformat()
        return super().default(value)


def stored_models():
    return serializers.sort_dependencies(
        [(apps.get_app_config("auth"), [Group, User]), (apps.get_app_config("flow"), None)],
        allow_cycles=True,
    )


def export_records():
    for model in stored_models():
        yield from model._base_manager.order_by("pk").iterator(chunk_size=500)


def counts():
    return {model.__name__: model._base_manager.count() for model in stored_models()}


def file_key(name):
    key = PurePosixPath(name)
    if (
        key.is_absolute()
        or key.parts[:1] != ("project",)
        or len(key.parts) != 3
        or not key.parts[1].isdigit()
    ):
        raise ValueError("Unexpected storage path")
    if not key.parts[2].isalnum() or key.as_posix() != name:
        raise ValueError("Unexpected storage name")
    return name


def inspect_archive(archive):
    index = json.loads(archive.read("manifest.json"))
    expected = {"database.json", "manifest.json"} | {"uploads/" + file_key(name) for name in index["files"]}
    if set(archive.namelist()) != expected or len(archive.namelist()) != len(expected):
        raise ValueError("Archive index does not match contents")
    if archive.testzip() is not None or index["format"] != 1:
        raise ValueError("Invalid or damaged archive")
    if len(index["files"]) != index["counts"]["Attachment"]:
        raise ValueError("Missing file in manifest")
    return index


def backup():
    folder = Path(settings.RUNTIME) / "backups"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = folder / datetime.now().strftime("puchuang-%Y%m%d-%H%M%S-%f.zip")
    with TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp) / "snapshot.zip"
        with transaction.atomic(), ZipFile(path, "x", compression=ZIP_DEFLATED, compresslevel=5) as archive:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            index = {"format": 1, "migrations": version(), "counts": counts(), "files": []}
            with (
                archive.open("database.json", "w", force_zip64=True) as dest,
                io.TextIOWrapper(dest, encoding="utf-8") as stream,
            ):
                serializers.serialize(
                    "json",
                    export_records(),
                    use_natural_foreign_keys=True,
                    stream=stream,
                    cls=SnapshotEncoder,
                )
            for item in Attachment.objects.order_by("pk").iterator():
                name = file_key(item.file.name)
                archive.write(item.file.path, "uploads/" + name)
                index["files"].append(name)
            archive.writestr("manifest.json", json.dumps(index))
        with ZipFile(path) as archive:
            inspect_archive(archive)
        os.chmod(path, 0o600)
        path.rename(destination)
    print("Backup verified:", destination)
    print(index["counts"])


def restore(archive, index, confirm):
    if confirm != connection.settings_dict["NAME"]:
        raise ValueError("Use --confirm-database with the empty destination database name")
    if version() != index["migrations"]:
        raise ValueError("Use the same release and migrations as the backup, then upgrade after restore")
    media = Path(settings.MEDIA_ROOT)
    if any(counts().values()) or (media.exists() and any(media.iterdir())):
        raise ValueError("Restore requires an empty database and empty upload directory")
    media.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(dir=media.parent) as tmp, transaction.atomic():
        path = Path(tmp) / "database.json"
        with path.open("xb") as target, archive.open("database.json") as source:
            shutil.copyfileobj(source, target)
        call_command("loaddata", str(path), verbosity=0)
        restored = counts()
        if any(restored.get(name) != value for name, value in index["counts"].items()) or set(
            Attachment.objects.values_list("file", flat=True)
        ) != set(index["files"]):
            raise ValueError("Data verification failed")
        for name in index["files"]:
            upload = media / file_key(name)
            upload.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with upload.open("xb") as target, archive.open("uploads/" + name) as source:
                shutil.copyfileobj(source, target)
            os.chmod(upload, 0o600)
    print("Restored into", confirm, index["counts"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["backup", "verify", "restore"])
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--confirm-database")
    args = parser.parse_args()
    if args.action == "backup":
        backup()
    elif args.file is None:
        parser.error("Choose a snapshot")
    else:
        with ZipFile(args.file) as archive:
            index = inspect_archive(archive)
            if args.action == "verify":
                print("Verified", index["migrations"][-1], index["counts"])
            else:
                restore(archive, index, args.confirm_database)


if __name__ == "__main__":
    main()
