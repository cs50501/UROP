"""
07_fluid_sensitivity.py

Compare Newtonian and non-Newtonian blood flow.

The Carreau simulation uses the exact saved Newtonian case
to preserve geometry, mesh, boundary conditions and numerics.

Only the viscosity model is modified.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import subprocess
import sys
import yaml

from pathlib import Path
from importlib import import_module

from pipeline.config_loader import load_config


ROOT = Path(__file__).resolve().parents[1]

mesh_study = import_module("pipeline.06_mesh_independency")

METRIC_KEYS = (
    "pressure_drop_pa",
    "mean_wss_pa",
    "max_wss_pa",
    "max_velocity_m_s"
)


# 1. FILE HELPERS

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")


def nonempty(path):
    return path.is_file() and path.stat().st_size > 0


def file_hash(path):
    """Calculate a SHA-256 fingerprint for source verification."""

    digest = hashlib.sha256()

    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def launch_module(module, *args):
    """Execute a pipeline module using the active Python environment."""

    command = [sys.executable, "-m", module, *map(str, args)]

    print("\nCommand:", subprocess.list2cmdline(command), flush=True)

    subprocess.run(command, cwd=str(ROOT), check=True)


# 2. LOAD FLUID MODEL PARAMETERS

def load_fluid_models():
    """Load Newtonian and Carreau material parameters."""

    path = ROOT / "config" / "fluid_models.yaml"

    with path.open(encoding="utf-8") as file:
        models = yaml.safe_load(file)

    required = (
        "zero_shear_viscosity_pa_s",
        "infinite_shear_viscosity_pa_s",
        "time_constant_s",
        "power_law_index"
    )

    for key in required:
        value = float(models["carreau"][key])

        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"Invalid Carreau parameter: {key}")

    params = models["carreau"]

    if params["zero_shear_viscosity_pa_s"] <= params["infinite_shear_viscosity_pa_s"]:
        raise ValueError("Zero-shear viscosity must exceed infinite-shear viscosity")

    if not 0 < params["power_law_index"] < 1:
        raise ValueError("Expected a shear-thinning Carreau model")

    return models


# 3. LOCATE NEWTONIAN BASELINE

def locate_baseline(case_name, preset, study_id=None):
    """Find a verified Newtonian solution from the mesh study."""

    folder = mesh_study.case_folder(case_name)

    study_dir = mesh_study.choose_study(folder, study_id)

    manifest = read_json(study_dir / "manifest.json")

    if manifest["case"] != case_name:
        raise ValueError("Mesh study case mismatch")

    entry = manifest["runs"].get(preset)

    if not entry or entry.get("status") != "COMPLETE":
        raise RuntimeError(f"No completed {preset} Newtonian simulation")

    run_id = entry["run_id"]

    run_dir = mesh_study.verify_solution(folder, case_name, preset, run_id)

    metrics = mesh_study.collect_metrics(folder, case_name, preset, run_id, reuse=True)

    baseline = {
        "case": case_name,
        "preset": preset,
        "study_id": manifest["study_id"],
        "run_id": run_id,
        "case_file": str(run_dir / "solved.cas.h5"),
        "data_file": str(run_dir / "solved.dat.h5"),
        "metrics_file": str(run_dir / "metrics.json"),
        "case_sha256": file_hash(run_dir / "solved.cas.h5")
    }

    print("\nNEWTONIAN BASELINE IDENTIFIED")

    print(f"Case: {case_name}")
    print(f"Mesh: {preset}")
    print(f"Run ID: {run_id}")
    print(f"Cells: {metrics['cells']}")

    return study_dir, baseline, metrics


# 4. CONFIGURE CARREAU VISCOSITY

def configure_carreau(session, config, models):
    """Replace constant blood viscosity with the Carreau model."""

    setup = session.settings.setup

    fluid_config = config["fluid"]

    material_name = fluid_config["name"]

    if material_name not in setup.materials.fluid.get_object_names():
        raise ValueError(f"Blood material not found: {material_name}")

    blood = setup.materials.fluid[material_name]

    # Verify material assignment before making any changes.

    fluid_zones = setup.cell_zone_conditions.fluid.get_object_names()

    if not fluid_zones:
        raise RuntimeError("No fluid zones detected")

    for name in fluid_zones:

        zone = setup.cell_zone_conditions.fluid[name]

        if "material" in zone.child_names:
            assigned = zone.material.get_state()
        else:
            assigned = zone.general.material.get_state()

        if assigned != material_name:
            raise RuntimeError(f"{name}: Unexpected material {assigned}")

    # Confirm that the original model is Newtonian.

    original_model = blood.viscosity.option.get_state()

    if original_model != "constant":
        raise RuntimeError(f"Expected Newtonian baseline, detected {original_model}")

    original_viscosity = float(blood.viscosity.value.get_state())

    expected_viscosity = float(models["newtonian"]["dynamic_viscosity_pa_s"])

    if not math.isclose(original_viscosity, expected_viscosity, rel_tol=1e-6):
        raise RuntimeError("Newtonian viscosity does not match expected baseline")

    if blood.density.option.get_state() != "constant":
        raise RuntimeError("Expected constant blood density")

    density = float(blood.density.value.get_state())

    if not math.isclose(density, float(fluid_config["density_kg_m3"]), rel_tol=1e-6):
        raise RuntimeError("Blood density mismatch")

    print("\n" + "=" * 60)
    print("CONFIGURING CARREAU VISCOSITY")
    print("=" * 60)

    print(f"Material: {material_name}")
    print(f"Density: {density} kg/m3")
    print(f"Original Newtonian viscosity: {original_viscosity} Pa.s")

    # Activate the native Fluent Carreau model.

    print("Available viscosity models:", blood.viscosity.option.allowed_values())

    blood.viscosity.option.set_state("carreau")

    carreau = blood.viscosity.carreau

    params = models["carreau"]

    # Select shear-rate dependence without temperature dependence.
    # Inspect the values available in the installed Fluent version.

    if carreau.option.is_active():

        allowed = carreau.option.allowed_values()

        print("Carreau dependency options:", allowed)

        candidates = []

        for value in allowed:

            normalized = re.sub(r"[^a-z]", "", str(value).lower())

            if "shear" in normalized and "temperature" not in normalized and "temp" not in normalized:
                candidates.append(value)

        if len(candidates) != 1:
            raise RuntimeError(f"Cannot identify shear-rate-only Carreau option: {allowed}")

        carreau.option.set_state(candidates[0])

        if carreau.option.get_state() != candidates[0]:
            raise RuntimeError("Carreau dependency verification failed")

    # Assign model parameters.

    values = {
        "zero_shear_viscosity": float(params["zero_shear_viscosity_pa_s"]),
        "infinite_shear_viscosity": float(params["infinite_shear_viscosity_pa_s"]),
        "time_constant": float(params["time_constant_s"]),
        "power_law_index": float(params["power_law_index"])
    }

    for name, value in values.items():

        getattr(carreau, name).set_state(value)

    # Read back and verify the actual Fluent settings.

    if blood.viscosity.option.get_state() != "carreau":
        raise RuntimeError("Carreau model activation failed")

    verified = {}

    for name, expected in values.items():

        actual = float(getattr(carreau, name).get_state())

        if not math.isclose(actual, expected, rel_tol=1e-6, abs_tol=1e-12):
            raise RuntimeError(f"Carreau parameter verification failed: {name}")

        verified[name] = actual

        print(f"{name}: {actual}")

    print("\nCarreau viscosity successfully configured.")

    return {
        "material": material_name,
        "density_kg_m3": density,
        "original_viscosity_pa_s": original_viscosity,
        "viscosity_model": "carreau",
        "parameters": verified,
        "fluent_state": carreau.get_state()
    }


# 5. PREPARE NON-NEWTONIAN CASE

def prepare_carreau_case(source_file, destination, config, models):
    """Load an existing Newtonian case and modify only its viscosity."""

    import ansys.fluent.core as pyfluent

    destination.parent.mkdir(parents=True, exist_ok=True)

    session = None

    try:

        print("\nLaunching Fluent for Carreau configuration...", flush=True)

        session = pyfluent.launch_fluent(
            product_version=pyfluent.FluentVersion.v241,
            mode="solver",
            precision="double",
            processor_count=int(config["software"]["processor_count"]),
            ui_mode="no_gui_or_graphics",
            cwd=str(destination.parent.resolve())
        )

        print(f"\nReading Newtonian case: {source_file}")

        session.settings.file.read_case(file_name=str(source_file.resolve()))

        verification = configure_carreau(session, config, models)

        print(f"\nWriting Carreau configured case: {destination}")

        session.settings.file.write_case(file_name=str(destination.resolve()))

        if not nonempty(destination):
            raise RuntimeError("Carreau configured case was not saved")

        return verification

    finally:

        if session is not None:
            session.exit()


# 6. COMPARE FLUID MODELS

def compare_results(newtonian, carreau, output_dir):
    """Calculate changes relative to the Newtonian baseline."""

    if newtonian["cells"] != carreau["cells"]:
        raise RuntimeError("Cell counts differ between viscosity models")

    comparison = []

    for key in METRIC_KEYS:

        baseline = newtonian.get(key)
        modified = carreau.get(key)

        if baseline is None or modified is None:

            difference = None
            percent_change = None

        else:

            baseline = float(baseline)
            modified = float(modified)

            if not math.isfinite(baseline) or not math.isfinite(modified):
                raise ValueError(f"Non-finite comparison metric: {key}")

            difference = modified - baseline

            percent_change = (
                difference / abs(baseline) * 100
                if baseline != 0 else None
            )

        comparison.append({
            "metric": key,
            "newtonian": baseline,
            "carreau": modified,
            "difference": difference,
            "percent_change": percent_change
        })

    csv_path = output_dir / "fluid_sensitivity_results.csv"

    with csv_path.open("w", newline="", encoding="utf-8") as file:

        writer = csv.DictWriter(file, fieldnames=list(comparison[0]))

        writer.writeheader()
        writer.writerows(comparison)

    print("\n" + "=" * 70)
    print("NEWTONIAN VS NON-NEWTONIAN RESULTS")
    print("=" * 70)

    for row in comparison:

        percent = row["percent_change"]

        formatted = f"{percent:+.4f}%" if percent is not None else "Unavailable"

        print(f"\n{row['metric']}")

        print(f"  Newtonian: {row['newtonian']}")
        print(f"  Carreau:   {row['carreau']}")
        print(f"  Change:    {formatted}")

    return comparison


# 7. MAIN FLUID SENSITIVITY WORKFLOW

def run_comparison(case_name, preset="medium", study_id=None, attempt=1):
    """Run or recover a complete viscosity sensitivity experiment."""

    if preset not in ("coarse", "medium", "fine"):
        raise ValueError("Invalid mesh preset")

    if attempt < 1:
        raise ValueError("Attempt number must be positive")

    models = load_fluid_models()

    study_dir, baseline, newtonian_metrics = locate_baseline(
        case_name, preset, study_id
    )

    config = load_config(case_name)

    if config["fluid"]["viscosity_model"] != "newtonian":
        raise ValueError("Expected Newtonian source configuration")

    source_file = Path(baseline["case_file"])

    source_summary = read_json(source_file.parent / "run_summary.json")

    max_iterations = int(source_summary["max_iterations_requested"])
    batch_size = int(source_summary["batch_size_requested"])

    # Use a separate computational case to protect Newtonian results.

    stamp = baseline["study_id"].removeprefix("study_")

    carreau_case = f"{case_name}_carreau_{preset}_{stamp}_a{attempt:02d}"

    case_dir = ROOT / "cases" / carreau_case

    output_dir = study_dir / "fluid_sensitivity" / preset / f"attempt_{attempt:02d}"

    output_dir.mkdir(parents=True, exist_ok=True)

    manifest_path = output_dir / "manifest.json"

    configured = case_dir / "solver" / preset / "configured.cas.h5"

    run_id = "carreau_run"

    run_dir = case_dir / "solver" / preset / "runs" / run_id

    # Store a snapshot of the effective configuration.

    config["mesh"]["selected"] = preset

    config["fluid"]["viscosity_model"] = "carreau"

    config["fluid"]["carreau"] = models["carreau"]

    identity = {
        "baseline": baseline,
        "carreau_case": carreau_case,
        "run_id": run_id,
        "fluid_models": models,
        "max_iterations": max_iterations,
        "batch_size": batch_size
    }

    if manifest_path.exists():

        manifest = read_json(manifest_path)

        if manifest["identity"] != identity:
            raise RuntimeError("Existing experiment does not match current inputs")

        print("\nExisting fluid experiment found.")

    else:

        if case_dir.exists():
            raise FileExistsError(case_dir)

        case_dir.mkdir(parents=True)

        with (case_dir / "case.yaml").open("w", encoding="utf-8") as file:
            yaml.safe_dump(config, file, sort_keys=False)

        manifest = {
            "identity": identity,
            "status": "STARTING",
            "configuration_verified": False
        }

        write_json(manifest_path, manifest)

    try:

        # Step 1: Configure the Carreau material.

        if not manifest["configuration_verified"]:

            if configured.exists():
                raise RuntimeError("Unverified configured case exists. Use a new attempt number.")

            print("\n[STEP 1/3] Configuring Carreau case")

            verification = prepare_carreau_case(
                source_file, configured, config, models
            )

            manifest["material_verification"] = verification
            manifest["configuration_verified"] = True
            manifest["status"] = "CONFIGURED"

            write_json(manifest_path, manifest)

        elif not nonempty(configured):

            raise FileNotFoundError(configured)

        else:

            print("\n[STEP 1/3] Reusing verified Carreau configuration")

        # Step 2: Run or reuse the CFD solution.

        if run_dir.exists():

            mesh_study.verify_solution(case_dir, carreau_case, preset, run_id)

            print("\n[STEP 2/3] Reusing converged Carreau simulation")

        else:

            print("\n[STEP 2/3] Running Carreau simulation", flush=True)

            manifest["status"] = "SOLVING"

            write_json(manifest_path, manifest)

            launch_module(
                "pipeline.04_solver_run",
                "--case", carreau_case,
                "--mesh-preset", preset,
                "--run-id", run_id,
                "--max-iterations", max_iterations,
                "--batch-size", batch_size
            )

        # Step 3: Extract and compare results.

        print("\n[STEP 3/3] Post-processing and comparison", flush=True)

        manifest["status"] = "POSTPROCESSING"

        write_json(manifest_path, manifest)

        carreau_metrics = mesh_study.collect_metrics(
            case_dir, carreau_case, preset, run_id, reuse=True
        )

        comparison = compare_results(
            newtonian_metrics, carreau_metrics, output_dir
        )

        report = {
            "case": case_name,
            "mesh_preset": preset,
            "baseline": baseline,
            "carreau_case": carreau_case,
            "carreau_run_id": run_id,
            "fluid_models": models,
            "material_verification": manifest["material_verification"],
            "newtonian_metrics": newtonian_metrics,
            "carreau_metrics": carreau_metrics,
            "comparison": comparison,
            "status": "COMPLETE"
        }

        write_json(output_dir / "fluid_sensitivity_report.json", report)

        manifest["status"] = "COMPLETE"

        manifest.pop("error", None)

        write_json(manifest_path, manifest)

        print(f"\nFluid sensitivity results saved: {output_dir}")

        return report

    except KeyboardInterrupt:

        manifest["status"] = "INTERRUPTED"

        write_json(manifest_path, manifest)

        raise

    except Exception as error:

        manifest["status"] = "FAILED"
        manifest["error"] = repr(error)

        write_json(manifest_path, manifest)

        raise


# 8. COMMAND LINE INTERFACE

def main():

    parser = argparse.ArgumentParser(description="Blood viscosity sensitivity assessment")

    parser.add_argument("--case", required=True)

    parser.add_argument("--preset", choices=["coarse", "medium", "fine"], default="medium")

    parser.add_argument("--study-id")

    parser.add_argument("--attempt", type=int, default=1)

    args = parser.parse_args()

    run_comparison(
        case_name=args.case,
        preset=args.preset,
        study_id=args.study_id,
        attempt=args.attempt
    )


if __name__ == "__main__":
    main()