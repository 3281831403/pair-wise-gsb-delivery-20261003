from __future__ import annotations
import argparse
from base64 import urlsafe_b64encode
import contextlib
import csv
from datetime import datetime, timezone
import hashlib
from io import StringIO
import logging
import os
import os.path as osp
import re
import stat
import tempfile
from pathlib import Path
from types import SimpleNamespace
import zipfile

from flit_core import __version__
from . import common

log = logging.getLogger(__name__)

wheel_file_template = f"""\
Wheel-Version: 1.0
Generator: flit {__version__}
Root-Is-Purelib: true
"""

def _write_wheel_file(f, supports_py2=False):
    f.write(wheel_file_template)
    if supports_py2:
        f.write("Tag: py2-none-any\n")
    f.write("Tag: py3-none-any\n")


def _set_zinfo_mode(zinfo, mode):
    # Set the bits for the mode
    zinfo.external_attr = mode << 16


def zip_timestamp_from_env() -> tuple[int, int, int, int, int, int] | None:
    """Prepare a timestamp from $SOURCE_DATE_EPOCH, if set"""
    try:
        # If SOURCE_DATE_EPOCH is set (e.g. by Debian), it's used for
        # timestamps inside the zip file.
        t = int(os.environ['SOURCE_DATE_EPOCH'])
        d = datetime.fromtimestamp(t, timezone.utc)
    except (KeyError, ValueError):
        # Otherwise, we'll use the mtime of files, and generated files will
        # default to 2016-1-1 00:00:00
        return None

    if d.year >= 1980:
        log.info("Zip timestamps will be from SOURCE_DATE_EPOCH: %s", d)
        # zipfile expects a 6-tuple, not a datetime object
        return d.year, d.month, d.day, d.hour, d.minute, d.second
    else:
        log.info("SOURCE_DATE_EPOCH is below the minimum for zip file timestamps")
        log.info("Zip timestamps will be 1980-01-01 00:00:00")
        return 1980, 1, 1, 0, 0, 0


def _find_prepared_dist_info(metadata_directory):
    """Locate the single ``*.dist-info`` directory prepared by the frontend.

    PEP 517 frontends call ``prepare_metadata_for_build_wheel`` and then pass the
    resulting directory back through ``build_wheel``'s ``metadata_directory``
    argument. That directory is treated as a frozen build input: its name pins
    the distribution name & version, and any extra files the frontend placed in
    it must be carried into the finished wheel.

    Either the directory containing the ``.dist-info`` folder (as PEP 517
    specifies) or the ``.dist-info`` folder itself may be given.
    """
    metadata_directory = Path(metadata_directory)
    if metadata_directory.name.endswith('.dist-info'):
        return metadata_directory

    candidates = sorted(metadata_directory.glob('*.dist-info'))
    if len(candidates) != 1:
        raise RuntimeError(
            f"Expected a single .dist-info directory in {metadata_directory!s}, "
            f"found: {[c.name for c in candidates]}"
        )
    return candidates[0]


