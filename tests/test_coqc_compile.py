from coqexercise.verify import _compile_with_coqc


def test_exercise_files_compile_independently_with_coqc(exercise_root, toolchain):
    exercises = exercise_root / "exercises"
    for name in ("nonempty_list.v", "surprise_check.v"):
        result = _compile_with_coqc(exercises / name, toolchain)
        assert result.ok, f"{name} coqc failed:\n{result.stderr}\n{result.stdout}"
        assert result.exit_code == 0
        # The helper cleans generated artifacts so sources stay the deliverable.
        assert not (exercises / name.replace(".v", ".vo")).exists()
        assert not (exercises / name.replace(".v", ".glob")).exists()
