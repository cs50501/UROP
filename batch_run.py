"""
batch_run.py

Sequentially execute CFD simulations for multiple patient cases.

Workflow:
1. Discover and validate patient cases.
2. Configure Fluent solver.
3. Execute simulation and verify convergence.
4. Extract haemodynamic quantities.
5. Export consolidated batch results.

Existing converged simulations can be reused.
"""

import argparse
import csv
import importlib
import json
import re
import subprocess
import sys

from datetime import datetime
from pathlib import Path
from pipeline.config_loader import load_config

ROOT = Path(__file__).resolve().parent
PRESET = "medium"

METRICS = (
    "cells",
    "iterations_completed",
    "pressure_drop_pa",
    "mean_wss_pa",
    "max_wss_pa",
    "max_velocity_m_s",
    "min_orthogonal_quality",
    "max_cell_equiangle_skew",
    "mass_imbalance_percent"
)

FIELDS = ("case", "mesh_preset", "run_id", "status", "solver_status", *METRICS, "error")


# 1. FILE HELPERS

def require_file(path):
    """Check that a required file exists and is not empty."""

    if not path.is_file() or path.stat().st_size == 0:
        raise FileNotFoundError(f"Missing or empty file: {path}")

    return path


def read_json(path):
    """Read an existing JSON file."""

    return json.loads(require_file(path).read_text(encoding="utf-8"))


def get_run_dir(case, run_id):
    """Locate a simulation run directory."""

    return ROOT / "cases" / case / "solver" / PRESET / "runs" / run_id


def read_summary(case, run_id):
    """Read and validate a simulation summary."""

    summary = read_json(get_run_dir(case, run_id) / "run_summary.json")

    if (summary.get("case"), summary.get("mesh_preset"), summary.get("run_id")) != (case, PRESET, run_id):
        raise ValueError("Run summary does not match the requested run")

    return summary


# 2. VALIDATE CASE INPUTS

def preflight(case, reuse_id):
    """Check case configuration and required simulation files."""

    folder = ROOT / "cases" / case

    require_file(folder / "case.yaml")

    config = load_config(case)

    if config["mesh"]["selected"] != PRESET:
        raise ValueError(f"Set mesh.selected to {PRESET} in case.yaml or default.yaml")

    setup_module = importlib.import_module("pipeline.03_solver_setup")
    setup_module.validate_boundary_config(config)

    if not config["boundaries"].get("walls"):
        raise ValueError("No wall boundaries specified")

    if reuse_id:
        summary = read_summary(case, reuse_id)

        if summary.get("status") != "CONVERGED_BY_CHECKS" or not summary.get("convergence_verified"):
            raise ValueError("Requested reusable run is not converged")

        for name in ("solved.cas.h5", "solved.dat.h5"):
            require_file(get_run_dir(case, reuse_id) / name)

    else:
        require_file(folder / "meshes" / f"{PRESET}.msh")


# 3. EXECUTE PIPELINE MODULE

def run_module(module, *args):
    """Execute an existing pipeline module."""

    command = [sys.executable, "-m", f"pipeline.{module}", *args]

    print("\nCommand:", subprocess.list2cmdline(command), flush=True)

    subprocess.run(command, cwd=ROOT, check=True)


# 4. PROCESS INDIVIDUAL CASE

