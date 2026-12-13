"""
main.py

Persistent, sequential and resumable CFD workflow.

For each patient case:
    1. Verify geometry and configuration.
    2. Generate coarse, medium and fine meshes.
    3. Configure and solve each Newtonian simulation.
    4. Extract haemodynamic metrics.
    5. Perform mesh sensitivity assessment.
    6. Perform Newtonian vs Carreau comparison.
    7. Mark the case as complete.

Execution stops immediately if any stage fails.
Completed operations are reused on subsequent executions.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time

from datetime import datetime
from pathlib import Path
from importlib import import_module

from pipeline.config_loader import load_config


ROOT = Path(__file__).resolve().parent

mesh_study = import_module("pipeline.06_mesh_independency")
fluid_study = import_module("pipeline.07_fluid_sensitivity")
meshing = import_module("pipeline.02_meshing")


# ============================================================
# USER CONFIGURATION
# ============================================================

CASES = [
    "case0004",
    "case0017",
    "case0025",
    "case0030",
    "case0056",
    "case0110",
    "case0116",
    "case0117",
    "case0118",
    "case0123"
]

# Computational folder overrides.
# Preserve the original Case0004 simulation.

CASE_OVERRIDES = {
    "case0004": "case0004_meshstudy"
}

# Existing Newtonian runs that may be reused.
# Only include runs with compatible geometry, physics and meshing settings.

EXISTING_RUNS = {
    "case0017": {
        "medium": "batch_20261213_085205_229805"
    }
}

# Mesh sensitivity settings.

PRESETS = ("coarse", "medium", "fine")

MESH_TOLERANCE_PERCENT = 5.0

ALLOW_FINE_IF_INCONCLUSIVE = True

# Solver settings.

MAX_ITERATIONS = 1500

BATCH_SIZE = 100

CAD_UNIT = "mm"

# Minimum available disk space.

MIN_FREE_DISK_GB = 20

# Persistent workflow state.

STATE_FILE = ROOT / "workflow_state.json"


# ============================================================
# END USER CONFIGURATION
# ============================================================


# 1. GENERAL HELPERS

def timestamp():
    return datetime.now().isoformat(timespec="seconds")


def unique_id():
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def read_json(path):
    return path.read_text(encoding="utf-8") and json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    """Atomically update a JSON checkpoint."""

    path.parent.mkdir(parents=True, exist_ok=True)

    temporary = path.with_suffix(path.suffix + ".tmp")

    temporary.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")

    temporary.replace(path)


def nonempty(path):
    return path.is_file() and path.stat().st_size > 0


def print_header(title):

    print("\n" + "=" * 70)
    print(title)
    print("=" * 70, flush=True)


def check_disk_space():

    free_gb = shutil.disk_usage(ROOT).free / (1024 ** 3)

    print(f"\nAvailable disk space: {free_gb:.2f} GiB")

    if free_gb < MIN_FREE_DISK_GB:
        raise RuntimeError(f"Insufficient disk space: {free_gb:.2f} GiB")


def launch_module(module, *args):
    """Execute a pipeline module using the active Python environment."""

    check_disk_space()

    command = [sys.executable, "-m", module, *map(str, args)]

    print("\nCommand:", subprocess.list2cmdline(command), flush=True)

    subprocess.run(command, cwd=str(ROOT), check=True)


# 2. PERSISTENT WORKFLOW STATE

def load_state():
    """Load or initialise the overall workflow checkpoint."""

    if STATE_FILE.exists():

        state = read_json(STATE_FILE)

    else:

        state = {
            "created_at": timestamp(),
            "updated_at": timestamp(),
            "status": "PENDING",
            "current_case": None,
            "current_stage": None,
            "cases": {}
        }

    for case in CASES:

        state["cases"].setdefault(case, {
            "status": "PENDING",
            "computational_case": CASE_OVERRIDES.get(case, case),
            "study_id": None,
            "current_stage": None,
            "current_preset": None,
            "fluid_attempt": None,
            "error": None
        })

    save_state(state)

    return state


def save_state(state):

    state["updated_at"] = timestamp()

    write_json(STATE_FILE, state)


def checkpoint(state, case, stage, preset=None):
    """Record the current operation before executing it."""

    entry = state["cases"][case]

    state["current_case"] = case

    state["current_stage"] = stage

    state["status"] = "RUNNING"

    entry["status"] = "RUNNING"

    entry["current_stage"] = stage

    entry["current_preset"] = preset

    entry["error"] = None

    save_state(state)

    print(f"\n[CHECKPOINT] {case} | {stage} | {preset or '-'}", flush=True)


def mark_complete(state, case):
    """Mark a patient case as fully processed."""

    entry = state["cases"][case]

    entry["status"] = "COMPLETE"

    entry["completed_at"] = timestamp()

    entry["current_stage"] = "complete"

    entry["current_preset"] = None

    entry["error"] = None

    save_state(state)

    print_header(f"{case.upper()} FULLY COMPLETED")


def mark_failed(state, case, error, status="FAILED"):

    entry = state["cases"][case]

    state["status"] = status

    entry["status"] = status

    entry["error"] = repr(error)

    save_state(state)

    print_header(f"WORKFLOW STOPPED: {case.upper()}")

    print(f"Stage: {entry['current_stage']}")

    print(f"Mesh preset: {entry['current_preset']}")

    print(f"Error: {error}")

    print(f"Checkpoint saved: {STATE_FILE}")

    print("\nCorrect the problem and execute main.py again.")


# 3. CASE PREFLIGHT

def verify_case_inputs(case):
    """Check that the manually prepared case is ready."""

    folder = ROOT / "cases" / case

    if not folder.is_dir():
        raise FileNotFoundError(folder)

    geometry = meshing.find_geometry(folder)

    config_file = folder / "case.yaml"

    if not nonempty(config_file):
        raise FileNotFoundError(f"Missing case configuration: {config_file}")

    config = load_config(case)

    meshing.get_expected_boundaries(config)

    if config["fluid"]["viscosity_model"] != "newtonian":
        raise RuntimeError("The mesh sensitivity study requires a Newtonian baseline")

    print(f"\nGeometry: {geometry}")

    print(f"Configuration: {config_file}")

    return folder


def input_fingerprint(folder):
    """Detect changes to geometry or simulation configuration."""

    paths = [
        meshing.find_geometry(folder),
        folder / "case.yaml",
        ROOT / "config" / "default.yaml",
        ROOT / "config" / "mesh_presets.yaml"
    ]

    digest = hashlib.sha256()

    for path in paths:

        digest.update(path.name.encode())

        with path.open("rb") as file:

            for chunk in iter(lambda: file.read(1024 * 1024), b""):

                digest.update(chunk)

    return digest.hexdigest()


# 4. LOCATE OR CREATE A MESH STUDY

def get_study(state, patient, folder, case):
    """Reuse the existing study instead of creating one every time."""

    entry = state["cases"][patient]

    study_id = entry.get("study_id")

    if study_id is not None:

        study_dir = mesh_study.choose_study(folder, study_id)

        manifest = read_json(study_dir / "manifest.json")

    else:

        try:

            study_dir = mesh_study.choose_study(folder, None)

            manifest = read_json(study_dir / "manifest.json")

            print(f"\nAdopting existing study: {study_dir.name}")

        except FileNotFoundError:

            study_dir, manifest = mesh_study.make_study(folder, case, PRESETS)

            print(f"\nCreated new study: {study_dir.name}")

        entry["study_id"] = manifest["study_id"]

        save_state(state)

    if manifest["case"] != case:
        raise RuntimeError("Mesh study case mismatch")

    if set(manifest["presets_requested"]) != set(PRESETS):
        raise RuntimeError("Existing study does not contain the required mesh presets")

    return study_dir, manifest


# 5. LOCATE EXISTING SOLVER RESULTS

def solution_available(folder, case, preset, run_id):
    """Check whether an existing run is valid and converged."""

    if not run_id:
        return False

    try:

        mesh_study.verify_solution(folder, case, preset, run_id)

        return True

    except (FileNotFoundError, RuntimeError, ValueError):

        return False


def get_run_entry(patient, folder, case, preset, manifest):
    """Reuse valid results or assign a new run ID."""

    runs = manifest["runs"]

    if preset not in runs:

        existing = EXISTING_RUNS.get(patient, {}).get(preset)

        runs[preset] = {
            "run_id": existing,
            "status": "PENDING",
            "step": None,
            "reused": False,
            "configured_ready": False,
            "return_code": None,
            "previous_attempts": []
        }

    entry = runs[preset]

    entry.setdefault("previous_attempts", [])

    run_id = entry.get("run_id")

    if solution_available(folder, case, preset, run_id):

        entry["reused"] = True

    else:

        # Never overwrite an earlier failed solver attempt.

        if run_id is not None:

            old_run = folder / "solver" / preset / "runs" / run_id

            if old_run.exists():

                entry["previous_attempts"].append(run_id)

                run_id = None

        if run_id is None:

            run_id = f"{manifest['study_id']}_{preset}_{unique_id()}"

        entry["run_id"] = run_id

        entry["reused"] = False

        entry["status"] = "PENDING"

    run_dir = folder / "solver" / preset / "runs" / run_id

    entry["summary_file"] = str(run_dir / "run_summary.json")

    return entry


# 6. PROCESS ONE MESH PRESET

def process_mesh(state, patient, folder, case, preset, study_dir, manifest):
    """Generate, configure, solve and post-process one mesh."""

    manifest_path = study_dir / "manifest.json"

    metrics_path = study_dir / "metrics.json"

    entry = get_run_entry(patient, folder, case, preset, manifest)

    run_id = entry["run_id"]

    write_json(manifest_path, manifest)

    print_header(f"{patient.upper()} — {preset.upper()} MESH")

    try:

        # Step 1: Reuse an existing converged solution if possible.

        if solution_available(folder, case, preset, run_id):

            print(f"\nReusing converged simulation: {run_id}")

        else:

            # Step 2: Generate or reuse computational mesh.

            checkpoint(state, patient, "meshing", preset)

            entry["step"] = "meshing"

            write_json(manifest_path, manifest)

            if not nonempty(mesh_study.mesh_file(folder, preset)):

                check_disk_space()

            mesh_study.ensure_mesh(folder, case, preset, CAD_UNIT)

            # Step 3: Configure solver.

            checkpoint(state, patient, "solver_setup", preset)

            entry["step"] = "solver_setup"

            write_json(manifest_path, manifest)

            configured = mesh_study.configured_file(folder, preset)

            if entry.get("configured_ready") and nonempty(configured):

                print(f"\nReusing configured Fluent case: {configured}")

            else:

                old_mtime = configured.stat().st_mtime_ns if configured.exists() else None

                launch_module(
                    "pipeline.03_solver_setup",
                    "--case", case,
                    "--mesh-preset", preset
                )

                if not nonempty(configured):
                    raise RuntimeError("Configured Fluent case was not saved")

                if configured.stat().st_mtime_ns == old_mtime:
                    raise RuntimeError("Configured Fluent case was not updated")

                entry["configured_ready"] = True

                write_json(manifest_path, manifest)

            # Step 4: Execute CFD simulation.

            checkpoint(state, patient, "solving", preset)

            entry["step"] = "solving"

            write_json(manifest_path, manifest)

            launch_module(
                "pipeline.04_solver_run",
                "--case", case,
                "--mesh-preset", preset,
                "--run-id", run_id,
                "--max-iterations", MAX_ITERATIONS,
                "--batch-size", BATCH_SIZE
            )

            # A zero exit code alone is not sufficient.

            mesh_study.verify_solution(folder, case, preset, run_id)

        # Step 5: Post-process the converged solution.

        checkpoint(state, patient, "postprocessing", preset)

        entry["step"] = "postprocessing"

        write_json(manifest_path, manifest)

        run_dir = folder / "solver" / preset / "runs" / run_id

        if not nonempty(run_dir / "metrics.json"):

            check_disk_space()

        metrics = mesh_study.collect_metrics(
            folder, case, preset, run_id, reuse=True
        )

        # Store results in the mesh-study metrics file.

        all_metrics = read_json(metrics_path) if metrics_path.exists() else {}

        all_metrics[preset] = metrics

        write_json(metrics_path, all_metrics)

        entry["status"] = "COMPLETE"

        entry["step"] = "complete"

        entry["return_code"] = 0

        entry.pop("error", None)

        write_json(manifest_path, manifest)

        print(f"\n{preset.upper()} MESH FULLY COMPLETED")

    except KeyboardInterrupt:

        entry["status"] = "INTERRUPTED"

        manifest["status"] = "INTERRUPTED"

        write_json(manifest_path, manifest)

        raise

    except Exception as error:

        entry["status"] = "FAILED"

        entry["error"] = repr(error)

        entry["return_code"] = getattr(error, "returncode", 1)

        manifest["status"] = "FAILED"

        write_json(manifest_path, manifest)

        # Stop immediately instead of processing the next mesh.

        raise


# 7. MESH SENSITIVITY ASSESSMENT

def execute_mesh_study(state, patient, folder, case, study_dir, manifest):
    """Process all three meshes and compare their results."""

    manifest["status"] = "RUNNING"

    write_json(study_dir / "manifest.json", manifest)

    for preset in PRESETS:

        process_mesh(state, patient, folder, case, preset, study_dir, manifest)

    checkpoint(state, patient, "mesh_sensitivity_report")

    mesh_study.report_study(
        folder,
        study_dir.name,
        MESH_TOLERANCE_PERCENT
    )

    report = read_json(study_dir / "mesh_independence_report.json")

    if not report["solver_convergence_verified_all_three"]:
        raise RuntimeError("Not all mesh simulations converged")

    if not report["cell_counts_increasing"]:
        raise RuntimeError("Invalid mesh refinement sequence")

    manifest["status"] = "RUNS_COMPLETE"

    write_json(study_dir / "manifest.json", manifest)

    return report


# 8. AUTOMATIC MESH SELECTION

def select_mesh(report):

    verdict = report["verdict"]

    if verdict == "PRELIMINARY_MESH_SCREEN_PASSED":

        print("\nMedium mesh selected.")

        return "medium"

    if verdict == "MESH_SENSITIVITY_NOT_YET_SMALL" and ALLOW_FINE_IF_INCONCLUSIVE:

        print("\nWARNING: Preliminary mesh sensitivity criteria were not satisfied.")

        print("Using the fine mesh for exploratory viscosity comparison.")

        print("Mesh independence has not been established.")

        return "fine"

    raise RuntimeError(f"Mesh sensitivity assessment failed: {verdict}")


# 9. RECOVER OR SELECT CARREAU ATTEMPT

def select_fluid_attempt(state, patient, case, preset, study_dir):
    """Reuse a valid Carreau run or retry a failed simulation."""

    entry = state["cases"][patient]

    fluid_dir = study_dir / "fluid_sensitivity" / preset

    attempts = []

    if fluid_dir.exists():

        for path in fluid_dir.glob("attempt_*"):

            suffix = path.name.removeprefix("attempt_")

            if suffix.isdigit():

                attempts.append(int(suffix))

    attempt = max(attempts, default=1)

    while True:

        stamp = study_dir.name.removeprefix("study_")

        carreau_case = f"{case}_carreau_{preset}_{stamp}_a{attempt:02d}"

        case_dir = ROOT / "cases" / carreau_case

        manifest_path = fluid_dir / f"attempt_{attempt:02d}" / "manifest.json"

        run_dir = case_dir / "solver" / preset / "runs" / "carreau_run"

        configured = case_dir / "solver" / preset / "configured.cas.h5"

        if not manifest_path.exists():

            if case_dir.exists():

                attempt += 1

                continue

            break

        manifest = read_json(manifest_path)

        verified = manifest.get("configuration_verified", False)

        # A converged Carreau simulation can be reused even if
        # its post-processing previously failed.

        if solution_available(case_dir, carreau_case, preset, "carreau_run"):

            break

        # A previous solver attempt exists but did not converge.

        if run_dir.exists():

            attempt += 1

            continue

        # Incomplete or unverified configured case.

        if configured.exists() and not verified:

            attempt += 1

            continue

        if verified and not nonempty(configured):

            attempt += 1

            continue

        break

    entry["fluid_attempt"] = attempt

    save_state(state)

    return attempt


# 10. FLUID SENSITIVITY ASSESSMENT

def execute_fluid_study(state, patient, case, preset, study_dir):

    checkpoint(state, patient, "fluid_sensitivity", preset)

    attempt = select_fluid_attempt(
        state, patient, case, preset, study_dir
    )

    check_disk_space()

    report = fluid_study.run_comparison(
        case_name=case,
        preset=preset,
        study_id=study_dir.name,
        attempt=attempt
    )

    if report["status"] != "COMPLETE":
        raise RuntimeError("Fluid sensitivity assessment did not complete")

    report_path = (
        study_dir / "fluid_sensitivity" / preset
        / f"attempt_{attempt:02d}" / "fluid_sensitivity_report.json"
    )

    if not nonempty(report_path):
        raise RuntimeError("Fluid sensitivity report was not saved")

    return report_path


# 11. VERIFY A PREVIOUSLY COMPLETED CASE

def verify_completed_case(state, patient):
    """Check saved outputs before skipping a completed case."""

    entry = state["cases"][patient]

    if entry["status"] != "COMPLETE":
        return False

    case = entry["computational_case"]

    folder = ROOT / "cases" / case

    study_dir = folder / "mesh_independence" / entry["study_id"]

    manifest_path = study_dir / "manifest.json"

    mesh_report_path = study_dir / "mesh_independence_report.json"

    fluid_report_path = Path(entry["fluid_report"])

    if not all(nonempty(path) for path in (
        manifest_path,
        mesh_report_path,
        fluid_report_path,
        study_dir / "metrics.json"
    )):

        return False

    manifest = read_json(manifest_path)

    if manifest["case"] != case:
        return False

    for preset in PRESETS:

        run = manifest["runs"].get(preset, {})

        run_id = run.get("run_id")

        if run.get("status") != "COMPLETE":
            return False

        if not solution_available(folder, case, preset, run_id):
            return False

        run_dir = folder / "solver" / preset / "runs" / run_id

        if not nonempty(run_dir / "metrics.json"):
            return False

        mesh_study.collect_metrics(folder, case, preset, run_id, reuse=True)

    fluid_report = read_json(fluid_report_path)

    if fluid_report.get("status") != "COMPLETE":
        return False

    if fluid_report.get("fluid_models") != fluid_study.load_fluid_models():
        raise RuntimeError("Fluid model parameters changed after case completion")

    carreau_case = fluid_report["carreau_case"]

    preset = fluid_report["mesh_preset"]

    run_id = fluid_report["carreau_run_id"]

    carreau_folder = ROOT / "cases" / carreau_case

    if not solution_available(carreau_folder, carreau_case, preset, run_id):
        return False

    carreau_run_dir = carreau_folder / "solver" / preset / "runs" / run_id

    if not nonempty(carreau_run_dir / "metrics.json"):
        return False

    mesh_study.collect_metrics(
        carreau_folder, carreau_case, preset, run_id, reuse=True
    )

    return True


# 12. PROCESS ONE COMPLETE PATIENT CASE

def process_case(state, patient):

    entry = state["cases"][patient]

    case = CASE_OVERRIDES.get(patient, patient)

    if entry["computational_case"] != case:
        raise RuntimeError("Computational case mapping changed")

    print_header(f"PROCESSING {patient.upper()}")

    print(f"Computational folder: {case}")

    # Check geometry and simulation inputs.

    folder = verify_case_inputs(case)

    signature = input_fingerprint(folder)

    old_signature = entry.get("input_fingerprint")

    if old_signature is not None and old_signature != signature:

        raise RuntimeError(
            "Geometry or simulation configuration changed. "
            "Use a fresh study folder to avoid mixing incompatible results."
        )

    entry["input_fingerprint"] = signature

    save_state(state)

    # Skip a completed case only after verifying its outputs.

    if verify_completed_case(state, patient):

        print(f"\n{patient.upper()} is already complete. Skipping.")

        return

    checkpoint(state, patient, "initialising_mesh_study")

    study_dir, manifest = get_study(state, patient, folder, case)

    # Complete or recover all three Newtonian simulations.

    mesh_report = execute_mesh_study(
        state, patient, folder, case, study_dir, manifest
    )

    # Select mesh resolution.

    checkpoint(state, patient, "mesh_selection")

    preset = select_mesh(mesh_report)

    entry["selected_mesh"] = preset

    entry["mesh_verdict"] = mesh_report["verdict"]

    save_state(state)

    # Complete or recover Carreau simulation.

    fluid_report_path = execute_fluid_study(
        state, patient, case, preset, study_dir
    )

    entry["mesh_report"] = str(study_dir / "mesh_independence_report.json")

    entry["fluid_report"] = str(fluid_report_path)

    # Mark patient case as complete.

    mark_complete(state, patient)


# 13. OVERALL PROGRESS

def print_progress(state):

    print_header("OVERALL WORKFLOW PROGRESS")

    completed = 0

    for patient in CASES:

        entry = state["cases"][patient]

        status = entry["status"]

        stage = entry.get("current_stage")

        preset = entry.get("current_preset")

        if status == "COMPLETE":

            completed += 1

        print(
            f"{patient:10s} | "
            f"{status:12s} | "
            f"{stage or '-':25s} | "
            f"{preset or '-'}"
        )

    print(f"\nCompleted cases: {completed}/{len(CASES)}")

    print(f"Overall progress: {completed / len(CASES) * 100:.1f}%")


# 14. MASTER WORKFLOW

def main():

    start = time.perf_counter()

    state = load_state()

    print_header("UROP AUTOMATED CFD WORKFLOW")

    print_progress(state)

    for patient in CASES:

        state["current_case"] = patient

        state["current_stage"] = "case_preflight"

        state["status"] = "RUNNING"

        state["cases"][patient]["current_stage"] = "case_preflight"

        state["cases"][patient]["current_preset"] = None

        save_state(state)

        try:

            process_case(state, patient)

        except KeyboardInterrupt as error:

            mark_failed(state, patient, error, status="INTERRUPTED")

            print_progress(state)

            return 130

        except Exception as error:

            mark_failed(state, patient, error)

            print_progress(state)

            # Stop immediately. Do not start another patient case.

            raise

    state["status"] = "COMPLETE"

    state["current_case"] = None

    state["current_stage"] = None

    state["completed_at"] = timestamp()

    save_state(state)

    print_progress(state)

    elapsed = int(time.perf_counter() - start)

    hours, remainder = divmod(elapsed, 3600)

    minutes, seconds = divmod(remainder, 60)

    print_header("ALL PATIENT CASES COMPLETED")

    print(f"Execution time: {hours}h {minutes}m {seconds}s")

    return 0


if __name__ == "__main__":

    sys.exit(main())