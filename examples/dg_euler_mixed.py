#!/usr/bin/env python
"""Serial Python entry point for the auditable mixed-resolution DG Euler case.

Runs the complete acceptance behaviour described for question 74868:
periodic mixed-size mesh, constant equilibrium field, steep density pulse
across a coarse/fine interface, face-flux/total/critical-cell records,
fine-grid reference errors, two assembly modes, reversed numbering and the
invalid-step stop contract.

Examples (inside the prepared mfem guest or any PyMFEM serial environment):

    python examples/dg_euler_mixed.py
    python examples/dg_euler_mixed.py --profile quick
    python examples/dg_euler_mixed.py --profile thorough --guest-note

The final stdout line is ``DG_EULER_VERIFY_JSON <report>`` and the process
exit code is 0 exactly when every acceptance check passes.  Full tables are
written to ``--outdir`` (default ``dg_euler_evidence/``).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dg_mixed as dm


PROFILES: Dict[str, Dict[str, Any]] = {
    "quick": {
        "order": 2, "t_final": 0.01, "cfl": 0.3,
        "ref_cells": 24, "eval_grid": 512, "study_orders": [],
        "ref_assembly": "element",
        "aggr_factor": 24.0, "top_cells": 4,
    },
    "standard": {
        "order": 2, "t_final": 0.02, "cfl": 0.3,
        "ref_cells": 64, "eval_grid": 1024, "study_orders": [],
        "ref_assembly": "matrix_free",
        "aggr_factor": 24.0, "top_cells": 5,
    },
    "thorough": {
        "order": 2, "t_final": 0.02, "cfl": 0.3,
        "ref_cells": 128, "eval_grid": 2048, "study_orders": [1, 3],
        "ref_assembly": "element",
        "aggr_factor": 24.0, "top_cells": 6,
    },
}

# Physical setup shared by every case so the comparison is controlled.
RHO_BG = 1.0
VELOCITY = 0.5
PRESSURE_BG = 1.0
PULSE_AMPLITUDE = 1.0
PULSE_CENTER = 0.385
# Width is a few fine-cell sizes: steep enough to straddle the 0.01/0.02/0.05
# resolution jumps, smooth enough for the P2 source run and the fine reference
# to show a meaningful high-order error magnitude.
PULSE_WIDTH = 0.03

# Dedicated harsh profile for the robustness/contract probes.  It reproduces
# the reported failure mode (a narrow pulse crossing the resolution jump) so
# the stop / dt-halving / P0-backstop behaviour is exercised deterministically
# independently of the smoother acceptance front used for error measurement.
HARSH_WIDTH = 0.012
HARSH_AMPLITUDE = 1.2
AGGR_DT = 0.008
AGGR_TFINAL = 0.02
# A single given step of 0.02 on the mixed mesh reproducibly produces an
# invalid high-order state (negative/NaN) with the default safe schedule;
# the no-recovery probe must therefore stop at the initial usable time 0.
BAD_DT = 0.02
BAD_DT_TFINAL = 0.02
# Parameters for the end-to-end low-order backstop probe: the first HO step
# fails, bisection is disabled so the conservative P0 recovery fires, and
# the run then resumes the high-order operator at the reduced step.
P0_E2E_DT = 0.02
P0_E2E_TFINAL = 0.02


def plan_time_step(profile: dm.Callable, hmin: float, order: int,
                    t_final: float, cfl: float) -> Tuple[float, int, float]:
    """Return ``(dt_plan, n_steps, speed_estimate)`` like ex18's CFL rule."""
    speed = dm.estimate_max_speed(profile)
    dt_safe = cfl * hmin / max(speed, 1.0e-12) / (2 * order + 1)
    n_steps = max(1, int(np.ceil(t_final / dt_safe - 1.0e-12)))
    dt_plan = t_final / n_steps
    return dt_plan, n_steps, speed