def process_case(case, reuse_id, batch_id, max_iterations, batch_size):
    """Run solver setup, simulation and post-processing."""

    run_id = reuse_id or batch_id

    row = {
        "case": case,
        "mesh_preset": PRESET,
        "run_id": run_id,
        "status": "STARTING"
    }

    stage = "PREFLIGHT"

    try:
        preflight(case, reuse_id)

        # 4.1 Solver setup and execution

        if not reuse_id:
            stage = "SETUP"

            configured = ROOT / "cases" / case / "solver" / PRESET / "configured.cas.h5"

            previous = configured.stat().st_mtime_ns if configured.exists() else None

            run_module("03_solver_setup", "--case", case)

            require_file(configured)

            if configured.stat().st_mtime_ns == previous:
                raise RuntimeError("Configured case was not updated by solver setup")

            stage = "SOLVE"

            run_module(
                "04_solver_run",
                "--case", case,
                "--mesh-preset", PRESET,
                "--run-id", run_id,
                "--max-iterations", str(max_iterations),
                "--batch-size", str(batch_size)
            )

        # 4.2 Verify convergence

        stage = "VERIFY"

        summary = read_summary(case, run_id)

        row["solver_status"] = summary.get("status")

        latest = summary.get("latest_convergence_check") or {}

        row["iterations_completed"] = (latest.get("residuals") or {}).get("iteration")
        row["mass_imbalance_percent"] = (latest.get("mass_balance") or {}).get("imbalance_percent")

        if summary.get("status") != "CONVERGED_BY_CHECKS" or not summary.get("convergence_verified"):
            row["status"] = summary.get("status") or "UNVERIFIED"
            return row

        # 4.3 Post-processing

        stage = "POSTPROCESS"

        run_dir = get_run_dir(case, run_id)
        metrics_path = run_dir / "metrics.json"

        if not reuse_id or not metrics_path.is_file():
            run_module("05_postprocess", "--case", case, "--mesh-preset", PRESET, "--run-id", run_id)

        metrics = read_json(metrics_path)

        identity = (metrics.get("case"), metrics.get("mesh_preset"), metrics.get("run_id"), metrics.get("solver_status"))

        if identity != (case, PRESET, run_id, "CONVERGED_BY_CHECKS"):
            raise ValueError("Post-processing metrics do not match the converged run")

        for key in ("cells", "pressure_drop_pa", "mean_wss_pa"):
            if metrics.get(key) is None:
                raise ValueError(f"Missing required metric: {key}")

        # 4.4 Record results

        row.update({key: metrics.get(key) for key in METRICS})

        row["status"] = "COMPLETE"

    except Exception as error:
        row["status"] = f"FAILED_{stage}"
        row["error"] = str(error)

    return row


# 5. MAIN BATCH WORKFLOW

def main():

    parser = argparse.ArgumentParser(description="Batch process coronary artery CFD cases")

    parser.add_argument("--cases", nargs="+")
    parser.add_argument("--reuse", action="append", default=[], help="CASE=RUN_ID")
    parser.add_argument("--run", action="store_true", help="Execute simulations instead of only checking inputs")
    parser.add_argument("--max-iterations", type=int, default=1500)
    parser.add_argument("--batch-size", type=int, default=100)

    args = parser.parse_args()

    if args.max_iterations <= 0 or args.batch_size <= 0:
        parser.error("Iteration settings must be positive")

    # Discover patient cases

    cases = args.cases or sorted(
        p.name for p in (ROOT / "cases").iterdir()
        if p.is_dir() and re.fullmatch(r"case\d+", p.name, re.IGNORECASE)
    )

    if not cases or len(cases) != len(set(cases)):
        parser.error("Provide unique case names")

    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", case) for case in cases):
        parser.error("Invalid case name")

    # Identify existing simulations to reuse

    reuse = {}

    for item in args.reuse:
        case, sep, run_id = item.partition("=")

        if not sep or case not in cases or case in reuse or not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
            parser.error(f"Invalid --reuse argument: {item}")

        reuse[case] = run_id

    print(f"\nSelected cases ({len(cases)}): {', '.join(cases)}")

    # 5.1 Check inputs without running simulations

    if not args.run:
        for case in cases:
            try:
                preflight(case, reuse.get(case))
                print(f"{case}: {'REUSE' if case in reuse else 'READY'}")

            except Exception as error:
                print(f"{case}: BLOCKED - {error}")

        return

    # 5.2 Create batch results directory

    batch_id = datetime.now().strftime("batch_%Y%m%d_%H%M%S_%f")

    output = ROOT / "batch_results" / batch_id
    output.mkdir(parents=True, exist_ok=False)

    csv_path = output / "batch_results.csv"

    # 5.3 Process each case sequentially

    with csv_path.open("w", newline="", encoding="utf-8") as file:

        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()

        for case in cases:
            print(f"\n{'=' * 60}")
            print(f"PROCESSING {case}")
            print("=" * 60, flush=True)

            row = process_case(case, reuse.get(case), batch_id, args.max_iterations, args.batch_size)

            writer.writerow(row)
            file.flush()

            print(f"{case}: {row['status']} {row.get('error', '')}", flush=True)

    print(f"\nBatch results saved: {csv_path}")


if __name__ == "__main__":
    main()