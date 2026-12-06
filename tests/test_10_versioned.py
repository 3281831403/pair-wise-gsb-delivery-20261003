"""
Tests for versioned pattern checks and resumable checkpoints.
"""
import unittest

from pathspec import (
	CheckpointReleasedError,
	PathSpec as BasePathSpec,
	SourceAdvancedError,
	SourceReplacedError,
	VersionReclaimedError,
	VersionInUseError,
	VersionedPathSpec)

PathSpec = VersionedPathSpec


class VersionedTraceTest(unittest.TestCase):
	def test_checkpoint_records_original_path_position_version_and_separators(self):
		spec = PathSpec.from_lines("gitignore", ["*.txt"], backend="simple")
		source = ["dir\\first.txt", "dir/second.txt"]
		iterator = spec.check_files(source, separators=["/"])
		first = next(iterator)
		checkpoint = iterator.checkpoint

		self.assertEqual(first.file, "dir\\first.txt")
		self.assertEqual(first.position, 1)
		self.assertEqual(first.version.id, 1)
		self.assertEqual(checkpoint.position, 1)
		self.assertEqual(checkpoint.file, "dir\\first.txt")
		self.assertEqual(checkpoint.version_id, 1)
		self.assertEqual(checkpoint.separators, ("/",))
		self.assertEqual(checkpoint.info()["source_id"], id(source))

		spec += PathSpec.from_lines("gitignore", ["!*.txt"], backend="simple")
		resumed = spec.resume(checkpoint)
		result = next(resumed)
		self.assertEqual(result.file, "dir/second.txt")
		self.assertTrue(result.include)
		self.assertEqual(result.version.id, 1)
		resumed.close()
		checkpoint.release()
		iterator.close()

	def test_serialized_checkpoint_can_be_resumed_through_owner(self):
		spec = PathSpec.from_lines("gitignore", ["*.txt"], backend="simple")
		source = ["a.txt", "b.txt"]
		iterator = spec.check_files(source)
		next(iterator)
		checkpoint = iterator.checkpoint
		data = checkpoint.to_dict()

		self.assertEqual(data, {
			"position": 1,
			"file": "a.txt",
			"version": 1,
			"version_name": "v1",
			"separators": None,
			"source_id": id(source),
			"released": False,
			"reclaimed": False,
		})

		restored = spec.resume({
			"version": data["version"],
			"position": data["position"],
			"file": data["file"],
			"owner": spec,
		}, source)
		self.assertEqual([result.include for result in restored], [True])
		restored.close()
		checkpoint.release()
		iterator.close()

	def test_other_long_cursor_and_new_query_use_different_versions(self):
		spec = PathSpec.from_lines("gitignore", ["*.txt"], backend="simple")
		other = spec.check_files(["other-one.txt", "other-two.txt"])
		other_first = next(other)
		job = spec.check_files(["job-one.txt", "job-two.txt"])
		job_first = next(job)

		spec.publish(["!*.txt"], backend="simple")
		other_second = next(other)
		job_second = next(job)
		new_query = spec.check_file("new.txt")

		self.assertEqual((other_first.include, other_second.include), (True, True))
		self.assertEqual((job_first.include, job_second.include), (True, True))
		self.assertEqual(other_second.version.id, 1)
		self.assertEqual(job_second.version.id, 1)
		self.assertFalse(new_query.include)
		self.assertEqual(new_query.version.id, 2)

		other.close()
		job.close()

	def test_plain_pathspec_iterator_keeps_live_legacy_semantics(self):
		spec = BasePathSpec.from_lines("gitignore", ["*.txt"], backend="simple")
		iterator = spec.check_files(["first.txt", "second.txt"])
		first = next(iterator)

		self.assertFalse(hasattr(first, "version"))
		self.assertEqual((first.file, first.include), ("first.txt", True))

		spec += BasePathSpec.from_lines("gitignore", ["!*.txt"], backend="simple")
		second = next(iterator)

		self.assertEqual((second.file, second.include), ("second.txt", False))
		iterator.close()

	def test_explicit_versioned_entry_on_base_pathspec(self):
		spec = BasePathSpec.from_lines("gitignore", ["*.txt"], backend="simple")
		iterator = spec.check_files_versioned(["first.txt", "second.txt"])
		first = next(iterator)
		checkpoint = iterator.checkpoint

		spec.publish(["!*.txt"], backend="simple")
		second = next(iterator)
		resumed = spec.resume(checkpoint)

		self.assertEqual((first.include, second.include), (True, True))
		self.assertEqual(first.version_id, 1)
		self.assertEqual(second.version_id, 1)
		self.assertEqual([result.include for result in resumed], [True])
		resumed.close()
		checkpoint.release()
		iterator.close()


class _GatedSource(object):
	"""
	A source that refuses to advance until the previous path has been read.
	"""

	def __init__(self, paths):
		self.paths = list(paths)
		self.index = -1
		self.read = False

	def __iter__(self):
		return self

	def __next__(self):
		if self.index >= 0 and not self.read:
			raise AssertionError("source advanced before the previous path was read")
		self.index += 1
		if self.index >= len(self.paths):
			raise StopIteration
		self.read = False
		return self.paths[self.index]