class WheelBuilder:
    def __init__(
            self, directory, module, metadata, entrypoints, target_fp,
            data_directory, metadata_directory=None,
    ):
        """Build a wheel from a module/package

        If *metadata_directory* is given, the ``.dist-info`` directory prepared
        earlier by the PEP 517 frontend is used as a frozen build input instead
        of regenerating the metadata from the current source tree.
        """
        self.directory = directory
        self.module = module
        self.metadata = metadata
        self.entrypoints = entrypoints
        self.data_directory = data_directory

        self.records = []
        self.source_time_stamp = zip_timestamp_from_env()

        if metadata_directory is not None:
            self.prepared_dist_info = _find_prepared_dist_info(metadata_directory)
            # The frozen dist-info name pins the name & version of the output,
            # even if the source tree has changed since the metadata was prepared.
            self._dist_info = self.prepared_dist_info.name
        else:
            self.prepared_dist_info = None
            self._dist_info = None

        # Open the zip file ready to write
        self.wheel_zip = zipfile.ZipFile(target_fp, 'w',
                             compression=zipfile.ZIP_DEFLATED)

    @classmethod
    def from_ini_path(cls, ini_path, target_fp, metadata_directory=None):
        from .config import read_flit_config
        directory = ini_path.parent
        ini_info = read_flit_config(ini_path)
        entrypoints = ini_info.entrypoints
        module = common.Module(ini_info.module, directory)
        metadata = common.make_metadata(module, ini_info)
        return cls(
            directory, module, metadata, entrypoints, target_fp,
            ini_info.data_directory, metadata_directory,
        )

    @property
    def dist_info(self):
        if self._dist_info is not None:
            return self._dist_info
        return common.dist_info_name(self.metadata.name, self.metadata.version)

    @property
    def normalized_dist_name(self):
        """Name & version joined, as used for the wheel and .data directory."""
        if self._dist_info is not None:
            # e.g. 'module1-1.0.dist-info' -> 'module1-1.0'
            return self._dist_info[:-len('.dist-info')]
        return common.normalize_dist_name(
            self.metadata.name, self.metadata.version
        )

    @property
    def wheel_filename(self):
        dist_name = self.normalized_dist_name
        tag = ('py2.' if self.supports_py2 else '') + 'py3-none-any'
        return f'{dist_name}-{tag}.whl'

    @property
    def supports_py2(self):
        """Whether the (possibly frozen) metadata indicates Python 2 support."""
        if self.prepared_dist_info is not None:
            return self._supports_py2_from_prepared_metadata()
        return self.metadata.supports_py2

    def _supports_py2_from_prepared_metadata(self):
        from email.parser import BytesParser
        metadata_file = self.prepared_dist_info / 'METADATA'
        with open(metadata_file, 'rb') as f:
            msg = BytesParser().parse(f)
        # Reuse the same rule as Metadata.supports_py2 so a frozen build yields
        # the same wheel tag as a single-stage build of the prepared source.
        requires_python = msg.get('Requires-Python')
        for part in (requires_python or '').split(','):
            if re.search(r"^\s*(>=?|~=|===?)?\s*[3-9]", part):
                return False
        return True

    def _add_file(self, full_path, rel_path, containment_root=None):
        log.debug("Adding %s to zip file", full_path)
        full_path, rel_path = str(full_path), str(rel_path)
        # Refuse to follow a symlink (or any path) that resolves outside the
        # directory the file is expected to live in: otherwise a crafted source
        # tree (or a prepared .dist-info directory) could copy the contents of an
        # arbitrary host file (e.g. a secret) into the wheel (CWE-22, CWE-59).
        if containment_root is None:
            containment_root = self.directory
        if not common.path_is_within_directory(full_path, containment_root):
            raise RuntimeError(
                f"Refusing to add {rel_path!r} to the wheel: it resolves to a "
                f"path outside its source directory (possible symlink escape)."
            )
        if os.sep != '/':
            # We always want to have /-separated paths in the zip file and in
            # RECORD
            rel_path = rel_path.replace(os.sep, '/')

        if self.source_time_stamp is None:
            zinfo = zipfile.ZipInfo.from_file(full_path, rel_path)
        else:
            # Set timestamps in zipfile for reproducible build
            zinfo = zipfile.ZipInfo(rel_path, self.source_time_stamp)

        # Normalize permission bits to either 755 (executable) or 644
        st_mode = os.stat(full_path).st_mode
        new_mode = common.normalize_file_permissions(st_mode)
        _set_zinfo_mode(zinfo, new_mode & 0xFFFF)  # Unix attributes

        if stat.S_ISDIR(st_mode):
            zinfo.external_attr |= 0x10  # MS-DOS directory flag

        zinfo.compress_type = zipfile.ZIP_DEFLATED

        hashsum = hashlib.sha256()
        with open(full_path, 'rb') as src, self.wheel_zip.open(zinfo, 'w') as dst:
            while True:
                buf = src.read(1024 * 8)
                if not buf:
                    break
                hashsum.update(buf)
                dst.write(buf)

        size = os.stat(full_path).st_size
        hash_digest = urlsafe_b64encode(hashsum.digest()).decode('ascii').rstrip('=')
        self.records.append((rel_path, hash_digest, size))

    @contextlib.contextmanager
    def _write_to_zip(self, rel_path, mode=0o644):
        sio = StringIO()
        yield sio

        log.debug("Writing data to %s in zip file", rel_path)
        # The default is a fixed timestamp rather than the current time, so
        # that building a wheel twice on the same computer can automatically
        # give you the exact same result.
        date_time = self.source_time_stamp or (2016, 1, 1, 0, 0, 0)
        zi = zipfile.ZipInfo(rel_path, date_time)
        # Also sets bit 0x8000 for "regular file" (S_IFREG)
        _set_zinfo_mode(zi, mode | stat.S_IFREG)
        b = sio.getvalue().encode('utf-8')
        hashsum = hashlib.sha256(b)
        hash_digest = urlsafe_b64encode(hashsum.digest()).decode('ascii').rstrip('=')
        self.wheel_zip.writestr(zi, b, compress_type=zipfile.ZIP_DEFLATED)
        self.records.append((rel_path, hash_digest, len(b)))

    def copy_module(self):
        log.info('Copying package file(s) from %s', self.module.path)
        source_dir = str(self.module.source_dir)

        for full_path in self.module.iter_files():
            rel_path = osp.relpath(full_path, source_dir)
            self._add_file(full_path, rel_path)

    def add_pth(self):
        with self._write_to_zip(self.module.name + ".pth") as f:
            f.write(str(self.module.source_dir.resolve()))

    def add_data_directory(self):
        dist_name = self.normalized_dist_name
        for full_path in common.walk_data_dir(self.data_directory):
            rel_path = os.path.relpath(full_path, self.data_directory)
            self._add_file(full_path, f'{dist_name}.data/data/{rel_path}')

    def write_metadata(self):
        log.info('Writing metadata files')

        if self.prepared_dist_info is not None:
            self._copy_prepared_metadata()
            return

        if self.entrypoints:
            with self._write_to_zip(f'{self.dist_info}/entry_points.txt') as f:
                common.write_entry_points(self.entrypoints, f)

        for file in self.metadata.license_files:
            self._add_file(self.directory / file, f'{self.dist_info}/licenses/{file}')

        with self._write_to_zip(f'{self.dist_info}/WHEEL') as f:
            _write_wheel_file(f, supports_py2=self.metadata.supports_py2)

        with self._write_to_zip(f'{self.dist_info}/METADATA') as f:
            self.metadata.write_metadata_file(f)

    def _copy_prepared_metadata(self):
        """Copy the frozen ``.dist-info`` directory into the wheel.

        Everything the frontend put there is copied verbatim -- including files
        Flit would not generate itself, such as an extra ``marker.txt``. A
        pre-existing ``RECORD`` is skipped: it is regenerated afterwards so that
        it stays a valid record of the files actually shipped in the wheel.
        """
        log.info('Copying prepared metadata from %s', self.prepared_dist_info)
        for dirpath, dirnames, filenames in os.walk(self.prepared_dist_info):
            dirnames[:] = sorted(d for d in dirnames if d != '__pycache__')
            for filename in sorted(filenames):
                if filename.endswith('.pyc'):
                    continue
                full_path = Path(dirpath) / filename
                rel_path = full_path.relative_to(self.prepared_dist_info.parent)
                if rel_path.as_posix() == f'{self.dist_info}/RECORD':
                    continue
                self._add_file(
                    full_path, rel_path,
                    containment_root=self.prepared_dist_info,
                )

    def write_record(self):
        log.info('Writing the record of files')
        # Write a record of the files in the wheel
        with self._write_to_zip(f'{self.dist_info}/RECORD') as f:
            writer = csv.writer(f)
            for path, hash, size in self.records:
                writer.writerow((path, f'sha256={hash}', size))
            # RECORD itself is recorded with no hash or size
            writer.writerow((f'{self.dist_info}/RECORD', '', ''))

    def build(self, editable=False):
        try:
            if editable:
                self.add_pth()
            else:
                self.copy_module()
            self.add_data_directory()
            self.write_metadata()
            self.write_record()
        finally:
            self.wheel_zip.close()

