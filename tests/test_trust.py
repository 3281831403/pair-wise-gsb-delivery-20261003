import os
import shutil
import unittest
import unittest.mock
import uuid
from pathlib import Path

from lean_interact import (
    Command,
    DeclarationTrustAudit,
    LeanREPLConfig,
    LeanServer,
    TrustStatus,
)
from lean_interact.interface import FileCommand
from lean_interact.project import LocalProject
from lean_interact.trust import TerminalReason

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "trust_project"
ROOT_DIR = Path(__file__).resolve().parents[1]
BATCH_ROOT = ROOT_DIR.parents[2]
LOCAL_REPL = Path(
    os.environ.get(
        "LEAN_INTERACT_REPL_PATH",
        str(BATCH_ROOT / "tools" / "lean-interact-repl"),
    )
)
LAKE_PATH = Path(
    os.environ.get(
        "LEAN_INTERACT_LAKE_PATH",
        str(
            BATCH_ROOT
            / "tools"
            / "lean"
            / "lean-4.33.1-windows"
            / "bin"
            / "lake.exe"
        ),
    )
)


def _fixture_available() -> bool:
    return (
        LOCAL_REPL.is_dir()
        and (LOCAL_REPL / ".lake" / "build" / "bin").exists()
        and LAKE_PATH.is_file()
    )


