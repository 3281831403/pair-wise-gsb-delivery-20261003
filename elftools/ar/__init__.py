#-------------------------------------------------------------------------------
# elftools: ar/__init__.py
#
# Read-only access to static library archives (the ar(5) / GNU SysV format).
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from .archivefile import ArchiveFile, ArchiveMember, ARCHIVE_MAGIC

__all__ = ['ArchiveFile', 'ArchiveMember', 'ARCHIVE_MAGIC']
