from __future__ import unicode_literals

import unittest

from fs._bulk import CopyItemError, CopyStage
from fs.copy import copy_dir
from fs.errors import BulkCopyFailed
from fs.memoryfs import MemoryFS


def _basename(path):
    return path.rstrip("/").rsplit("/", 1)[-1]


class _OpenFailDst(MemoryFS):
    def openbin(self, path, mode="r", **options):
        if mode == "w" and path.endswith("/badopen"):
            raise PermissionError("destination open denied")
        return super(_OpenFailDst, self).openbin(path, mode, **options)


class TestCopyStageErrors(unittest.TestCase):
    def test_open_destination_failure_is_structured_and_batch_continues(self):
        src = MemoryFS()
        src.writebytes("ok1", b"1" * 100)
        src.writebytes("badopen", b"x")
        src.writebytes("ok3", b"3" * 200)
        dst = _OpenFailDst()
        events = []

        with self.assertRaises(BulkCopyFailed) as context:
            copy_dir(
                src,
                "/",
                dst,
                "/",
                workers=3,
                on_copy=lambda _s, _p, _d, dp: events.append(_basename(dp)),
            )

        report = context.exception.report
        self.assertEqual(len(report), 3)
        self.assertEqual(
            [item.dst_path for item in report.succeeded], ["/ok1", "/ok3"]
        )
        self.assertEqual(
            [(item.dst_path, item.stage) for item in report.failed],
            [("/badopen", CopyStage.OPEN_DESTINATION)],
        )
        error = context.exception.errors[0]
        self.assertIsInstance(error, CopyItemError)
        self.assertEqual(error.stage, CopyStage.OPEN_DESTINATION)
        self.assertEqual(error.sequence, 1)
        self.assertIsInstance(error.original_error, PermissionError)
        self.assertEqual(events, ["ok1", "ok3"])
        self.assertEqual(dst.readbytes("ok1"), b"1" * 100)
        self.assertEqual(dst.readbytes("ok3"), b"3" * 200)
        self.assertFalse(dst.exists("badopen"))

    def test_source_open_failure_is_structured(self):
        class _MissingSrc(MemoryFS):
            def openbin(self, path, mode="r", **options):
                if mode == "r" and path.endswith("/missing"):
                    raise IOError("source open denied")
                return super(_MissingSrc, self).openbin(path, mode, **options)

        src = _MissingSrc()
        src.writebytes("present", b"p")
        src.writebytes("missing", b"m")
        dst = MemoryFS()

        with self.assertRaises(BulkCopyFailed) as context:
            copy_dir(src, "/", dst, "/", workers=2)

        report = context.exception.report
        self.assertEqual(
            [(item.src_path, item.stage) for item in report.failed],
            [("/missing", CopyStage.OPEN_SOURCE)],
        )
        self.assertEqual(
            [item.dst_path for item in report.succeeded], ["/present"]
        )
        self.assertTrue(dst.exists("present"))


if __name__ == "__main__":
    unittest.main()