@unittest.skipUnless(_fixture_available(), "Prebuilt local Lean REPL fixture not available")
class TestDeclarationTrustAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project_dir = FIXTURE_DIR
        cls.project = LocalProject(
            directory=cls.project_dir,
            auto_build=True,
            lake_path=LAKE_PATH,
        )
        cls.config = LeanREPLConfig(
            project=cls.project,
            local_repl_path=LOCAL_REPL,
            build_repl=False,
            verbose=False,
        )
        cls.server = LeanServer(cls.config)
        cls.project_root = cls.project_dir / "TrustProject"

    @classmethod
    def tearDownClass(cls):
        cls.server.kill()

    def _audit(self, **kwargs) -> DeclarationTrustAudit:
        kwargs.setdefault("project_roots", [self.project_root])
        kwargs.setdefault(
            "trusted_axioms", {"TrustProject.trusted_white_list"}
        )
        return DeclarationTrustAudit(self.server, **kwargs)

    def test_complete_length_proof_is_trusted(self):
        audit = self._audit()
        result = audit.check("TrustProject.length_map_id")
        self.assertEqual(result.status, TrustStatus.TRUSTED)
        self.assertEqual(result.placeholder_paths, ())
        self.assertEqual(result.unverified_paths, ())

    def test_regular_syntax_check_is_unchanged(self):
        result = self.server.run(
            Command(cmd="theorem syntax_check_identity (n : Nat) : n = n := rfl")
        )
        self.assertTrue(result.lean_code_is_valid(allow_sorry=False))

    def test_two_layer_transitive_placeholder(self):
        audit = self._audit()
        result = audit.check("TrustProject.transitive_placeholder_main")
        self.assertEqual(result.status, TrustStatus.DEPENDS_ON_PLACEHOLDER)
        self.assertEqual(len(result.placeholder_paths), 1)
        path = result.placeholder_paths[0]
        self.assertEqual(
            path.nodes,
            (
                "TrustProject.transitive_placeholder_main",
                "TrustProject.deep_helper1",
                "TrustProject.deep_helper2",
            ),
        )
        self.assertEqual(path.reason, TerminalReason.PLACEHOLDER)
        self.assertEqual(
            audit.check("TrustProject.deep_helper1").status,
            TrustStatus.DEPENDS_ON_PLACEHOLDER,
        )
        self.assertTrue(audit.is_placeholder("TrustProject.deep_helper2"))

    def test_unrelated_placeholder_does_not_taint(self):
        audit = self._audit()
        self.assertTrue(audit.is_placeholder("TrustProject.unrelated_placeholder"))
        self.assertEqual(
            audit.check("TrustProject.length_map_id").status,
            TrustStatus.TRUSTED,
        )

    def test_same_named_helper_in_other_namespace_is_not_implicated(self):
        audit = self._audit()
        result = audit.check("TrustProject.OtherNamespace.other_main")
        self.assertEqual(result.status, TrustStatus.TRUSTED)
        self.assertIn(
            "TrustProject.OtherNamespace.deep_helper2",
            audit.dependencies_of("TrustProject.OtherNamespace.other_main"),
        )
        self.assertNotIn(
            "TrustProject.deep_helper2",
            audit.dependencies_of("TrustProject.OtherNamespace.other_main"),
        )

    def test_whitelisted_assumption_is_trusted(self):
        audit = self._audit()
        result = audit.check("TrustProject.whitelist_main")
        self.assertEqual(result.status, TrustStatus.TRUSTED)
        self.assertEqual(len(result.whitelisted_paths), 1)
        self.assertEqual(
            result.whitelisted_paths[0].nodes,
            ("TrustProject.whitelist_main", "TrustProject.trusted_white_list"),
        )
        self.assertEqual(
            result.whitelisted_paths[0].reason,
            TerminalReason.WHITELISTED_AXIOM,
        )

    def test_without_whitelist_assumption_is_unverified(self):
        audit = DeclarationTrustAudit(
            self.server, project_roots=[self.project_root]
        )
        result = audit.check("TrustProject.whitelist_main")
        self.assertEqual(result.status, TrustStatus.UNVERIFIED)
        self.assertEqual(
            result.unverified_paths[0].nodes,
            ("TrustProject.whitelist_main", "TrustProject.trusted_white_list"),
        )

    def test_missing_declaration_is_not_found(self):
        audit = self._audit()
        result = audit.check("TrustProject.does_not_exist")
        self.assertEqual(result.status, TrustStatus.NOT_FOUND)
        self.assertNotIn(result.status, {TrustStatus.TRUSTED, TrustStatus.UNKNOWN})

    def test_short_name_resolves_using_referrer_scope(self):
        audit = self._audit()
        result = audit.check("transitive_placeholder_main")
        self.assertEqual(result.status, TrustStatus.DEPENDS_ON_PLACEHOLDER)
        self.assertEqual(
            result.declaration, "TrustProject.transitive_placeholder_main"
        )

    def test_external_dependency_is_unverified_with_known_path(self):
        audit = self._audit()
        result = audit.check("TrustProject.external_main")
        self.assertEqual(result.status, TrustStatus.UNVERIFIED)
        self.assertEqual(len(result.unverified_paths), 1)
        path = result.unverified_paths[0]
        self.assertEqual(path.reason, TerminalReason.EXTERNAL_REFERENCE)
        self.assertEqual(
            path.nodes,
            (
                "TrustProject.external_main",
                "TrustProject.external_helper",
                "Vendor.Priv.secret_lemma",
            ),
        )

    def test_batch_checks_share_scan_and_closure(self):
        audit = self._audit()
        with unittest.mock.patch.object(
            audit.server, "run", wraps=audit.server.run
        ) as run_spy:
            audit.scan(force=True)
            calls_after_scan = run_spy.call_count
            targets = [
                "TrustProject.transitive_placeholder_main",
                "TrustProject.deep_helper1",
                "TrustProject.length_map_id",
            ]
            results = audit.check_many(targets)
            self.assertEqual(run_spy.call_count, calls_after_scan)

        self.assertEqual(
            results["TrustProject.transitive_placeholder_main"].status,
            TrustStatus.DEPENDS_ON_PLACEHOLDER,
        )
        self.assertEqual(
            results["TrustProject.deep_helper1"].status,
            TrustStatus.DEPENDS_ON_PLACEHOLDER,
        )
        self.assertEqual(
            results["TrustProject.length_map_id"].status, TrustStatus.TRUSTED
        )
        first = audit.check("TrustProject.length_map_id")
        second = audit.check("TrustProject.length_map_id")
        self.assertIs(first, second)

    def test_timeout_is_unknown_not_missing_or_trusted(self):
        audit = self._audit()
        original_run = audit.server.run

        def slow_run(request, *args, **kwargs):
            if isinstance(request, FileCommand) and request.path.endswith("Deep.lean"):
                raise TimeoutError("simulated elaboration timeout")
            return original_run(request, *args, **kwargs)

        with unittest.mock.patch.object(
            audit.server, "run", side_effect=slow_run
        ):
            audit.scan(force=True)

        self.assertEqual(
            audit.check("TrustProject.transitive_placeholder_main").status,
            TrustStatus.UNKNOWN,
        )
        self.assertEqual(
            audit.check("TrustProject.deep_helper2").status,
            TrustStatus.UNKNOWN,
        )
        self.assertEqual(
            audit.check("TrustProject.does_not_exist").status,
            TrustStatus.NOT_FOUND,
        )
        self.assertEqual(
            audit.check("TrustProject.length_map_id").status,
            TrustStatus.TRUSTED,
        )

    def test_unreadable_dependency_is_unverified_with_known_path(self):
        audit = self._audit()
        original_run = audit.server.run

        def broken_run(request, *args, **kwargs):
            if isinstance(request, FileCommand) and request.path.endswith("Deep.lean"):
                raise PermissionError("simulated missing read permission")
            return original_run(request, *args, **kwargs)

        with unittest.mock.patch.object(
            audit.server, "run", side_effect=broken_run
        ):
            audit.scan(force=True)

        result = audit.check("TrustProject.transitive_placeholder_main")
        self.assertEqual(result.status, TrustStatus.UNVERIFIED)
        self.assertTrue(result.unverified_paths)
        self.assertEqual(
            result.unverified_paths[0].nodes[0],
            "TrustProject.transitive_placeholder_main",
        )
        report = audit.scan_report()
        self.assertIn(
            "simulated missing read permission",
            report["TrustProject/Deep.lean"]["read_error"],
        )
        self.assertEqual(
            audit.check("TrustProject.deep_helper2").status,
            TrustStatus.UNVERIFIED,
        )

    def test_rescan_synchronizes_with_independent_kernel_check(self):
        scratch = Path.cwd() / ".test_tmp"
        scratch.mkdir(exist_ok=True)
        tmp_root = scratch / f"trust_rescan_{uuid.uuid4().hex}"
        tmp_root.mkdir()
        tmp_project = tmp_root / "trust_project"
        try:
            shutil.copytree(
                self.project_dir,
                tmp_project,
                ignore=shutil.ignore_patterns(".lake"),
            )
            project = LocalProject(
                directory=tmp_project,
                auto_build=True,
                lake_path=LAKE_PATH,
            )
            config = LeanREPLConfig(
                project=project,
                local_repl_path=LOCAL_REPL,
                build_repl=False,
                verbose=False,
            )
            server = LeanServer(config)
            try:
                audit = DeclarationTrustAudit(
                    server,
                    project_roots=[tmp_project / "TrustProject"],
                    trusted_axioms={
                        "TrustProject.trusted_white_list"
                    },
                )
                before = audit.check(
                    "TrustProject.transitive_placeholder_main"
                )
                self.assertEqual(
                    before.status, TrustStatus.DEPENDS_ON_PLACEHOLDER
                )

                deep_file = tmp_project / "TrustProject" / "Deep.lean"
                content = deep_file.read_text(encoding="utf-8")
                content = content.replace(
                    "theorem deep_helper2 (xs : List α) : (xs ++ []).length = xs.length := sorry",
                    "theorem deep_helper2 (xs : List α) : (xs ++ []).length = xs.length := by\n"
                    "  rw [List.append_nil]",
                )
                deep_file.write_text(content, encoding="utf-8")

                # Independent kernel check of the edited source.
                kernel = server.run(
                    FileCommand(path="TrustProject/Deep.lean", declarations=True)
                )
                self.assertFalse(kernel.has_errors())
                self.assertEqual(kernel.sorries, [])

                after = audit.check(
                    "TrustProject.transitive_placeholder_main"
                )
                self.assertEqual(after.status, TrustStatus.TRUSTED)
                self.assertEqual(after.placeholder_paths, ())
            finally:
                server.kill()
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)