def _final_face_records(case_report: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [record for record in case_report["face_flux"]
            if float(record["time"]) > 0.0]


def _rel_diff(a: np.ndarray, b: np.ndarray, scale: float) -> float:
    return float(np.max(np.abs(a - b)) / max(scale, 1.0e-300))


def run_verification(profile_name: str = "standard", *,
                     order: Optional[int] = None,
                     t_final: Optional[float] = None,
                     cfl: Optional[float] = None,
                     ref_cells: Optional[int] = None,
                     outdir: Optional[str] = None,
                     verbose: bool = True) -> Dict[str, Any]:
    """Execute the full acceptance suite and return the JSON report."""
    params = dict(PROFILES[profile_name])
    if order is not None:
        params["order"] = int(order)
    if t_final is not None:
        params["t_final"] = float(t_final)
    if cfl is not None:
        params["cfl"] = float(cfl)
    if ref_cells is not None:
        params["ref_cells"] = int(ref_cells)

    order_main = int(params["order"])
    t_end = float(params["t_final"])
    cfl_value = float(params["cfl"])
    eval_xs = (np.arange(int(params["eval_grid"])) + 0.5) / int(params["eval_grid"])
    wall_start = time.perf_counter()

    fwd = dm.build_default_mesh(reverse=False)
    rev = dm.build_default_mesh(reverse=True)
    fine = dm.build_uniform_mesh(int(params["ref_cells"]))

    constant_profile = dm.constant_profile(
        rho=RHO_BG, velocity=VELOCITY, pressure=PRESSURE_BG)
    front_profile = dm.steep_pulse_profile(
        rho_background=RHO_BG, velocity=VELOCITY,
        pressure_background=PRESSURE_BG,
        amplitude_rho=PULSE_AMPLITUDE, center=PULSE_CENTER,
        width=PULSE_WIDTH)
    exact_profile = dm.steep_pulse_profile(
        rho_background=RHO_BG, velocity=VELOCITY,
        pressure_background=PRESSURE_BG,
        amplitude_rho=PULSE_AMPLITUDE,
        center=(PULSE_CENTER + VELOCITY * t_end) % dm.DOMAIN_LENGTH,
        width=PULSE_WIDTH)
    exact_grid = np.asarray(exact_profile(eval_xs), dtype=np.float64).T
    harsh_profile = dm.steep_pulse_profile(
        rho_background=RHO_BG, velocity=VELOCITY,
        pressure_background=PRESSURE_BG,
        amplitude_rho=HARSH_AMPLITUDE, center=PULSE_CENTER,
        width=HARSH_WIDTH)

    dt_plan, n_steps, speed_est = plan_time_step(
        front_profile, fwd.hmin, order_main, t_end, cfl_value)
    if verbose:
        print("DG_MIXED profile=%s order=%d t_final=%.4g hmin=%.5g "
              "speed=%.4g dt=%.6g steps=%d"
              % (profile_name, order_main, t_end, fwd.hmin, speed_est,
                 dt_plan, n_steps), flush=True)

    cases: Dict[str, Dict[str, Any]] = {}
    results: Dict[str, dm.CaseResult] = {}

    def run(key: str, bundle: dm.MeshBundle, order_use: int,
            profile: dm.Callable, dt_use: float, *, assembly: str = "element",
            **kwargs: Any) -> dm.CaseResult:
        if verbose:
            print("-> running %s (%s, order=%d, dt=%.6g)"
                  % (key, assembly, order_use, dt_use), flush=True)
        result = dm.run_case(
            bundle=bundle, order=order_use, profile=profile, dt=dt_use,
            t_final=t_end, assembly=assembly, cfl=cfl_value,
            top_cells=int(params["top_cells"]), label=key,
            eval_xs=eval_xs, verbose=verbose, **kwargs)
        cases[key] = result.report
        results[key] = result
        if verbose:
            rep = result.report
            print("   %s status=%s t=%.5g steps=%d drift=%.2e min_rho=%.4g "
                  "min_p=%.4g wall=%.1fs events=%d"
                  % (key, rep["status"], rep["t_final"],
                     rep["steps_completed"], rep["drift_ratio"],
                     rep["final_state"]["min_density"],
                     rep["final_state"]["min_pressure"],
                     rep["wall_seconds"], len(rep["events"])), flush=True)
        return result

    # 1) Constant equilibrium, same step schedule for both assemblies.
    const_ea = run("constant_element", fwd, order_main, constant_profile,
                   dt_plan, assembly="element")
    const_mf = run("constant_matrix_free", fwd, order_main, constant_profile,
                   dt_plan, assembly="matrix_free")

    # 2) Steep front across the mixed-resolution transition, both assemblies.
    front_ea = run("front_element", fwd, order_main, front_profile, dt_plan,
                   assembly="element")
    front_mf = run("front_matrix_free", fwd, order_main, front_profile,
                   dt_plan, assembly="matrix_free")

    # 3) Fine uniform-grid reference (same physical problem, smaller cells).
    fine_dt, fine_steps, fine_speed = plan_time_step(
        front_profile, fine.hmin, order_main, t_end, cfl_value)
    fine_ref = run("fine_reference", fine, order_main, front_profile,
                   fine_dt, assembly=str(params.get("ref_assembly", "element")),
                   with_face_flux=False)
    cases["fine_reference"]["planned_steps"] = fine_steps

    # 4) Reversed element numbering with the identical physical initial state.
    reversed_front = run("reversed_numbering", rev, order_main,
                         front_profile, dt_plan, assembly="element")

    # 5) High-order study on the source mixed grid (short run).
    study: Dict[str, Any] = {}
    for study_order in params["study_orders"]:
        study_dt, study_steps, _ = plan_time_step(
            front_profile, fwd.hmin, int(study_order), t_end, cfl_value)
        study_result = run("order_study_p%d" % study_order, fwd,
                           int(study_order), front_profile, study_dt,
                           assembly="element", with_face_flux=False)
        study["p%d" % study_order] = _error_metrics(study_result, exact_grid,
                                                     results["fine_reference"])

    # 6) Aggressive step on the harsh front with its own horizon: triggers the
    #    rollback + high-order dt-halving ladder (the "smaller step fixes it"
    #    symptom from the report) and completes with a valid conservative state.
    if verbose:
        print("-> running aggressive_dt_recovery (harsh front, dt=%g, T=%g)"
              % (AGGR_DT, AGGR_TFINAL), flush=True)
    aggressive = dm.run_case(
        bundle=fwd, order=order_main, profile=harsh_profile, dt=AGGR_DT,
        t_final=AGGR_TFINAL, assembly="element", bisect_levels=5,
        allow_p0_backstop=True, max_steps=800,
        label="aggressive_dt_recovery", with_face_flux=False)
    cases["aggressive_dt_recovery"] = aggressive.report
    if verbose:
        rep = aggressive.report
        print("   aggressive_dt_recovery status=%s t=%.4g steps=%d halve=%d "
              "p0=%d min_rho=%.4g drift=%.1e events=%d wall=%.1fs"
              % (rep["status"], rep["t_final"], rep["steps_completed"],
                 rep["halving_events"], rep["p0_backstop_steps"],
                 rep["final_state"]["min_density"], rep["drift_ratio"],
                 len(rep["events"]), rep["wall_seconds"]), flush=True)

    # 7) Given step that is too large with no recovery: must report the last
    #    usable time instead of publishing an illegal state.  The horizon is
    #    set equal to the given step so it is not trimmed by t_final.
    if verbose:
        print("-> running infeasible_step_stop (dt=%g, no recovery)" % BAD_DT,
              flush=True)
    infeasible = dm.run_case(
        bundle=fwd, order=order_main, profile=harsh_profile, dt=BAD_DT,
        t_final=BAD_DT_TFINAL, assembly="element", bisect_levels=0,
        allow_p0_backstop=False, max_steps=2, label="infeasible_step_stop",
        with_face_flux=False)
    cases["infeasible_step_stop"] = infeasible.report
    if verbose:
        rep = infeasible.report
        print("   infeasible_step_stop status=%s last_valid_time=%g msg=%s"
              % (rep["status"], rep["last_valid_time"], rep["stop_message"]),
              flush=True)

    # 7b) End-to-end low-order backstop: the P0 recovery fires and the run
    #     resumes the high-order DG space (no global/permanent downgrade).
    if verbose:
        print("-> running p0_backstop_e2e (dt=%g, P0 ladder)" % P0_E2E_DT,
              flush=True)
    p0_e2e = dm.run_case(
        bundle=fwd, order=order_main, profile=harsh_profile, dt=P0_E2E_DT,
        t_final=P0_E2E_TFINAL, assembly="element", bisect_levels=0,
        allow_p0_backstop=True, max_steps=200, label="p0_backstop_e2e",
        with_face_flux=False)
    cases["p0_backstop_e2e"] = p0_e2e.report
    if verbose:
        rep = p0_e2e.report
        print("   p0_backstop_e2e status=%s steps=%d p0=%d valid=%s drift=%.1e"
              % (rep["status"], rep["steps_completed"],
                 rep["p0_backstop_steps"], rep["final_state"]["valid"],
                 rep["drift_ratio"]), flush=True)

    # 8) Direct P0 backstop kernel check (conservative + positivity).
    p0_check = _p0_kernel_check(fwd, order_main, front_profile, dt_plan)
    cases["p0_backstop_kernel"] = p0_check

    # ------------------------------------------------------------------
    # Comparisons and acceptance checks
    # ------------------------------------------------------------------
    checks: Dict[str, bool] = {}
    metrics: Dict[str, Any] = {}

    const_dev = max(const_ea.report["max_nodal_deviation_from_initial"],
                   const_mf.report["max_nodal_deviation_from_initial"])
    const_steps_same = (
        const_ea.report["steps_completed"] == n_steps
        and const_mf.report["steps_completed"] == n_steps
        and front_ea.report["steps_completed"] == n_steps
        and front_mf.report["steps_completed"] == n_steps)
    checks["constant_field_exact"] = bool(
        const_ea.report["reached_final_time"]
        and const_mf.report["reached_final_time"]
        and const_dev <= dm.CONSTANT_DEVIATION_LIMIT)
    metrics["constant_max_nodal_deviation"] = const_dev
    metrics["shared_steps"] = n_steps
    checks["same_step_count"] = bool(const_steps_same)

    front_main = [front_ea.report, front_mf.report]
    checks["front_no_illegal_state"] = bool(
        all(case["final_state"]["valid"]
            and case["quadrature_state"]["valid"]
            and case["final_state"]["min_density"] > 0.0
            and case["final_state"]["min_pressure"] > 0.0
            for case in front_main))
    checks["front_reached_final"] = bool(
        all(case["reached_final_time"] and case["status"] == "completed"
            for case in front_main))
    drift_ratio = max(case["drift_ratio"] for case in front_main)
    drift_const = max(const_ea.report["drift_ratio"],
                      const_mf.report["drift_ratio"])
    checks["total_drift_below_1e6"] = bool(
        drift_ratio < dm.DRIFT_LIMIT and drift_const < dm.DRIFT_LIMIT)
    metrics["front_drift_ratio_max"] = drift_ratio
    metrics["constant_drift_ratio_max"] = drift_const
    metrics["front_min_density"] = min(
        case["final_state"]["min_density"] for case in front_main)
    metrics["front_min_pressure"] = min(
        case["final_state"]["min_pressure"] for case in front_main)

    errors = {
        "front_element": _error_metrics(front_ea, exact_grid, fine_ref),
        "front_matrix_free": _error_metrics(front_mf, exact_grid, fine_ref),
        "fine_reference": _error_metrics(fine_ref, exact_grid, None),
        "reversed_numbering": _error_metrics(reversed_front, exact_grid, fine_ref),
    }
    metrics["errors"] = errors
    checks["fine_reference_finite"] = bool(
        fine_ref.report["reached_final_time"]
        and np.all(np.isfinite(fine_ref.grid_state))
        and np.isfinite(errors["fine_reference"]["rel_rmse_combined"]))
    checks["coarse_error_magnitude_reported"] = bool(
        np.isfinite(errors["front_element"]["rel_rmse_combined"])
        and errors["front_element"]["rel_rmse_combined"] < 0.25)
    metrics["order_study"] = study

    # High-order behaviour is retained: every main source-grid step used the
    # requested P_o space; recovery events are local in time and never change
    # the order recorded by the case.
    high_order_retained = all(
        case["requested_order_retained"] == order_main
        and case["order"] == order_main
        and case["p0_backstop_steps"] == 0
        and case["halving_events"] == 0
        for case in front_main + [const_ea.report, const_mf.report])
    checks["high_order_not_permanently_downgraded"] = bool(high_order_retained)
    checks["p0_kernel_conservative"] = bool(p0_check["valid"]
                                            and p0_check["drift_ratio"] < 1e-12)

    # Two assembly modes: state and face-flux agreement plus wavefront location.
    state_scale = max(1.0, float(np.max(np.abs(front_ea.final_state))),
                      float(np.max(np.abs(front_mf.final_state))))
    state_rel = _rel_diff(front_ea.final_state, front_mf.final_state, state_scale)
    ea_faces = {round(r["x"], 12): np.asarray(r["numerical_flux"])
                for r in _final_face_records(front_ea.report)}
    mf_faces = {round(r["x"], 12): np.asarray(r["numerical_flux"])
                for r in _final_face_records(front_mf.report)}
    common_x = sorted(set(ea_faces) & set(mf_faces))
    face_scale = 1.0
    face_diff = 0.0
    for x in common_x:
        face_scale = max(face_scale, float(np.max(np.abs(ea_faces[x]))),
                         float(np.max(np.abs(mf_faces[x]))))
        face_diff = max(face_diff, float(np.max(np.abs(ea_faces[x] - mf_faces[x]))))
    face_rel = face_diff / face_scale
    ea_wave_x = front_ea.report["wavefront"][0]["x"] if front_ea.report["wavefront"] else None
    mf_wave_x = front_mf.report["wavefront"][0]["x"] if front_mf.report["wavefront"] else None
    wavefront_match = (ea_wave_x is not None and mf_wave_x is not None
                       and abs(ea_wave_x - mf_wave_x) <= 1.0e-12)
    checks["assembly_modes_agree"] = bool(
        state_rel <= dm.ASSEMBLY_REL_LIMIT and face_rel <= dm.ASSEMBLY_REL_LIMIT)
    checks["wavefront_face_match"] = bool(wavefront_match)
    metrics["assembly_compare"] = {
        "state_max_abs_diff": state_rel * state_scale,
        "state_rel_diff": state_rel,
        "face_flux_max_abs_diff": face_diff,
        "face_flux_rel_diff": face_rel,
        "tolerance": dm.ASSEMBLY_REL_LIMIT,
        "wavefront_x_element": ea_wave_x,
        "wavefront_x_matrix_free": mf_wave_x,
        "wavefront_match": wavefront_match,
        "cost_element": front_ea.report["cost"],
        "cost_matrix_free": front_mf.report["cost"],
        "cost_constant_element": const_ea.report["cost"],
        "cost_constant_matrix_free": const_mf.report["cost"],
    }

    # Reversed numbering -> physical-coordinate conservation records agree.
    fwd_ledger = {row["x_center"]: np.array([
        row["integral_rho"], row["integral_mom"], row["integral_eng"]])
        for row in front_ea.report["physical_ledger"]}
    rev_ledger = {row["x_center"]: np.array([
        row["integral_rho"], row["integral_mom"], row["integral_eng"]])
        for row in reversed_front.report["physical_ledger"]}
    ledger_keys = sorted(set(fwd_ledger) & set(rev_ledger))
    ledger_scale = max(1.0, max(float(np.max(np.abs(v))) for v in fwd_ledger.values()))
    ledger_diff = max(float(np.max(np.abs(fwd_ledger[k] - rev_ledger[k])))
                      for k in ledger_keys)
    ledger_rel = ledger_diff / ledger_scale
    rev_faces = {round(r["x"], 12): np.asarray(r["numerical_flux"])
                 for r in _final_face_records(reversed_front.report)}
    rev_face_diff = 0.0
    rev_face_scale = 1.0
    for x in sorted(set(ea_faces) & set(rev_faces)):
        rev_face_scale = max(rev_face_scale,
                             float(np.max(np.abs(ea_faces[x]))),
                             float(np.max(np.abs(rev_faces[x]))))
        rev_face_diff = max(rev_face_diff,
                            float(np.max(np.abs(ea_faces[x] - rev_faces[x]))))
    rev_face_rel = rev_face_diff / rev_face_scale
    reverse_totals_delta = max(abs(a - b) for a, b in zip(
        front_ea.report["totals_final"], reversed_front.report["totals_final"]))
    reverse_scale = max(1.0, max(abs(v) for v in front_ea.report["totals_final"]))
    checks["reverse_numbering_physical_consistency"] = bool(
        reversed_front.report["reached_final_time"]
        and ledger_rel <= dm.REVERSE_LEDGER_LIMIT
        and rev_face_rel <= dm.REVERSE_LEDGER_LIMIT * 100
        and reverse_totals_delta / reverse_scale <= 1e-10)
    metrics["reverse_numbering"] = {
        "ledger_max_abs_diff": ledger_diff,
        "ledger_rel_diff": ledger_rel,
        "face_flux_rel_diff": rev_face_rel,
        "totals_max_abs_delta": reverse_totals_delta,
        "totals_rel_delta": reverse_totals_delta / reverse_scale,
        "tolerance_ledger": dm.REVERSE_LEDGER_LIMIT,
    }

    # Invalid-step contract: structured stop at the last usable time.
    infeasible_report = infeasible.report
    stop_contract_ok = (
        infeasible_report["status"] == "stopped_early"
        and infeasible_report["last_valid_time"] == 0.0
        and bool(infeasible_report["stop_message"])
        and infeasible_report["steps_completed"] == 0)
    checks["invalid_step_reports_stop_time"] = bool(stop_contract_ok)
    metrics["infeasible_step"] = {
        "status": infeasible_report["status"],
        "last_valid_time": infeasible_report["last_valid_time"],
        "stop_message": infeasible_report["stop_message"],
        "events": infeasible_report["events"],
    }

    p0e_report = p0_e2e.report
    p0_e2e_ok = (
        p0e_report["status"] == "completed"
        and p0e_report["reached_final_time"]
        and p0e_report["final_state"]["valid"]
        and p0e_report["p0_backstop_steps"] >= 1
        and p0e_report["drift_ratio"] < dm.DRIFT_LIMIT
        and p0e_report["requested_order_retained"] == order_main)
    checks["p0_backstop_local_and_resumes_high_order"] = bool(p0_e2e_ok)
    metrics["p0_backstop_e2e"] = {
        "status": p0e_report["status"],
        "p0_steps": p0e_report["p0_backstop_steps"],
        "halving_events": p0e_report["halving_events"],
        "steps_completed": p0e_report["steps_completed"],
        "final_valid": p0e_report["final_state"]["valid"],
        "drift_ratio": p0e_report["drift_ratio"],
        "events": p0e_report["events"][-10:],
    }

    # Aggressive probe must be handled by the ladder (recover or stop cleanly).
    agg_report = aggressive.report
    aggressive_handled = agg_report["status"] in ("completed", "stopped_early")
    aggressive_recovered = (agg_report["status"] == "completed"
                            and agg_report["final_state"]["valid"])
    ladder_observed = (agg_report["halving_events"] >= 1
                       or agg_report["p0_backstop_steps"] >= 1)
    checks["aggressive_step_ladder_works"] = bool(
        aggressive_handled and aggressive_recovered and ladder_observed)
    metrics["aggressive_recovery"] = {
        "status": agg_report["status"],
        "completed_valid": aggressive_recovered,
        "halving_events": agg_report["halving_events"],
        "p0_steps": agg_report["p0_backstop_steps"],
        "events": agg_report["events"][-8:],
        "last_valid_time": agg_report["last_valid_time"],
        "stop_message": agg_report["stop_message"],
    }

    passed = bool(all(checks.values()))
    report = {
        "schema": "dg_euler_mixed_verification_v1",
        "question_id": "74868",
        "profile": profile_name,
        "passed": passed,
        "checks": checks,
        "parameters": {
            "order": order_main, "t_final": t_end, "cfl": cfl_value,
            "ref_cells": int(params["ref_cells"]), "eval_grid": int(params["eval_grid"]),
            "dt_plan": dt_plan, "shared_steps": n_steps,
            "speed_estimate": speed_est, "bad_dt_demo": BAD_DT,
            "pulse": {"center": PULSE_CENTER, "width": PULSE_WIDTH,
                      "amplitude_rho": PULSE_AMPLITUDE,
                      "rho_bg": RHO_BG, "velocity": VELOCITY,
                      "pressure_bg": PRESSURE_BG},
            "widths": list(dm.DEFAULT_WIDTHS),
            "drift_limit": dm.DRIFT_LIMIT,
        },
        "metrics": metrics,
        "cases": cases,
        "elapsed_seconds": time.perf_counter() - wall_start,
    }

    if outdir is not None:
        write_evidence(outdir, report)
    if verbose:
        print_summary(report)
    return report


def _error_metrics(result: dm.CaseResult, exact_grid: np.ndarray,
                   fine_ref: Optional[dm.CaseResult]) -> Dict[str, Any]:
    """RMSE of a sampled DG state against the exact advected pulse / fine ref."""
    grid = result.grid_state
    if grid is None:
        return {"available": False}
    # Arrays are (n_evaluation_points, N_CONS); reduce over points (axis=0)
    # so every reported vector component corresponds to rho/mom/energy.
    scale = np.maximum(1.0, np.sqrt(np.mean(exact_grid ** 2, axis=0)))
    rmse = np.sqrt(np.mean((grid - exact_grid) ** 2, axis=0))
    rel = rmse / scale
    metrics: Dict[str, Any] = {
        "available": True,
        "rmse_rho": float(rmse[dm.RHO]),
        "rmse_mom": float(rmse[dm.MOM]),
        "rmse_eng": float(rmse[dm.ENG]),
        "rel_rmse": [float(v) for v in rel],
        "rel_rmse_combined": float(np.sqrt(np.mean(rel ** 2))),
    }
    if fine_ref is not None and fine_ref.grid_state is not None:
        diff = grid - fine_ref.grid_state
        ref_scale = np.maximum(1.0, np.sqrt(np.mean(fine_ref.grid_state ** 2, axis=0)))
        rel_ref = np.sqrt(np.mean(diff ** 2, axis=0)) / ref_scale
        metrics["vs_fine_rel_rmse"] = [float(v) for v in rel_ref]
        metrics["vs_fine_rel_combined"] = float(np.sqrt(np.mean(rel_ref ** 2)))
    return metrics


def _p0_kernel_check(bundle: dm.MeshBundle, order: int,
                     profile: dm.Callable, dt: float) -> Dict[str, Any]:
    """Exercise the P0 backstop kernel once and verify conservation/positivity."""
    fec = dm.mfem.DG_FECollection(order, 1)
    fes = dm.mfem.FiniteElementSpace(bundle.mesh, fec)
    vfes = dm.mfem.FiniteElementSpace(bundle.mesh, fec, dm.N_CONS,
                                      dm.mfem.Ordering.byNODES)
    sol = dm.mfem.GridFunction(vfes)
    sol.ProjectCoefficient(dm.make_coefficient(profile))
    ndofs = int(fes.GetNDofs())
    weights = dm.one_integral_weights(fes)
    before = dm.totals_from_data(np.asarray(sol.GetDataArray()), ndofs, weights)
    info = dm.p0_recovery_step(sol, vfes, bundle, dt)
    after = dm.totals_from_data(np.asarray(sol.GetDataArray()), ndofs, weights)
    drift = [after[k] - before[k] for k in range(dm.N_CONS)]
    drift_ratio = max(abs(drift[k]) / max(1.0e-12, abs(before[k]))
                      for k in range(dm.N_CONS))
    return {**info, "totals_before": before, "totals_after": after,
            "drift": drift, "drift_ratio": float(drift_ratio)}


# ---------------------------------------------------------------------------
# Evidence writers
# ---------------------------------------------------------------------------


def write_evidence(outdir: str, report: Dict[str, Any]) -> None:
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "report.json"), "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, sort_keys=True, default=str)

    with open(os.path.join(outdir, "face_flux.csv"), "w", newline="",
              encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["case", "assembly", "time", "x", "periodic_seam",
                         "mfem_face", "left_element", "right_element",
                         "jump_rho", "max_speed", "flux_rho", "flux_mom",
                         "flux_eng"])
        for key, case in report["cases"].items():
            if not isinstance(case, dict) or "face_flux" not in case:
                continue
            for record in case["face_flux"]:
                flux = record["numerical_flux"]
                writer.writerow([key, case.get("assembly", ""), record["time"],
                                 record["x"], record["periodic_seam"],
                                 record["mfem_face"], record["left_element"],
                                 record["right_element"], record["jump_rho"],
                                 record["max_speed"], flux[0], flux[1], flux[2]])

    with open(os.path.join(outdir, "totals.csv"), "w", newline="",
              encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["case", "step", "time", "total_rho", "total_mom",
                         "total_eng"])
        for key, case in report["cases"].items():
            if not isinstance(case, dict) or "totals_series" not in case:
                continue
            for row in case["totals_series"]:
                writer.writerow([key, row["step"], row["time"], row["rho"],
                                 row["mom"], row["eng"]])

    with open(os.path.join(outdir, "critical_cells.csv"), "w", newline="",
              encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["case", "element", "physical_cell", "x_center", "size",
                         "min_density", "min_pressure", "max_speed",
                         "local_cfl", "invalid_nodes", "tags",
                         "integral_rho", "integral_mom", "integral_eng"])
        for key, case in report["cases"].items():
            if not isinstance(case, dict) or "critical_cells" not in case:
                continue
            for row in case["critical_cells"]:
                integral = row["integral"]
                writer.writerow([key, row["element"], row["physical_cell"],
                                 row["x_center"], row["size"],
                                 row["min_density"], row["min_pressure"],
                                 row["max_speed"], row["local_cfl"],
                                 row["invalid_nodes"], ";".join(row["tags"]),
                                 integral[0], integral[1], integral[2]])

    with open(os.path.join(outdir, "physical_ledger.csv"), "w", newline="",
              encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["case", "physical_cell", "x_center", "x_left", "x_right",
                         "length", "mfem_element", "integral_rho",
                         "integral_mom", "integral_eng"])
        for key, case in report["cases"].items():
            if not isinstance(case, dict) or "physical_ledger" not in case:
                continue
            for row in case["physical_ledger"]:
                writer.writerow([key, row["physical_cell"], row["x_center"],
                                 row["x_left"], row["x_right"], row["length"],
                                 row["mfem_element"], row["integral_rho"],
                                 row["integral_mom"], row["integral_eng"]])

    with open(os.path.join(outdir, "errors.csv"), "w", newline="",
              encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["run", "rmse_rho", "rmse_mom", "rmse_eng",
                         "rel_rmse_rho", "rel_rmse_mom", "rel_rmse_eng",
                         "rel_rmse_combined", "vs_fine_rel_combined"])
        for key, metrics_row in report["metrics"]["errors"].items():
            if not metrics_row.get("available"):
                continue
            rel = metrics_row.get("rel_rmse", ["", "", ""])
            writer.writerow([key, metrics_row["rmse_rho"],
                             metrics_row["rmse_mom"], metrics_row["rmse_eng"],
                             rel[0], rel[1], rel[2],
                             metrics_row["rel_rmse_combined"],
                             metrics_row.get("vs_fine_rel_combined", "")])
        for key, metrics_row in report["metrics"].get("order_study", {}).items():
            if metrics_row.get("available"):
                rel = metrics_row.get("rel_rmse", ["", "", ""])
                writer.writerow([key, metrics_row["rmse_rho"],
                                 metrics_row["rmse_mom"], metrics_row["rmse_eng"],
                                 rel[0], rel[1], rel[2],
                                 metrics_row["rel_rmse_combined"],
                                 metrics_row.get("vs_fine_rel_combined", "")])

    with open(os.path.join(outdir, "verification_summary.txt"), "w",
              encoding="utf-8") as handle:
        handle.write(_summary_text(report))


