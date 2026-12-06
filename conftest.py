"""
Pytest / local test configuration.

NOTE: This file only exists to accommodate the restricted Windows sandbox used
during development. That sandbox denies access to directories created with the
restrictive permissions ``tempfile.mkdtemp()`` uses. On a normal machine the
detective probe below leaves ``tempfile.mkdtemp`` untouched, so this file has no
effect.
"""
import os
import tempfile
import uuid


def _mkdtemp_is_restricted() -> bool:
	"""
	Check whether newly created temporary directories can be written in the
	current environment.
	"""
	base = os.getcwd()
	name = tempfile.gettempprefix() + "probe-" + uuid.uuid4().hex
	dir_path = os.path.join(base, name)
	try:
		os.mkdir(dir_path, 0o700)
	except OSError:
		return False

	try:
		with open(os.path.join(dir_path, "probe"), "wb"):
			pass
	except OSError:
		restricted = True
	else:
		restricted = False
	finally:
		try:
			# The leaf file (if created) and directory use permissive mode here,
			# so a direct removal works and leaves nothing behind.
			probe_file = os.path.join(dir_path, "probe")
			if os.path.isfile(probe_file):
				os.remove(probe_file)
			os.rmdir(dir_path)
		except OSError:
			# Best effort cleanup; leave the probe behind rather than raise.
			pass

	return restricted


if _mkdtemp_is_restricted():
	_temp_root = os.path.join(os.getcwd(), ".pytest-tmp")
	os.makedirs(_temp_root, exist_ok=True)

	def _permissive_mkdtemp(suffix=None, prefix=None, dir=None):  # type: ignore[no-untyped-def]
		"""
		Recreate ``tempfile.mkdtemp`` but create the leaf directory with permissive
		mode so the sandbox allows files inside it.
		"""
		import errno

		use_dir = dir if dir is not None else _temp_root
		os.makedirs(use_dir, exist_ok=True)
		for _ in range(100):
			name = tempfile.gettempprefix() + next(tempfile._get_candidate_names())  # type: ignore[attr-defined]
			path = os.path.join(use_dir, name)
			try:
				os.mkdir(path, 0o777)
			except FileExistsError:
				continue
			except OSError as exc:
				if exc.errno == errno.EEXIST:
					continue
				raise
			return path
		raise FileExistsError("Could not create a permissive temporary directory.")

	tempfile.mkdtemp = _permissive_mkdtemp  # type: ignore[assignment]