class VersionedCheckTest(unittest.TestCase):
	def test_publish_keeps_running_iterator_and_uses_new_version_for_new_queries(self):
		"""
		A running iterator keeps its published version, while a new query uses
		the newly published version.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		source = ['first.txt', 'second.txt']
		iterator = spec.check_files(source)

		first = next(iterator)
		checkpoint = iterator.checkpoint
		self.assertEqual(first.include, True)
		self.assertEqual(first.version.id, 1)
		self.assertEqual(checkpoint.position, 1)
		self.assertEqual(checkpoint.file, 'first.txt')

		spec += PathSpec.from_lines('gitignore', ['!*.txt'], backend='simple')
		second = next(iterator)
		independent = spec.check_file('third.txt')

		self.assertEqual((first.include, second.include, independent.include),
			(True, True, False))
		self.assertEqual(second.version.id, 1)
		self.assertEqual(independent.version.id, 2)

		resumed = spec.resume(checkpoint, source)
		self.assertEqual([result.include for result in resumed], [True])
		self.assertEqual(resumed.version.id, 1)
		resumed.close()
		checkpoint.release()
		iterator.close()

	def test_iteration_remains_lazy(self):
		"""
		The next source item is not pulled until the previous result is read.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		source = _GatedSource(['a.txt', 'b.txt', 'c.txt'])
		iterator = spec.check_files(source)

		first = next(iterator)
		self.assertEqual(source.index, 0)
		self.assertFalse(source.read)
		source.read = True
		second = next(iterator)
		self.assertEqual(source.index, 1)
		self.assertFalse(source.read)
		source.read = True
		third = next(iterator)
		self.assertEqual(source.index, 2)
		source.read = True
		self.assertRaises(StopIteration, next, iterator)
		self.assertEqual((first.include, second.include, third.include),
			(True, True, True))
		iterator.close()

	def test_checkpoint_survives_iterator_close(self):
		"""
		A checkpoint keeps the original version alive after its cursor exits.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		source = iter(['first.txt', 'second.txt'])
		iterator = spec.check_files(source)
		first = next(iterator)
		checkpoint = iterator.checkpoint
		iterator.close()

		spec += PathSpec.from_lines('gitignore', ['!*.txt'], backend='simple')
		resumed = spec.resume(checkpoint)
		self.assertEqual([result.include for result in resumed], [True])
		self.assertEqual(resumed.version.id, first.version.id)
		resumed.close()
		checkpoint.release()

	def test_replaced_source_reports_reason(self):
		"""
		Resuming against another source object reports a replacement.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		source = ['first.txt', 'second.txt']
		iterator = spec.check_files(source)
		next(iterator)
		checkpoint = iterator.checkpoint

		with self.assertRaises(SourceReplacedError) as caught:
			spec.resume(checkpoint, ['first.txt', 'second.txt'])
		self.assertIn('replaced', str(caught.exception))
		checkpoint.release()
		iterator.close()

	def test_advanced_iterator_reports_reason(self):
		"""
		A one-pass source advanced beyond the checkpoint cannot be rewound.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		source = iter(['first.txt', 'second.txt'])
		iterator = spec.check_files(source)
		next(iterator)
		checkpoint = iterator.checkpoint
		next(iterator)

		with self.assertRaises(SourceAdvancedError) as caught:
			spec.resume(checkpoint)
		self.assertIn('advanced', str(caught.exception))
		checkpoint.release()
		iterator.close()

	def test_reclaimed_version_reports_reason(self):
		"""
		Resuming with a reclaimed version reports which version is unavailable.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		iterator = spec.check_files(['first.txt'])
		next(iterator)
		checkpoint = iterator.checkpoint
		spec += PathSpec.from_lines('gitignore', ['!*.txt'], backend='simple')
		spec.reclaim_version(checkpoint.version, force=True)

		with self.assertRaises(VersionReclaimedError) as caught:
			spec.resume(checkpoint)
		self.assertIn('reclaimed', str(caught.exception))
		checkpoint.release()
		iterator.close()

	def test_release_one_cursor_keeps_other_cursor_version(self):
		"""
		Releasing one cursor does not reclaim a version another cursor uses.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		first = spec.check_files(['first.txt'])
		second = spec.check_files(['second.txt'])
		checkpoint = first.checkpoint
		first.close()

		self.assertFalse(spec.version.reclaimed)
		self.assertEqual(next(second).include, True)
		self.assertGreaterEqual(spec.version.refs, 1)
		second.close()
		checkpoint.release()
		self.assertEqual(spec.version.refs, 0)

	def test_active_version_cannot_be_reclaimed(self):
		"""
		The active version remains available to new checks.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		with self.assertRaises(VersionInUseError):
			spec.reclaim_version(spec.version)

	def test_released_checkpoint_reports_reason(self):
		"""
		A released checkpoint cannot be resumed.
		"""
		spec = PathSpec.from_lines('gitignore', ['*.txt'], backend='simple')
		iterator = spec.check_files(['first.txt'])
		next(iterator)
		checkpoint = iterator.checkpoint
		checkpoint.release()
		iterator.close()

		with self.assertRaises(CheckpointReleasedError) as caught:
			spec.resume(checkpoint)
		self.assertIn('released', str(caught.exception))


if __name__ == '__main__':
	unittest.main()