def _summary_text(report: Dict[str, Any]) -> str:
    lines = ["DG Euler mixed-resolution verification (question 74868)",
             "profile=%s passed=%s elapsed=%.1fs"
             % (report["profile"], report["passed"], report["elapsed_seconds"]),
             "parameters: order=%d t_final=%.4g dt=%.9g steps=%d ref_cells=%d"
             % (report["parameters"]["order"], report["parameters"]["t_final"],
                report["parameters"]["dt_plan"],
                report["parameters"]["shared_steps"],
                report["parameters"]["ref_cells"]),
             "", "Checks:"]
    for name, ok in report["checks"].items():
        lines.append("  [%s] %s" % ("PASS" if ok else "FAIL", name))
    metrics = report["metrics"]
    lines += [
        "",
        "constant max nodal deviation: %.3e" % metrics["constant_max_nodal_deviation"],
        "front drift ratio (max):      %.3e" % metrics["front_drift_ratio_max"],
        "constant drift ratio (max):   %.3e" % metrics["constant_drift_ratio_max"],
        "front min density/pressure:  %.6g / %.6g"
        % (metrics["front_min_density"], metrics["front_min_pressure"]),
        "assembly state/face rel diff: %.3e / %.3e (tol %.0e)"
        % (metrics["assembly_compare"]["state_rel_diff"],
           metrics["assembly_compare"]["face_flux_rel_diff"],
           dm.ASSEMBLY_REL_LIMIT),
        "reverse ledger/face rel diff: %.3e / %.3e"
        % (metrics["reverse_numbering"]["ledger_rel_diff"],
           metrics["reverse_numbering"]["face_flux_rel_diff"]),
        "infeasible stop: status=%s last_valid_time=%s"
        % (metrics["infeasible_step"]["status"],
           metrics["infeasible_step"]["last_valid_time"]),
        "aggressive recovery: status=%s halving=%d p0=%d"
        % (metrics["aggressive_recovery"]["status"],
           metrics["aggressive_recovery"]["halving_events"],
           metrics["aggressive_recovery"]["p0_steps"]),
        "p0 backstop e2e:      status=%s p0_steps=%d valid=%s drift=%.1e"
        % (metrics["p0_backstop_e2e"]["status"],
           metrics["p0_backstop_e2e"]["p0_steps"],
           metrics["p0_backstop_e2e"]["final_valid"],
           metrics["p0_backstop_e2e"]["drift_ratio"]),
        "", "Errors vs exact advected pulse (relative combined RMSE):",
    ]
    for key, row in metrics["errors"].items():
        if row.get("available"):
            lines.append("  %-22s %.3e%s"
                         % (key, row["rel_rmse_combined"],
                            ("  vs fine=%.3e" % row["vs_fine_rel_combined"])
                            if "vs_fine_rel_combined" in row else ""))
    for key, row in metrics.get("order_study", {}).items():
        if row.get("available"):
            lines.append("  %-22s %.3e" % (key, row["rel_rmse_combined"]))
    lines.append("")
    return "\n".join(lines) + "\n"


