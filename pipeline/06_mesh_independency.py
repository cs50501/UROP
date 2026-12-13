"""
06_mesh_independency.py

Automated mesh sensitivity assessment.

Actions:
    check   - Check available meshes and configured cases.
    prepare - Generate missing meshes for quality inspection.
    run     - Generate, configure, solve and post-process meshes.
    report  - Compare results from an existing mesh study.

This is a preliminary mesh sensitivity assessment,
not a formal Grid Convergence Index (GCI) calculation.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import subprocess
import sys

from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

PRESETS = ("coarse", "medium", "fine")

METRIC_KEYS = ("pressure_drop_pa", "mean_wss_pa")

OPTIONAL_METRICS = (
    "max_wss_pa",
    "max_velocity_m_s",
    "min_orthogonal_quality",
    "max_cell_equiangle_skew"
)


# 1. FILE HELPERS

def write_json(path, data):
    """Write data to a JSON file."""

    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def read_json(path):
    """Read data from a JSON file."""

    return json.loads(path.read_text(encoding="utf-8"))


def nonempty(path):
    """Check that a file exists and is not empty."""

    return path.is_file() and path.stat().st_size > 0


def case_folder(case):
    """Return and validate the case directory."""

    if not re.fullmatch(r"[A-Za-z0-9_-]+", case):
        raise ValueError("Invalid case name")

    folder = ROOT / "cases" / case

    if not folder.is_dir():
        raise FileNotFoundError(f"Case folder does not exist: {folder}")

    return folder


def mesh_file(folder, preset):
    """Locate a computational mesh."""

    return folder / "meshes" / f"{preset}.msh"


def configured_file(folder, preset):
    """Locate a configured Fluent case."""

    return folder / "solver" / preset / "configured.cas.h5"


def launch_module(module, *args):
    """Execute a pipeline module using the active Python environment."""

    command = [sys.executable, "-m", module, *map(str, args)]

    print("\nCommand:", subprocess.list2cmdline(command), flush=True)

    subprocess.run(command, cwd=str(ROOT), check=True)


# 2. CHECK AVAILABLE MESHES

def check_cases(folder, presets):
    """Check available meshes and configured Fluent cases."""

    print("\n" + "=" * 60)
    print("MESH STUDY PREFLIGHT")
    print("=" * 60)

    ready = True

    for preset in presets:

        mesh_ok = nonempty(mesh_file(folder, preset))
        setup_ok = nonempty(configured_file(folder, preset))

        mesh_status = "READY" if mesh_ok else "MISSING"
        setup_status = "READY" if setup_ok else "MISSING"

        print(f"{preset:7s} | Mesh: {mesh_status:7s} | Configured case: {setup_status}")

        ready &= mesh_ok and setup_ok

    return ready


# 3. AUTOMATIC MESH GENERATION

def ensure_mesh(folder, case, preset, unit):
    """Generate the selected mesh if it does not already exist."""

    path = mesh_file(folder, preset)

    if nonempty(path):

        print(f"\nUsing existing mesh: {path}")

        return path

    if path.exists():
        raise RuntimeError(f"Existing mesh is empty: {path}")

    print(f"\nGenerating {preset} mesh...", flush=True)

    launch_module(
        "pipeline.02_meshing",
        "--case", case,
        "--preset", preset,
        "--stage", "volume",
        "--unit", unit
    )

    if not nonempty(path):
        raise RuntimeError(f"Meshing did not publish the expected file: {path}")

    return path


def prepare_meshes(folder, case, presets, unit):
    """Generate all requested meshes before executing simulations."""

    print("\n" + "=" * 60)
    print("PREPARING MESHES")
    print("=" * 60)

    for index, preset in enumerate(presets, start=1):

        print(f"\n[MESH {index}/{len(presets)}] {preset.upper()}", flush=True)

        ensure_mesh(folder, case, preset, unit)

    print("\nAll requested meshes are available.")
    print("Review mesh quality, consistency and inflation before solving.")

    return 0


# 4. CREATE MESH STUDY

def make_study(folder, case, presets):
    """Create an independent mesh-study directory."""

    study_id = "study_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    study_dir = folder / "mesh_independence" / study_id
    study_dir.mkdir(parents=True, exist_ok=False)

    manifest = {
        "case": case,
        "study_id": study_id,
        "presets_requested": list(presets),
        "status": "RUNNING",
        "runs": {},
        "note": "All meshes must use identical geometry, physics and boundary conditions."
    }

    write_json(study_dir / "manifest.json", manifest)

    template = {
        preset: {
            "cells": None,
            "pressure_drop_pa": None,
            "mean_wss_pa": None
        }
        for preset in PRESETS
    }

    write_json(study_dir / "metrics.json", template)

    return study_dir, manifest


# 5. NUMERICAL HELPERS

def positive_number(value):
    """Accept a positive finite numerical value."""

    if value is None or isinstance(value, bool):
        return None

    try:
        result = float(value)

    except (TypeError, ValueError):
        return None

    if math.isfinite(result) and result > 0:
        return result

    return None


def valid_cells(value):
    """Validate the volume cell count."""

    number = positive_number(value)

    if number is None or not number.is_integer():
        return None

    return int(number)


def relative_change(coarse_value, finer_value):
    """Calculate percentage change relative to the finer mesh."""

    if coarse_value is None or finer_value is None:
        return None

    if finer_value == 0:
        return None

    return abs(coarse_value - finer_value) / abs(finer_value) * 100.0


# 6. VERIFY SOLVER RESULTS

def verify_solution(folder, case, preset, run_id):
    """Verify that the requested solution exists and has converged."""

    run_dir = folder / "solver" / preset / "runs" / run_id

    required_files = (
        "run_summary.json",
        "solved.cas.h5",
        "solved.dat.h5"
    )

    for filename in required_files:

        path = run_dir / filename

        if not nonempty(path):
            raise FileNotFoundError(f"Missing or empty solution file: {path}")

    summary = read_json(run_dir / "run_summary.json")

    expected = {
        "case": case,
        "mesh_preset": preset,
        "run_id": run_id
    }

    for key, value in expected.items():

        if summary.get(key) != value:
            raise ValueError(f"Run summary identity mismatch: {key}")

    if summary.get("status") != "CONVERGED_BY_CHECKS":
        raise RuntimeError(f"Solver did not converge: {summary.get('status')}")

    if summary.get("convergence_verified") is not True:
        raise RuntimeError("Solver convergence was not verified")

    print(f"\nVerified converged solution: {run_id}")

    return run_dir


# 7. AUTOMATIC POST-PROCESSING

def collect_metrics(folder, case, preset, run_id, reuse=False):
    """Extract haemodynamic results from a converged simulation."""

    run_dir = verify_solution(folder, case, preset, run_id)

    metrics_path = run_dir / "metrics.json"

    if not reuse or not nonempty(metrics_path):

        print(f"\nPost-processing {preset} mesh...", flush=True)

        launch_module(
            "pipeline.05_postprocess",
            "--case", case,
            "--mesh-preset", preset,
            "--run-id", run_id
        )

    else:

        print(f"\nReusing existing post-processing results: {metrics_path}")

    if not nonempty(metrics_path):
        raise FileNotFoundError(metrics_path)

    metrics = read_json(metrics_path)

    expected = {
        "case": case,
        "mesh_preset": preset,
        "run_id": run_id,
        "solver_status": "CONVERGED_BY_CHECKS"
    }

    for key, value in expected.items():

        if metrics.get(key) != value:
            raise ValueError(f"Post-processing identity mismatch: {key}")

    if valid_cells(metrics.get("cells")) is None:
        raise ValueError("Invalid volume cell count")

    for key in METRIC_KEYS:

        if positive_number(metrics.get(key)) is None:
            raise ValueError(f"Missing or invalid metric: {key}")

    print(f"\nPost-processing verified for {preset} mesh.")

    print(f"Cells: {metrics['cells']}")
    print(f"Pressure drop: {metrics['pressure_drop_pa']:.6f} Pa")
    print(f"Mean WSS: {metrics['mean_wss_pa']:.6f} Pa")

    return metrics


# 8. RUN MESH STUDY

def run_study(folder, case, presets, max_iterations, batch_size, tolerance_percent=5.0, unit="mm", reuse_medium_run=None):
    """Execute the complete automated mesh sensitivity study."""

    if reuse_medium_run is not None:

        if "medium" not in presets:
            raise ValueError("Medium preset must be included when reusing a medium run")

        if not re.fullmatch(r"[A-Za-z0-9_-]+", reuse_medium_run):
            raise ValueError("Invalid medium run ID")

        verify_solution(folder, case, "medium", reuse_medium_run)

        print("\nWARNING: Reusing an existing medium solution.")
        print("Confirm identical geometry, physics and comparable meshing methods.")

    study_dir, manifest = make_study(folder, case, presets)

    manifest_path = study_dir / "manifest.json"
    metrics_path = study_dir / "metrics.json"

    metrics = read_json(metrics_path)

    manifest["reuse_medium_run"] = reuse_medium_run

    write_json(manifest_path, manifest)

    failed = False

    print("\n" + "=" * 60)
    print("AUTOMATED MESH SENSITIVITY STUDY")
    print("=" * 60)

    print(f"Case: {case}")
    print(f"Presets: {presets}")
    print(f"Tolerance: {tolerance_percent}%")
    print(f"Study folder: {study_dir}")

    for index, preset in enumerate(presets, start=1):

        reuse = preset == "medium" and reuse_medium_run is not None

        run_id = reuse_medium_run if reuse else f"{manifest['study_id']}_{preset}"

        run_dir = folder / "solver" / preset / "runs" / run_id

        entry = {
            "run_id": run_id,
            "summary_file": str(run_dir / "run_summary.json"),
            "reused": reuse,
            "return_code": None,
            "status": "RUNNING",
            "step": None
        }

        manifest["runs"][preset] = entry

        write_json(manifest_path, manifest)

        print("\n" + "=" * 60)
        print(f"[{index}/{len(presets)}] RUNNING {preset.upper()} MESH")
        print("=" * 60, flush=True)

        try:

            if not reuse:

                # Step 1: Generate or locate mesh.

                entry["step"] = "meshing"

                write_json(manifest_path, manifest)

                print("\n[STEP 1/4] Mesh generation", flush=True)

                ensure_mesh(folder, case, preset, unit)

                # Step 2: Configure Fluent solver.

                entry["step"] = "solver_setup"

                write_json(manifest_path, manifest)

                print("\n[STEP 2/4] Solver configuration", flush=True)

                configured = configured_file(folder, preset)

                old_mtime = configured.stat().st_mtime_ns if configured.exists() else None

                launch_module(
                    "pipeline.03_solver_setup",
                    "--case", case,
                    "--mesh-preset", preset
                )

                if not nonempty(configured):
                    raise RuntimeError(f"Configured case was not saved: {configured}")

                if configured.stat().st_mtime_ns == old_mtime:
                    raise RuntimeError("Configured case was not updated")

                # Step 3: Execute CFD simulation.

                entry["step"] = "solving"

                write_json(manifest_path, manifest)

                print("\n[STEP 3/4] CFD simulation", flush=True)

                args = [
                    "--case", case,
                    "--mesh-preset", preset,
                    "--run-id", run_id
                ]

                if max_iterations is not None:
                    args += ["--max-iterations", str(max_iterations)]

                if batch_size is not None:
                    args += ["--batch-size", str(batch_size)]

                launch_module("pipeline.04_solver_run", *args)

            else:

                print(f"\nReusing existing medium solution: {run_id}")

            # Step 4: Verify convergence and post-process.

            entry["step"] = "postprocessing"

            write_json(manifest_path, manifest)

            print("\n[STEP 4/4] Verification and post-processing", flush=True)

            metrics[preset] = collect_metrics(folder, case, preset, run_id, reuse)

            write_json(metrics_path, metrics)

            entry.update({
                "status": "COMPLETE",
                "return_code": 0,
                "step": "complete"
            })

            print(f"\n{preset.upper()} MESH SIMULATION COMPLETED")

        except KeyboardInterrupt:

            entry["status"] = "INTERRUPTED"

            manifest["status"] = "INTERRUPTED"

            write_json(manifest_path, manifest)

            print("\nMesh study interrupted by user.")

            raise

        except Exception as error:

            failed = True

            entry.update({
                "status": "FAILED",
                "error": str(error),
                "return_code": getattr(error, "returncode", 1)
            })

            print(f"\nWARNING: {preset} mesh failed: {error}", flush=True)

            print("Continuing to the next requested preset.")

        finally:

            write_json(manifest_path, manifest)

    manifest["status"] = "PARTIAL_OR_FAILED" if failed else "RUNS_COMPLETE"

    write_json(manifest_path, manifest)

    print("\nAll requested mesh simulations have been attempted.")

    # Automatically generate the comparison report.

    report_study(folder, manifest["study_id"], tolerance_percent)

    return 2 if failed else 0


# 9. LOCATE EXISTING STUDY

def choose_study(folder, study_id):
    """Locate a specified study or the latest available study."""

    parent = folder / "mesh_independence"

    if study_id is not None:

        if not re.fullmatch(r"study_[0-9_]+", study_id):
            raise ValueError("Invalid study ID")

        path = parent / study_id

    else:

        matches = sorted(
            p for p in parent.glob("study_*")
            if (p / "manifest.json").is_file()
        ) if parent.exists() else []

        if not matches:
            raise FileNotFoundError("No mesh studies found")

        path = matches[-1]

    if not (path / "manifest.json").is_file():
        raise FileNotFoundError(f"Study manifest missing: {path}")

    return path


# 10. GENERATE MESH SENSITIVITY REPORT

def report_study(folder, study_id, tolerance_percent):
    """Compare coarse, medium and fine mesh results."""

    study_dir = choose_study(folder, study_id)

    manifest = read_json(study_dir / "manifest.json")

    metrics = read_json(study_dir / "metrics.json")

    rows = []

    for preset in PRESETS:

        item = metrics.get(preset, {})

        run = manifest["runs"].get(preset, {})

        summary_file = Path(run["summary_file"]) if run.get("summary_file") else None

        if summary_file and nonempty(summary_file):

            summary = read_json(summary_file)

        else:

            summary = {}

        saved = summary.get("files", {})

        case_ok = bool(saved.get("case") and nonempty(Path(saved["case"])))

        data_ok = bool(saved.get("data") and nonempty(Path(saved["data"])))

        latest = summary.get("latest_convergence_check") or {}

        mass = latest.get("mass_balance") or {}

        residuals = latest.get("residuals") or {}

        identity_ok = (
            summary.get("case") == manifest["case"]
            and summary.get("mesh_preset") == preset
            and summary.get("run_id") == run.get("run_id")
        )

        rows.append({
            "preset": preset,
            "cells": valid_cells(item.get("cells")),
            "pressure_drop_pa": positive_number(item.get("pressure_drop_pa")),
            "mean_wss_pa": positive_number(item.get("mean_wss_pa")),
            "max_wss_pa": item.get("max_wss_pa"),
            "max_velocity_m_s": item.get("max_velocity_m_s"),
            "min_orthogonal_quality": item.get("min_orthogonal_quality"),
            "max_cell_equiangle_skew": item.get("max_cell_equiangle_skew"),
            "solver_status": summary.get("status", "NOT_RUN"),
            "convergence_verified": summary.get("convergence_verified") is True and identity_ok,
            "iterations_completed": residuals.get("iteration"),
            "iterations_submitted": summary.get("iterations_submitted"),
            "mass_imbalance_percent": mass.get("imbalance_percent"),
            "case_saved": case_ok,
            "data_saved": data_ok,
            "run_summary": str(summary_file) if summary_file else ""
        })

    by_name = {row["preset"]: row for row in rows}

    coarse = by_name["coarse"]
    medium = by_name["medium"]
    fine = by_name["fine"]

    # Compare successive mesh resolutions.

    comparison = {}

    for metric in METRIC_KEYS:

        comparison[metric] = {
            "coarse_to_medium_change_percent": relative_change(coarse[metric], medium[metric]),
            "medium_to_fine_change_percent": relative_change(medium[metric], fine[metric])
        }

    # Supplementary comparisons.

    for metric in ("max_wss_pa", "max_velocity_m_s"):

        coarse_value = positive_number(coarse.get(metric))
        medium_value = positive_number(medium.get(metric))
        fine_value = positive_number(fine.get(metric))

        comparison[metric] = {
            "coarse_to_medium_change_percent": relative_change(coarse_value, medium_value),
            "medium_to_fine_change_percent": relative_change(medium_value, fine_value)
        }

    # Criterion 1: Required metrics must exist.

    complete_metrics = all(
        row["cells"] is not None
        and all(row[key] is not None for key in METRIC_KEYS)
        for row in rows
    )

    # Criterion 2: Cell count must increase with refinement.

    increasing_cells = (
        complete_metrics
        and coarse["cells"] < medium["cells"] < fine["cells"]
    )

    # Criterion 3: All simulations must converge.

    solver_verified = all(
        row["solver_status"] == "CONVERGED_BY_CHECKS"
        and row["convergence_verified"]
        and row["case_saved"]
        and row["data_saved"]
        for row in rows
    )

    # Criterion 4: Medium-to-fine changes must be small.

    changes_small = (
        complete_metrics
        and all(
            comparison[key]["medium_to_fine_change_percent"] <= tolerance_percent
            for key in METRIC_KEYS
        )
    )

    # Criterion 5: Differences should reduce with refinement.

    trend_reducing = (
        complete_metrics
        and all(
            comparison[key]["medium_to_fine_change_percent"]
            <= comparison[key]["coarse_to_medium_change_percent"]
            for key in METRIC_KEYS
        )
    )

    # Determine preliminary verdict.

    if not complete_metrics:

        verdict = "INCOMPLETE_METRICS"

    elif not increasing_cells:

        verdict = "INVALID_MESH_ORDER"

    elif not solver_verified:

        verdict = "SOLVER_CONVERGENCE_NOT_VERIFIED"

    elif not changes_small or not trend_reducing:

        verdict = "MESH_SENSITIVITY_NOT_YET_SMALL"

    else:

        verdict = "PRELIMINARY_MESH_SCREEN_PASSED"

    report = {
        "case": manifest["case"],
        "study_id": manifest["study_id"],
        "tolerance_percent": tolerance_percent,
        "verdict": verdict,
        "solver_convergence_verified_all_three": solver_verified,
        "cell_counts_increasing": bool(increasing_cells),
        "medium_fine_changes_within_tolerance": bool(changes_small),
        "differences_decrease_on_refinement": bool(trend_reducing),
        "comparison": comparison,
        "meshes": rows,
        "caution": (
            "Preliminary mesh sensitivity screening only, not a formal GCI calculation. "
            "Verify comparable geometry, physics, mesh quality, inflation and stable haemodynamic quantities."
        )
    }

    # Export JSON report.

    json_path = study_dir / "mesh_independence_report.json"

    write_json(json_path, report)

    # Export spreadsheet-compatible CSV.

    csv_path = study_dir / "mesh_independence_results.csv"

    with csv_path.open("w", newline="", encoding="utf-8") as out:

        writer = csv.DictWriter(out, fieldnames=list(rows[0].keys()))

        writer.writeheader()
        writer.writerows(rows)

    # Print comparison.

    print("\n" + "=" * 70)
    print("MESH SENSITIVITY RESULTS")
    print("=" * 70)

    print(f"\nCase: {manifest['case']}")
    print(f"Study: {manifest['study_id']}")
    print(f"Tolerance: {tolerance_percent:.2f}%")

    print("\nMesh results:")

    for row in rows:

        print(f"\n{row['preset'].upper()} MESH")

        print(f"  Cells: {row['cells']}")
        print(f"  Pressure drop: {row['pressure_drop_pa']} Pa")
        print(f"  Mean WSS: {row['mean_wss_pa']} Pa")
        print(f"  Maximum WSS: {row['max_wss_pa']} Pa")
        print(f"  Maximum velocity: {row['max_velocity_m_s']} m/s")
        print(f"  Minimum orthogonal quality: {row['min_orthogonal_quality']}")
        print(f"  Maximum cell skewness: {row['max_cell_equiangle_skew']}")
        print(f"  Iterations completed: {row['iterations_completed']}")
        print(f"  Solver status: {row['solver_status']}")

    print("\nPercentage differences:")

    for metric, values in comparison.items():

        print(f"\n{metric}:")

        for label, value in values.items():

            formatted = f"{value:.4f}%" if value is not None else "Unavailable"

            print(f"  {label}: {formatted}")

    print("\nAssessment criteria:")

    print(f"  Complete metrics: {complete_metrics}")
    print(f"  Increasing cell count: {increasing_cells}")
    print(f"  All simulations converged: {solver_verified}")
    print(f"  Medium-fine differences within tolerance: {changes_small}")
    print(f"  Differences reduce with refinement: {trend_reducing}")

    print("\n" + "=" * 70)
    print(f"VERDICT: {verdict}")
    print("=" * 70)

    print(f"\nSaved JSON: {json_path}")
    print(f"Saved CSV: {csv_path}")

    return 0


# 11. COMMAND LINE INTERFACE

def main():

    parser = argparse.ArgumentParser(description="Automated Fluent mesh sensitivity assessment")

    parser.add_argument("--case", required=True)

    parser.add_argument("--action", choices=("check", "prepare", "run", "report"), default="check")

    parser.add_argument("--presets", nargs="+", choices=PRESETS, default=list(PRESETS))

    parser.add_argument("--max-iterations", type=int)

    parser.add_argument("--batch-size", type=int)

    parser.add_argument("--study-id")

    parser.add_argument("--tolerance-percent", type=float, default=5.0)

    parser.add_argument("--unit", choices=("mm", "cm", "m"), default="mm")

    parser.add_argument("--reuse-medium-run")

    args = parser.parse_args()

    if not math.isfinite(args.tolerance_percent) or args.tolerance_percent <= 0:
        parser.error("--tolerance-percent must be positive and finite")

    if args.max_iterations is not None and args.max_iterations <= 0:
        parser.error("--max-iterations must be positive")

    if args.batch_size is not None and args.batch_size <= 0:
        parser.error("--batch-size must be positive")

    if len(args.presets) != len(set(args.presets)):
        parser.error("Duplicate mesh presets are not allowed")

    if args.reuse_medium_run and args.action != "run":
        parser.error("--reuse-medium-run requires --action run")

    folder = case_folder(args.case)

    if args.action == "check":

        return 0 if check_cases(folder, args.presets) else 2

    if args.action == "prepare":

        return prepare_meshes(folder, args.case, args.presets, args.unit)

    if args.action == "run":

        return run_study(
            folder,
            args.case,
            args.presets,
            args.max_iterations,
            args.batch_size,
            args.tolerance_percent,
            args.unit,
            args.reuse_medium_run
        )

    return report_study(folder, args.study_id, args.tolerance_percent)


if __name__ == "__main__":
    sys.exit(main())