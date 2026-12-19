"""Tests for advocu.files.write_file."""

import os
import stat

import pytest

from advocu.files import write_file


def test_write_file_exclusive_and_overwrite(tmp_path):
    target = tmp_path / "sub" / "secret.txt"
    write_file(target, b"v1", overwrite=False, mode=0o600)
    assert target.read_bytes() == b"v1"
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600

    with pytest.raises(FileExistsError):
        write_file(target, b"v2", overwrite=False)

    write_file(target, b"v2", overwrite=True, mode=0o600)
    assert target.read_bytes() == b"v2"
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_write_file_replaces_symlink_without_following(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"untouched")
    link = tmp_path / "link.txt"
    link.symlink_to(victim)

    write_file(link, b"new", overwrite=True)
    assert not link.is_symlink()
    assert link.read_bytes() == b"new"
    assert victim.read_bytes() == b"untouched"
