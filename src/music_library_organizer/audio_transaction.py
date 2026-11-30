"""Stage an audio edit and persist a byte-exact preimage before publishing it."""
import hashlib
import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: the containing-directory flock is unavailable.
    fcntl = None


def digest(path):
    with Path(path).open("rb") as stream:
        value = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
        return value.hexdigest()


@contextmanager
def directory_lock(directory):
    if fcntl is None:
        yield
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def staged(source, directory):
    fd, name = tempfile.mkstemp(prefix=".music-edit-", suffix=source.suffix, dir=directory)
    os.close(fd)
    copy = Path(name)
    try:
        shutil.copy2(source, copy)
        yield copy
    finally:
        copy.unlink(missing_ok=True)


def flush_file(path):
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def publish_edit(target, edit, journal, record):
    target = Path(target)
    with directory_lock(target.parent), staged(target, target.parent) as copy:
        before = digest(copy)
        entry = edit(copy)
        if entry is None:
            return False
        after = digest(copy)
        flush_file(copy)
        if digest(target) != before:
            raise OSError(f"Audio changed during tag edit: {target}")
        if journal is not None:
            backups = Path(journal).parent / (Path(journal).name + ".preimages")
            backups.mkdir(parents=True, exist_ok=True)
            backup = backups / before
            if not backup.exists():
                with staged(target, backups) as original:
                    if digest(original) != before:
                        raise OSError(f"Audio changed while saving the original: {target}")
                    flush_file(original)
                    os.replace(original, backup)
            elif digest(backup) != before:
                raise OSError(f"Invalid audio backup: {backup}")
            record(dict(entry, path=str(target.absolute()), before_sha256=before,
                        after_sha256=after, backup=str(backup.absolute())))
        os.replace(copy, target)
        return True


def restore_entry(entry, execute=True, projected_hash=None):
    target = Path(entry["path"])
    with directory_lock(target.parent):
        current = projected_hash if not execute and projected_hash is not None else digest(target)
        if current == entry["before_sha256"]:
            return False  # Already reverted, or journaled just before an interrupted publish.
        if current != entry["after_sha256"]:
            raise ValueError(f"file changed since tag apply; refusing rollback: {target.name}")
        source = Path(entry["backup"])
        if digest(source) != entry["before_sha256"]:
            raise ValueError(f"audio backup checksum mismatch: {source}")
        if execute:
            with staged(source, target.parent) as copy:
                flush_file(copy)
                os.replace(copy, target)
        return True
