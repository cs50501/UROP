"""
05_postprocess.py

Extract numerical results from a completed ANSYS Fluent simulation.

Workflow:
1. Validate simulation files and convergence status.
2. Launch Fluent Solver.
3. Load the solved case and solution data.
4. Identify boundary and fluid zones.
5. Extract mesh statistics and haemodynamic quantities.
6. Export results to JSON and CSV.

No additional solver iterations or initialization are performed.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re

from pathlib import Path
from pipeline.config_loader import load_config

ROOT = Path(__file__).resolve().parents[1]


# 1. VALIDATE INPUTS

def validate_inputs(case_name, mesh_preset, run_id):
    """Locate the saved simulation files and verify convergence."""

    for value in (case_name, mesh_preset, run_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError(f"Invalid case, mesh or run name: {value}")

    run_dir = ROOT / "cases" / case_name / "solver" / mesh_preset / "runs" / run_id

    case_file = run_dir / "solved.cas.h5"
    data_file = run_dir / "solved.dat.h5"
    summary_file = run_dir / "run_summary.json"

    for file in (case_file, data_file, summary_file):
        if not file.is_file() or file.stat().st_size == 0:
            raise FileNotFoundError(f"Missing or empty file: {file}")

    summary = json.loads(summary_file.read_text(encoding="utf-8"))

    expected = {
        "case": case_name,
        "mesh_preset": mesh_preset,
        "run_id": run_id
    }

    for key, value in expected.items():
        if summary.get(key) != value:
            raise ValueError(f"Run summary mismatch: {key}")

    if summary.get("status") != "CONVERGED_BY_CHECKS" or not summary.get("convergence_verified"):
        raise RuntimeError("Simulation has not passed the automated convergence checks")

    print("\nInput validation completed.")
    print(f"Case: {case_name}")
    print(f"Mesh preset: {mesh_preset}")
    print(f"Run ID: {run_id}")

    return run_dir, case_file, data_file, summary


# 2. LOAD SIMULATION RESULTS

def load_solution(session, case_file, data_file):
    """Load the saved Fluent case and solution data."""

    print("\n" + "=" * 50)
    print("LOADING SIMULATION RESULTS")
    print("=" * 50)

    print(f"Case file: {case_file}")
    session.settings.file.read_case(file_name=str(case_file.resolve()))

    print(f"Data file: {data_file}")
    session.settings.file.read_data(file_name=str(data_file.resolve()))

    print("\nSaved simulation loaded successfully.")


# 3. IDENTIFY BOUNDARY AND FLUID ZONES

def inspect_zones(session, config):
    """Identify and validate the boundary and fluid zones."""

    print("\n" + "=" * 50)
    print("IDENTIFYING BOUNDARY ZONES")
    print("=" * 50)

    setup = session.settings.setup
    bc = setup.boundary_conditions
    boundaries = config["boundaries"]

    inlets = [item["name"] for item in boundaries["inlets"]]
    outlets = [item["name"] for item in boundaries["outlets"]]
    walls = list(boundaries["walls"])

    fluid = list(setup.cell_zone_conditions.fluid.get_object_names())

    detected_inlets = list(bc.mass_flow_inlet.get_object_names())
    detected_outlets = list(bc.pressure_outlet.get_object_names())
    detected_walls = list(bc.wall.get_object_names())

    groups = {
        "inlets": (inlets, detected_inlets),
        "outlets": (outlets, detected_outlets),
        "walls": (walls, detected_walls)
    }

    for name, (expected, actual) in groups.items():
        if not expected or set(expected) != set(actual):
            raise ValueError(f"{name}: Expected {expected}, detected {actual}")

    if not fluid:
        raise ValueError("No fluid cell zones detected")

    zones = {
        "inlets": inlets,
        "outlets": outlets,
        "walls": walls,
        "fluid": fluid
    }

    for name, values in zones.items():
        print(f"{name}: {values}")

    return zones


# 4. NUMERICAL VALIDATION

def finite_number(value, name):
    """Verify that an extracted quantity is a finite number."""

    result = float(value)

    if not math.isfinite(result):
        raise ValueError(f"Invalid numerical result for {name}: {value}")

    return result


# 5. EXTRACT SIMULATION METRICS

def extract_metrics(session, zones):
    """Extract mesh statistics and haemodynamic quantities."""

    print("\n" + "=" * 50)
    print("EXTRACTING SIMULATION METRICS")
    print("=" * 50)

    reduction = session.fields.reduction
    inlets = zones["inlets"]
    outlets = zones["outlets"]
    walls = zones["walls"]
    # Use Fluent cell zone objects instead of string names.
    fluid_zones = session.settings.setup.cell_zone_conditions.fluid

    fluid = [fluid_zones[name] for name in zones["fluid"]]

    # 5.1 Cell count

    cells = finite_number(reduction.count(locations=fluid), "cells")

    if cells <= 0 or not cells.is_integer():
        raise ValueError(f"Invalid cell count: {cells}")

    cells = int(cells)

    print(f"\nTotal fluid cells: {cells}")

    # 5.2 Pressure results

    inlet_pressure = reduction.area_average(expression="StaticPressure", locations=inlets)
    outlet_pressure = reduction.area_average(expression="StaticPressure", locations=outlets)

    inlet_pressure = finite_number(inlet_pressure, "inlet pressure")
    outlet_pressure = finite_number(outlet_pressure, "outlet pressure")

    pressure_drop = inlet_pressure - outlet_pressure

    print(f"\nMean inlet static pressure: {inlet_pressure:.6f} Pa")
    print(f"Mean outlet static pressure: {outlet_pressure:.6f} Pa")
    print(f"Pressure drop: {pressure_drop:.6f} Pa")

    # 5.3 Mean wall shear stress

    mean_wss = reduction.area_average(expression="WallShearStress", locations=walls)
    mean_wss = finite_number(mean_wss, "mean WSS")

    if mean_wss < 0:
        raise ValueError("Wall shear stress magnitude cannot be negative")

    print(f"\nMean wall shear stress: {mean_wss:.6f} Pa")

    metrics = {
        "cells": cells,
        "inlet_pressure_pa": inlet_pressure,
        "outlet_pressure_pa": outlet_pressure,
        "pressure_drop_pa": pressure_drop,
        "mean_wss_pa": mean_wss
    }

    # 5.4 Additional metrics

    optional_metrics = {
        "max_wss_pa": (reduction.maximum, "WallShearStress", walls),
        "max_velocity_m_s": (reduction.maximum, "VelocityMagnitude", fluid),
        "min_orthogonal_quality": (reduction.minimum, "OrthogonalQuality", fluid),
        "max_cell_equiangle_skew": (reduction.maximum, "CellEquiangleSkew", fluid)
    }

    warnings = {}

    for name, (method, expression, locations) in optional_metrics.items():
        try:
            value = method(expression=expression, locations=locations)
            metrics[name] = finite_number(value, name)
            print(f"{name}: {metrics[name]:.6f}")

        except Exception as error:
            metrics[name] = None
            warnings[name] = str(error)
            print(f"WARNING: Unable to extract {name}: {error}")

    if pressure_drop <= 0 or mean_wss <= 0:
        print("WARNING: Non-positive pressure drop or mean WSS; inspect before mesh comparison.")

    return metrics, warnings


# 6. EXPORT RESULTS

def export_results(run_dir, metrics, warnings, summary, zones):
    """Export the extracted results to JSON and CSV."""

    print("\n" + "=" * 50)
    print("EXPORTING POST-PROCESSING RESULTS")
    print("=" * 50)

    latest_check = summary["latest_convergence_check"]

    residuals = latest_check["residuals"]
    mass_balance = latest_check["mass_balance"]

    results = {
        "case": summary["case"],
        "mesh_preset": summary["mesh_preset"],
        "run_id": summary["run_id"],
        "solver_status": summary["status"],
        "iterations_completed": residuals["iteration"],
        "mass_imbalance_percent": mass_balance["imbalance_percent"],
        **metrics
    }

    for name, value in residuals["values"].items():
        results[f"residual_{name}"] = value

    json_results = {
        **results,
        "boundary_mass_flows_kg_s": mass_balance["flows_kg_s"],
        "zones": zones,
        "definitions": {
            "cells": "Total number of fluid cells",
            "pressure_drop_pa": "Area-weighted inlet static pressure minus area-weighted outlet static pressure",
            "mean_wss_pa": "Area-weighted mean wall shear stress magnitude",
            "max_velocity_m_s": "Maximum velocity magnitude in the fluid domain",
            "max_cell_equiangle_skew": "Maximum cell equiangle skew in the fluid domain"
        },
        "warnings": warnings
    }

    json_path = run_dir / "metrics.json"
    csv_path = run_dir / "results.csv"

    # Export JSON

    json_path.write_text(json.dumps(json_results, indent=2, allow_nan=False), encoding="utf-8")

    # Export CSV

    with csv_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(results.keys()))
        writer.writeheader()
        writer.writerow(results)

    print(f"\nJSON results saved: {json_path}")
    print(f"CSV results saved: {csv_path}")

    return json_results


# 7. MAIN POST-PROCESSING WORKFLOW

def postprocess(case_name, run_id, mesh_override=None):
    """Execute the complete post-processing workflow."""

    if not re.fullmatch(r"[A-Za-z0-9_-]+", case_name):
        raise ValueError("Invalid case name")

    config = load_config(case_name)

    mesh_preset = mesh_override or config["mesh"]["selected"]

    if config["software"]["fluent_version"] != "24.1":
        raise ValueError("This module currently targets Fluent 2024 R1")

    run_dir, case_file, data_file, summary = validate_inputs(case_name, mesh_preset, run_id)

    import ansys.fluent.core as pyfluent

    session = None

    try:
        print("\nLaunching Fluent for post-processing...")

        session = pyfluent.launch_fluent(
            product_version=pyfluent.FluentVersion.v241,
            mode="solver",
            precision="double",
            processor_count=int(config["software"]["processor_count"]),
            ui_mode="no_gui_or_graphics",
            cwd=str(run_dir.resolve())
        )

        print(f"Fluent version: {session.get_fluent_version()}")

        load_solution(session, case_file, data_file)

        zones = inspect_zones(session, config)

        metrics, warnings = extract_metrics(session, zones)

        results = export_results(run_dir, metrics, warnings, summary, zones)

        print("\n" + "=" * 50)
        print("POST-PROCESSING COMPLETED")
        print("=" * 50)

        return results

    finally:
        if session is not None:
            session.exit()


# 8. COMMAND LINE INTERFACE

if __name__ == "__main__":

    parser = argparse.ArgumentParser(description="Post-process a saved Fluent simulation")

    parser.add_argument("--case", required=True, help="Case name, e.g. case0004")
    parser.add_argument("--run-id", required=True, help="Existing simulation run ID")
    parser.add_argument("--mesh-preset", choices=["coarse", "medium", "fine"])

    args = parser.parse_args()

    postprocess(case_name=args.case, run_id=args.run_id, mesh_override=args.mesh_preset)