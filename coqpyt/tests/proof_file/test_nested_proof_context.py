import os
import shutil
import subprocess
import tempfile
import uuid

from coqpyt.coq.proof_file import ProofFile
from coqpyt.coq.structs import ProofStatus


class NestedProofCase:
    resource = None

    def setup_method(self, method):
        self.file_path = os.path.join(
            tempfile.gettempdir(),
            "test" + str(uuid.uuid4()).replace("-", "") + ".v",
        )
        shutil.copyfile(os.path.join("tests/resources", self.resource), self.file_path)
        self.proof_file = ProofFile(self.file_path, timeout=60)

    def teardown_method(self, method):
        self.proof_file.close()
        for extension in ("", ".vo", ".glob", ".vok"):
            path = self.file_path + extension
            if os.path.exists(path):
                os.remove(path)

    def step_until(self, predicate):
        while not predicate() and not self.proof_file.checked:
            self.proof_file.exec(1)
        assert predicate()

    def compile(self):
        result = subprocess.run(
            ["coqc", self.file_path],
            capture_output=True,
            text=True,
            env=os.environ.copy(),
        )
        assert result.returncode == 0, result.stdout + result.stderr


class TestNestedProofContext(NestedProofCase):
    resource = "test_nested_proof_context.v"

    def test_pause_close_and_return_outer(self):
        self.step_until(
            lambda: len(self.proof_file.open_proofs) == 2
            and self.proof_file.current_proof.name == "inner_aux"
            and len(self.proof_file.current_goals.goals.goals) == 1
            and self.proof_file.curr_step.short_text.strip().startswith("-")
        )

        frames = self.proof_file.proof_report
        assert len(frames) == 2
        assert [frame.name for frame in frames] == ["outer_main", "inner_aux"]
        assert [frame.depth for frame in frames] == [0, 1]
        assert "n + 0 + 0 = n" in frames[0].proposition
        assert "n + 0 = n" in frames[1].proposition
        assert self.proof_file.current_depth == 1
        assert self.proof_file.current_proposition == frames[1].proposition
        assert self.proof_file.current_goals.proposition == frames[1].proposition
        assert self.proof_file.current_goals.depth == 1
        assert self.proof_file.current_goals.goals.depth == 1

        outer = self.proof_file.open_proofs[0]
        assert outer.status == ProofStatus.OPEN
        assert outer not in self.proof_file.proofs

        checkpoint = self.proof_file.save_checkpoint("inner-pause", max_checkpoints=3)
        assert checkpoint.proposition == frames[1].proposition
        assert checkpoint.depth == 1
        assert [frame.name for frame in checkpoint.frames] == [
            "outer_main",
            "inner_aux",
        ]
        assert not hasattr(checkpoint, "goals")

        for i in range(10):
            self.proof_file.save_checkpoint(f"nested-{i}", max_checkpoints=3)
        assert len(self.proof_file.checkpoints) == 3
        assert list(self.proof_file.checkpoints) == ["nested-7", "nested-8", "nested-9"]

        pre_closed = next(
            proof for proof in self.proof_file.proofs if proof.name == "pre_closed"
        )
        pre_closed_steps = len(pre_closed.steps)

        self.step_until(
            lambda: any(
                proof.name == "inner_aux" for proof in self.proof_file.proofs
            )
            and self.proof_file.current_proof.name == "outer_main"
        )
        assert self.proof_file.context.get_term("inner_aux") is not None
        assert len(pre_closed.steps) == pre_closed_steps

        # Leaving the inner proof must reopen exactly the inner frame and must
        # not attach the inner Qed to the previously closed declaration.
        self.proof_file.exec(-1)
        assert [proof.name for proof in self.proof_file.open_proofs] == [
            "outer_main",
            "inner_aux",
        ]
        inner = self.proof_file.open_proofs[-1]
        assert inner.status == ProofStatus.OPEN
        assert len(pre_closed.steps) == pre_closed_steps
        assert pre_closed.status == ProofStatus.PROVED

        self.proof_file.exec(1)
        assert self.proof_file.current_proof.name == "outer_main"
        assert next(
            proof
            for proof in self.proof_file.proofs
            if proof.name == "inner_aux"
        ).status == ProofStatus.PROVED
        assert len(pre_closed.steps) == pre_closed_steps

        self.proof_file.run()
        assert self.proof_file.checked
        assert all(proof.is_proved for proof in self.proof_file.proofs)
        assert self.proof_file.unproven_proofs == []
        assert self.proof_file.context.get_term("outer_main") is not None
        self.compile()

    def test_checkpoint_restore_uses_real_cursor(self):
        self.step_until(
            lambda: len(self.proof_file.open_proofs) == 2
            and self.proof_file.current_proof.name == "inner_aux"
            and len(self.proof_file.current_goals.goals.goals) == 1
        )
        checkpoint = self.proof_file.save_checkpoint("pause")
        self.proof_file.exec(1)
        assert self.proof_file.steps_taken != checkpoint.steps_taken
        self.proof_file.restore_checkpoint(checkpoint)
        assert self.proof_file.steps_taken == checkpoint.steps_taken
        assert self.proof_file.current_proof.name == "inner_aux"
        assert self.proof_file.current_proposition == checkpoint.proposition


class TestNestedProofAbort(NestedProofCase):
    resource = "test_nested_proof_abort.v"

    def test_abort_removes_declaration(self):
        self.step_until(
            lambda: any(
                proof.name == "aborted_helper"
                and proof.status == ProofStatus.ABORTED
                for proof in self.proof_file.proofs
            )
        )
        aborted = next(
            proof
            for proof in self.proof_file.proofs
            if proof.name == "aborted_helper"
        )
        assert aborted.is_aborted
        assert not aborted.is_proved
        assert self.proof_file.context.get_term("aborted_helper") is None
        assert self.proof_file.current_proof.name == "outer_abort"
        assert self.proof_file.current_proof.is_open
        assert aborted in self.proof_file.unproven_proofs

        self.proof_file.run()
        outer = next(
            proof
            for proof in self.proof_file.proofs
            if proof.name == "outer_abort"
        )
        assert outer.status == ProofStatus.PROVED
        assert aborted.status == ProofStatus.ABORTED
        self.compile()
