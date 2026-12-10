import argparse
import gc
import json
import subprocess
import sys
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_condensed_diffusion_delivery as tc
from ngsolve import Norm
from ngsolve import condensed_solve


def memory_metrics():
    process = psutil.Process()
    info = process.memory_info()
    metrics = {
        "rss_mib": info.rss / 1024**2,
    }
    peak = getattr(info, "peak_wset", None)
    if peak is not None:
        metrics["peak_working_set_mib"] = peak / 1024**2
    else:
        metrics["peak_rss_mib"] = process.memory_info().rss / 1024**2
    return metrics


def run_case(
    order,
    maxh,
    mesh_kind="unstructured",
    load_kind="smooth",
    kappa_kind="constant",
    compare=False,
):
    mesh = tc.make_mesh(mesh_kind, maxh)
    fes = tc.H1(mesh, order=order, dirichlet="bottom|right|top|left")
    kappa = tc.coefficient_cf(kappa_kind)
    load = tc.load_cf(load_kind)

    condensed_a, condensed_f = tc.assemble_diffusion(
        fes, kappa, load, condense=True
    )
    solution, info = condensed_solve(
        condensed_a,
        condensed_f,
        dirichlet=0.0,
        return_info=True,
    )

    result = {
        "order": order,
        "maxh": maxh,
        "mesh_kind": mesh_kind,
        "load_kind": load_kind,
        "kappa_kind": kappa_kind,
        "ne": mesh.ne,
        **info,
        **memory_metrics(),
    }

    if compare:
        full_a, full_f = tc.assemble_diffusion(
            fes, kappa, load, condense=False
        )
        reference = tc.direct_reference(fes, full_a, full_f)
        result["dof_relative_error"] = tc.vector_relative_difference(
            solution, reference
        )

        points = tc.interior_points(count=128, seed=20261210)
        reference_values = [
            tc.scalar_at(reference, mesh, px, py) for px, py in points
        ]
        condensed_values = [
            tc.scalar_at(solution, mesh, px, py) for px, py in points
        ]
        import numpy as np

        result["interior_sample_relative_error"] = float(
            np.linalg.norm(
                np.asarray(condensed_values) - np.asarray(reference_values)
            )
            / max(np.linalg.norm(np.asarray(reference_values)), 1.0e-300)
        )
        result["free_residual_relative"] = tc.free_residual_relative(
            fes, full_a, full_f, solution
        )
        result["reference_free_residual_relative"] = tc.free_residual_relative(
            fes, full_a, full_f, reference
        )

    del solution, condensed_a, condensed_f
    if compare:
        del full_a, full_f, reference
    gc.collect()
    result["post_gc_rss_mib"] = memory_metrics()["rss_mib"]
    return result


def print_table(results):
    columns = [
        ("order", "p"),
        ("maxh", "h"),
        ("ne", "ne"),
        ("ndof", "ndof"),
        ("external_free_dofs", "active"),
        ("schur_nze", "S_nze"),
        ("harmonic_extension_nze", "HE_nze"),
        ("inner_solve_nze", "inner_nze"),
        ("peak_working_set_mib", "peak_MiB"),
        ("dof_relative_error", "dof_err"),
        ("interior_sample_relative_error", "sample_err"),
        ("free_residual_relative", "res_err"),
    ]
    header = " ".join(f"{label:>14}" for _, label in columns)
    print(header)
    print("-" * len(header))
    for result in results:
        row = []
        for key, _ in columns:
            value = result.get(key)
            if value is None:
                text = "-"
            elif key == "maxh":
                text = f"{value:.3f}"
            elif isinstance(value, float):
                text = f"{value:.3e}" if abs(value) < 1.0e-2 else f"{value:.1f}"
            else:
                text = str(value)
            row.append(f"{text:>14}")
        print(" ".join(row))


def main():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")

    case_parser = subparsers.add_parser("case")
    case_parser.add_argument("--order", type=int, required=True)
    case_parser.add_argument("--maxh", type=float, required=True)
    case_parser.add_argument("--mesh-kind", default="unstructured")
    case_parser.add_argument("--load-kind", default="smooth")
    case_parser.add_argument("--kappa-kind", default="constant")
    case_parser.add_argument("--compare", action="store_true")
    case_parser.add_argument("--json", action="store_true")

    sweep_parser = subparsers.add_parser("sweep")
    sweep_parser.add_argument("--orders", default="4,6,8")
    sweep_parser.add_argument("--maxhs", default="0.40,0.25,0.16")
    sweep_parser.add_argument(
        "--cases",
        default="all",
        help="all runs the Cartesian product; refinement runs fixed order 6",
    )
    sweep_parser.add_argument("--compare", action="store_true")
    sweep_parser.add_argument("--output", default="condensed_scaling_results.json")

    args = parser.parse_args()

    if args.command == "case":
        result = run_case(
            args.order,
            args.maxh,
            args.mesh_kind,
            args.load_kind,
            args.kappa_kind,
            args.compare,
        )
        if args.json:
            print("@@JSON@@" + json.dumps(result, sort_keys=True))
        else:
            print_table([result])
        return

    orders = [int(value) for value in args.orders.split(",") if value]
    maxhs = [float(value) for value in args.maxhs.split(",") if value]
    selected = []
    if args.cases == "refinement":
        selected = [(6, h) for h in maxhs]
    else:
        selected = [(order, h) for order in orders for h in maxhs]

    results = []
    script = Path(__file__).resolve()
    for order, maxh in selected:
        command = [
            sys.executable,
            str(script),
            "case",
            "--order",
            str(order),
            "--maxh",
            str(maxh),
            "--json",
        ]
        if args.compare:
            command.append("--compare")
        completed = subprocess.run(
            command, check=True, capture_output=True, text=True
        )
        marker = "@@JSON@@"
        line = next(
            line for line in completed.stdout.splitlines() if line.startswith(marker)
        )
        results.append(json.loads(line.removeprefix(marker)))

    print_table(results)
    Path(args.output).write_text(json.dumps(results, indent=2, sort_keys=True))
    print(f"\nwrote {Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