def make_wheel_in(ini_path, wheel_directory, editable=False,
                  metadata_directory=None):
    # We don't know the final filename until metadata is loaded, so write to
    # a temporary_file, and rename it afterwards.
    (fd, temp_path) = tempfile.mkstemp(suffix='.whl', dir=str(wheel_directory))
    try:
        with open(fd, 'w+b') as fp:
            wb = WheelBuilder.from_ini_path(
                ini_path, fp, metadata_directory=metadata_directory
            )
            wb.build(editable)

        # mkstemp() creates the file with mode 0600, which is too strict
        # for a build artifact - normalize it like the files inside the
        # wheel are normalized.
        st_mode = os.stat(temp_path).st_mode
        os.chmod(temp_path, common.normalize_file_permissions(st_mode))

        wheel_path = wheel_directory / wb.wheel_filename
        os.replace(temp_path, str(wheel_path))
    except:
        os.unlink(temp_path)
        raise

    log.info("Built wheel: %s", wheel_path)
    return SimpleNamespace(builder=wb, file=wheel_path)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        'srcdir',
        type=Path,
        nargs='?',
        default=Path.cwd(),
        help='source directory (defaults to current directory)',
    )

    parser.add_argument(
        '--outdir',
        '-o',
        help='output directory (defaults to {srcdir}/dist)',
    )
    args = parser.parse_args(argv)
    outdir = args.srcdir / 'dist' if args.outdir is None else Path(args.outdir)
    print("Building wheel from", args.srcdir)
    pyproj_toml = args.srcdir / 'pyproject.toml'
    outdir.mkdir(parents=True, exist_ok=True)
    info = make_wheel_in(pyproj_toml, outdir)
    print("Wheel built", outdir / info.file.name)

if __name__ == "__main__":
    main()