def print_summary(report: Dict[str, Any]) -> None:
    print(_summary_text(report), flush=True)


def compact_report(report: Dict[str, Any], outdir: Optional[str]) -> Dict[str, Any]:
    """Small machine-readable line for stdout / log parsers."""
    metrics = report["metrics"]
    return {
        "schema": report["schema"],
        "question_id": report["question_id"],
        "profile": report["profile"],
        "passed": report["passed"],
        "checks": report["checks"],
        "elapsed_seconds": round(report["elapsed_seconds"], 3),
        "evidence_dir": outdir,
        "parameters": report["parameters"],
        "key_metrics": {
            "constant_max_nodal_deviation": metrics["constant_max_nodal_deviation"],
            "front_drift_ratio_max": metrics["front_drift_ratio_max"],
            "constant_drift_ratio_max": metrics["constant_drift_ratio_max"],
            "front_min_density": metrics["front_min_density"],
            "front_min_pressure": metrics["front_min_pressure"],
            "errors": metrics["errors"],
            "order_study": metrics.get("order_study", {}),
            "assembly_compare": metrics["assembly_compare"],
            "reverse_numbering": metrics["reverse_numbering"],
            "infeasible_step": {
                "status": metrics["infeasible_step"]["status"],
                "last_valid_time": metrics["infeasible_step"]["last_valid_time"],
                "stop_message": metrics["infeasible_step"]["stop_message"],
            },
            "aggressive_recovery": metrics["aggressive_recovery"],
            "p0_backstop_e2e": metrics["p0_backstop_e2e"],
        },
        "case_costs": {
            key: {
                "status": case.get("status"),
                "wall_seconds": case.get("wall_seconds"),
                "step_seconds": case.get("step_seconds"),
                "steps_completed": case.get("steps_completed"),
                "drift_ratio": case.get("drift_ratio"),
                "assembly": case.get("assembly"),
                "order": case.get("order"),
            }
            for key, case in report["cases"].items()
            if isinstance(case, dict) and "status" in case
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", choices=sorted(PROFILES), default="quick",
                        help="quick (default, fast full acceptance), standard "
                             "(t_final=0.02, 64-cell reference), thorough "
                             "(128-cell reference + P1/P3 study)")
    parser.add_argument("-o", "--order", type=int, default=None,
                        help="polynomial degree (default from profile, 2)")
    parser.add_argument("-tf", "--t-final", type=float, default=None)
    parser.add_argument("-c", "--cfl", type=float, default=None)
    parser.add_argument("--ref-cells", type=int, default=None)
    parser.add_argument("--outdir", default="dg_euler_evidence",
                        help="directory for report.json and CSV tables")
    parser.add_argument("--no-files", action="store_true",
                        help="do not write evidence files")
    args = parser.parse_args(argv)

    report = run_verification(
        args.profile, order=args.order, t_final=args.t_final, cfl=args.cfl,
        ref_cells=args.ref_cells, outdir=None if args.no_files else args.outdir)
    compact = compact_report(report, None if args.no_files else args.outdir)
    print("DG_EULER_VERIFY_JSON " + json.dumps(compact, sort_keys=True, default=str),
          flush=True)
    print("DG_EULER_VERIFY_PASSED " + str(bool(report["passed"])).lower(),
          flush=True)
    if not report["passed"]:
        failed = [name for name, ok in report["checks"].items() if not ok]
        print("DG_EULER_VERIFY_FAILED_CHECKS " + ",".join(failed), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
