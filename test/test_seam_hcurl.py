from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


pytest.importorskip("mfem.ser")

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "examples" / "seam_hcurl.py"


def load_seam_module():
    spec = importlib.util.spec_from_file_location("seam_hcurl_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


seam = load_seam_module()


def test_seam_mesh_contains_opposite_oriented_edges_and_split_outer_bc():
    mesh = seam.load_mesh(seam.DEFAULT_MESH, refine=0)

    seam_records = seam.find_seam_records(mesh)
    boundary_records = seam.find_boundary_records(mesh)

    assert mesh.GetNE() == 20
    assert mesh.GetNEdges() == 49
    assert len(seam_records) == 4
    assert all(record["opposite_orientation"] for record in seam_records)

    prescribed = [r for r in boundary_records if r["attribute"] == 1]
    unprescribed = [r for r in boundary_records if r["attribute"] == 2]
    assert len(prescribed) == 5
    assert len(unprescribed) == 13
    assert {r["edge_id"] for r in prescribed}.isdisjoint(
        {r["edge_id"] for r in unprescribed}
    )


def test_refinement_uses_new_actual_edge_identifiers():
    coarse = seam.load_mesh(seam.DEFAULT_MESH, refine=0)
    fine = seam.load_mesh(seam.DEFAULT_MESH, refine=1)

    coarse_seam = seam.find_seam_records(coarse)
    fine_seam = seam.find_seam_records(fine)

    assert fine.GetNEdges() > coarse.GetNEdges()
    assert len(fine_seam) == 2 * len(coarse_seam)
    assert {r["edge_id"] for r in coarse_seam}.isdisjoint(
        {r["edge_id"] for r in fine_seam}
    )


def test_single_order_one_case_meets_self_consistency_and_bc():
    case = seam.solve_seam_case(order=1, refine=0)

    assert case["self_consistency_error"] < 1.0e-6
    assert case["prescribed_constraint_error_max"] < 1.0e-12
    assert case["num_essential_true_dofs"] == 5
    assert case["num_hcurl_dofs"] == 49
    assert case["seam_edge_count"] == 4
    assert case["seam_orientation_reversal_count"] == 4
    assert case["seam"]["jump_max"] < 1.0e-8
    assert case["seam"]["orientation_artifact_jump_max"] > 0.05
    assert case["outer_boundary"]["prescribed"]["edge_count"] == 5
    assert case["outer_boundary"]["unprescribed"]["edge_count"] == 13
    assert case["global_hcurl_error"] > 0.0


def test_matrix_passes_all_acceptance_checks_and_converges():
    report = seam.run_matrix(orders=(1, 2), refinements=(0, 1))

    failed = [check for check in report["checks"] if not check["passed"]]
    assert not failed, failed
    assert report["ok"] is True

    for order in (1, 2):
        coarse = next(
            case
            for case in report["cases"]
            if case["order"] == order and case["refine"] == 0
        )
        fine = next(
            case
            for case in report["cases"]
            if case["order"] == order and case["refine"] == 1
        )
        assert fine["global_hcurl_error"] < coarse["global_hcurl_error"]
        assert fine["seam"]["error_rms_mean"] < coarse["seam"]["error_rms_mean"]
        assert (
            fine["outer_boundary"]["prescribed"]["tangential_rms_error"]
            < coarse["outer_boundary"]["prescribed"]["tangential_rms_error"]
        )
        assert (
            fine["outer_boundary"]["unprescribed"]["tangential_rms_error"]
            < coarse["outer_boundary"]["unprescribed"]["tangential_rms_error"]
        )
