"""
02_meshing.py

Automated coronary artery meshing using Fluent 2024 R1.

Stages:
    import   - Import and inspect CAD geometry.
    surface  - Generate surface mesh and update regions.
    volume   - Generate inflation layers and volume mesh, export mesh and verify boundary names.

The geometry must be a closed fluid volume.

IMPORTANT:
- The supplied mesh sizes are interpreted in metres.
- Fluent meshing dimensions are converted to CAD units.
- This script does not automatically repair geometry.
- Mesh quality and inflation must still be reviewed.
"""


from __future__ import annotations

from pathlib import Path
from datetime import datetime
import argparse
import json
import math
import re
import time
import threading

from pipeline.config_loader import load_config
from pipeline.checkpoints import update_checkpoint


ROOT = Path(__file__).resolve().parents[1]

UNIT_SCALE = {
    "mm": 1000.0,
    "cm": 100.0,
    "m": 1.0
}


# 1. FILE AND CONFIGURATION HELPERS


def run_with_progress(function, description, interval=30):
    """Execute a lengthy operation while reporting elapsed time."""

    start = time.perf_counter()
    finished = threading.Event()

    def heartbeat():
        while not finished.wait(interval):
            elapsed = time.perf_counter() - start
            minutes, seconds = divmod(int(elapsed), 60)

            print(f"\n[RUNNING] {description} | Elapsed: {minutes}m {seconds}s | Waiting for Fluent response", flush=True)

    thread = threading.Thread(target=heartbeat, daemon=True)

    print(f"\n[STARTED] {description}", flush=True)

    thread.start()

    try:
        result = function()

    finally:
        finished.set()
        thread.join()

    elapsed = time.perf_counter() - start

    print(f"\n[COMPLETED] {description} | Duration: {elapsed:.2f} seconds", flush=True)

    return result


def report_progress(completed, total, description):
    """Report the number of completed workflow stages."""

    percent = completed / total * 100

    print(f"\n[WORKFLOW {percent:.1f}%] {description} ({completed}/{total} stages)", flush=True)


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def find_geometry(case_dir):
    """Prefer native SpaceClaim geometry."""
    
    candidates = [
        case_dir / "geometry.scdoc",
        case_dir / "geometry.stp",
        case_dir / "geometry.step"
    ]
    
    geometry = next((p for p in candidates if p.is_file()), None)
    
    if geometry is None:
        raise FileNotFoundError("Expected geometry.scdoc, geometry.stp " "or geometry.step")
    
    return geometry


def positive_float(value, label):
    """Check a numerical input."""
    
    if value is None or isinstance(value, bool):
        raise ValueError(f"{label} is missing")
    
    number = float(value)
    
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{label} must be positive and finite")
    
    return number


def get_mesh_parameters(config, unit):
    """Read the selected mesh preset."""
    
    params = config["mesh"]["parameters"]
    
    # Support the two naming conventions previously used.
    size_m = params.get("element_size_m", params.get("element_size"))
    
    size_m = positive_float(size_m, "mesh element size")
    
    inflation = params.get("inflation", {})
    
    enabled = inflation.get("enabled", False)
    
    scale = UNIT_SCALE[unit]
    
    result = {
        "element_size_m": size_m,
        "element_size_cad": size_m * scale,
        "cad_unit": unit,
        "inflation": {"enabled": enabled}
    }
    
    if enabled:
        if inflation.get("method") != "first_layer_thickness":
            raise ValueError("Only first_layer_thickness is supported")
        
        first_height_m = positive_float(inflation.get("first_layer_height_m"), "first layer height")
        
        layers = int(inflation["layers"])
        
        growth_rate = positive_float(inflation.get("growth_rate", 1.2), "inflation growth rate")
        
        if layers < 1 or growth_rate <= 1:
            raise ValueError("Invalid inflation layers or growth rate")
        
        result["inflation"].update({
            "first_height_m": first_height_m,
            "first_height_cad": first_height_m * scale,
            "layers": layers,
            "requested_growth_rate": growth_rate,
            "transition_ratio": float(inflation.get("transition_ratio", 0.5))
        })
        
        ratio = result["inflation"]["transition_ratio"]
        
        if not 0 < ratio <= 1:
            raise ValueError("Transition ratio must be between 0 and 1")
        
    return result


def get_expected_boundaries(config):
    """Read expected boundaries from case.yaml."""
    
    boundaries = config["boundaries"]
    
    inlets = [item["name"] for item in boundaries.get("inlets", [])]
    
    outlets = [item["name"] for item in boundaries.get("outlets", [])]
    
    walls = boundaries.get("walls", [])
    
    names = inlets + outlets + walls
    
    if not inlets or not outlets or not walls:
        raise ValueError("YAML must specify inlet, outlet and wall zones")
    
    if any(not isinstance(name, str) or not name for name in names):
        raise ValueError("Invalid boundary names in YAML")
    
    if len(names) != len(set(names)):
        raise ValueError("Duplicate boundary names in YAML")
    
    return {
        "inlets": inlets,
        "outlets": outlets,
        "walls": walls
    }


# 2. GEOMETRY INSPECTION

def inspect_geometry_zones(session):
    """
    Print imported geometry zones for diagnostic purposes.
    
    Imported CAD face-zone counts are not necessarily equal to the final solver boundary-zone counts.
    """
    
    print("\n" + "=" * 50)
    print("GEOMETRY ZONE INSPECTION")
    print("=" * 50)
    
    print("Imported zones may not yet be separated into inlet, outlet and wall.")
    
    try:
        session.tui.boundary.manage.list()
    except Exception as error:
        print("Geometry zone listing unavailable:", error)
        
    print("Final boundaries will be checked after volume meshing.")


# 3. IMPORT GEOMETRY

def import_cad(workflow, geometry, unit):
    """Import geometry into the Watertight workflow."""
    
    print("\n" + "=" * 50)
    print("IMPORTING GEOMETRY")
    print("=" * 50)
    
    task = workflow.TaskObject["Import Geometry"]
    
    task.Arguments.set_state({
        "FileName": str(geometry.resolve()),
        "LengthUnit": unit
    })
    
    print(f"Geometry: {geometry}")
    print(f"CAD length unit: {unit}")
    
    task.Execute()
    
    print("Geometry import task completed.")


# 4. SURFACE MESH

def generate_surface_mesh(workflow, params):
    """Generate surface mesh using the selected preset."""
    
    print("\n" + "=" * 50)
    print("GENERATING SURFACE MESH")
    print("=" * 50)
    
    target = params["element_size_cad"]
    
    # Use a smaller minimum size for curvature refinement.
    minimum = target * 0.5
    maximum = target
    
    print(f"Minimum surface size: {minimum:.6f} {params['cad_unit']}")
    
    print(f"Maximum surface size: {maximum:.6f} {params['cad_unit']}")
    
    # Complete local sizing task using its defaults.
    workflow.TaskObject["Add Local Sizing"].Execute()
    
    task = workflow.TaskObject["Generate the Surface Mesh"]
    
    task.Arguments.set_state({
        "CFDSurfaceMeshControls": {
            "MinSize": minimum,
            "MaxSize": maximum
        }
    })
    
    task.Execute()
    
    print("Surface mesh task completed.")


# 5. GEOMETRY DESCRIPTION AND REGIONS

def describe_geometry(workflow):
    """
    Describe a closed coronary fluid volume.
    
    No automatic capping or geometry repair is performed.
    """
    
    print("\n" + "=" * 50)
    print("DESCRIBING FLUID GEOMETRY")
    print("=" * 50)
    
    task = workflow.TaskObject["Describe Geometry"]
    
    task.UpdateChildTasks(SetupTypeChanged=False)
    
    task.Arguments.set_state({
        "SetupType":
            "The geometry consists of only fluid "
            "regions with no voids",
        "CappingRequired": "No",
        "InvokeShareTopology": "No"
    })
    
    task.UpdateChildTasks(SetupTypeChanged=True)
    
    task.Execute()
    
    print("\nUpdating boundaries...")

    workflow.TaskObject["Update Boundaries"].Execute()
    
    print("Updating fluid regions...")
    
    workflow.TaskObject["Update Regions"].Execute()
    
    print("Geometry and region tasks completed.")


# 6. BOUNDARY LAYERS

def add_boundary_layers(workflow, params):
    """Configure prism inflation on wall boundaries."""
    
    inflation = params["inflation"]
    
    if not inflation["enabled"]:
        print("\nInflation disabled in YAML.")
        return
    
    print("\n" + "=" * 50)
    print("CONFIGURING BOUNDARY LAYERS")
    print("=" * 50)
    
    layers = inflation["layers"]
    height = inflation["first_height_cad"]
    transition = inflation["transition_ratio"]
    
    print(f"Maximum layers: {layers}")
    print(f"First layer height: {height:.6f} {params['cad_unit']}")
    
    print(f"Transition ratio: {transition}")
    
    # The last-ratio method controls first-layer height
    # and transition ratio. It does not independently
    # guarantee the YAML growth rate of 1.2.
    print("NOTE: Requested growth rate =", inflation["requested_growth_rate"])
    
    print("Using last-ratio inflation. Verify actual layer growth and continuity in Fluent.")
    
    task = workflow.TaskObject["Add Boundary Layers"]

    print("\nOriginal boundary-layer arguments:")
    print(task.Arguments.get_state())

    task.Arguments.update_dict({
        "OffsetMethodType": "last-ratio",
        "NumberOfLayers": layers,
        "FirstHeight": height,
        "TransitionRatio": transition,
        "FaceScope": {
            "RegionsType": "fluid-regions",
            "GrowOn": "only-walls"
        }
    })

    print("\nUpdated boundary-layer arguments:")
    print(task.Arguments.get_state())

    task.AddChildAndUpdate()

    print("\nFinal boundary-layer arguments:")
    print(task.Arguments.get_state())

    print("Boundary-layer task completed.")


# 7. VOLUME MESH

# 7. VOLUME MESH

def generate_volume_mesh(workflow):
    """Generate a polyhedral volume mesh."""

    print("\n" + "=" * 50)
    print("GENERATING VOLUME MESH")
    print("=" * 50)

    task = workflow.TaskObject["Generate the Volume Mesh"]

    task.Arguments.update_dict({"VolumeFill": "polyhedra"})

    print("\nVolume mesh arguments:")
    print(task.Arguments.get_state())

    run_with_progress(task.Execute, "Volume mesh generation")

    print("Volume mesh generation task completed.")


# 8. VERIFY SOLVER BOUNDARIES

# 8. VERIFY SOLVER BOUNDARIES

def verify_solver_zones(solver, expected):
    """Verify the actual mesh boundary names and types."""

    print("\n" + "=" * 50)
    print("VERIFYING FINAL BOUNDARY ZONES")
    print("=" * 50)

    bc = solver.settings.setup.boundary_conditions

    groups = [
        "velocity_inlet",
        "mass_flow_inlet",
        "pressure_inlet",
        "pressure_outlet",
        "outflow",
        "wall",
        "symmetry"
    ]

    detected = {}

    for group_name in groups:
        group = getattr(bc, group_name, None)

        if group is None:
            continue

        for name in group.get_object_names():
            detected[name] = group_name
            print(f"{name}: {group_name}")

    fluids = list(solver.settings.setup.cell_zone_conditions.fluid.get_object_names())

    print("\nFluid regions:", fluids)

    if not fluids:
        raise ValueError("No fluid volume region detected")

    if len(fluids) != 1:
        raise ValueError(f"Expected one connected fluid region, detected {len(fluids)}: {fluids}")

    # Identify detected boundary groups.

    valid_inlets = {"velocity_inlet", "mass_flow_inlet", "pressure_inlet"}
    valid_outlets = {"pressure_outlet", "outflow"}

    actual_inlets = {name for name, kind in detected.items() if kind in valid_inlets}
    actual_outlets = {name for name, kind in detected.items() if kind in valid_outlets}
    actual_walls = {name for name, kind in detected.items() if kind == "wall"}

    expected_inlets = set(expected["inlets"])
    expected_outlets = set(expected["outlets"])
    expected_walls = set(expected["walls"])

    # Verify that configured and detected boundaries match.

    comparisons = {
        "inlets": (expected_inlets, actual_inlets),
        "outlets": (expected_outlets, actual_outlets),
        "walls": (expected_walls, actual_walls)
    }

    for name, (configured, actual) in comparisons.items():
        missing = configured - actual
        unexpected = actual - configured

        if missing or unexpected:
            raise ValueError(f"{name}: Missing={sorted(missing)}, Unexpected={sorted(unexpected)}")

        print(f"{name}: verified")

    # Reject additional unsupported boundary zones.

    expected_names = expected_inlets | expected_outlets | expected_walls

    unexpected_zones = set(detected) - expected_names

    if unexpected_zones:
        raise ValueError(f"Unexpected boundary zones: {sorted(unexpected_zones)}")

    print("\nRequired boundary zones verified.")

    return {
        "boundaries": detected,
        "fluid_zones": fluids
    }


# 9. INSPECT MESH QUALITY

def inspect_mesh_quality(solver):
    """Perform solver-side mesh consistency and quality checks."""

    print("\n" + "=" * 50)
    print("MESH QUALITY INSPECTION")
    print("=" * 50)

    print("\nChecking mesh consistency...")
    solver.settings.mesh.check()

    print("\nChecking mesh quality...")
    solver.settings.mesh.quality()

    print("\nReview minimum cell volume, orthogonal quality and mesh diagnostics.")


# 10. MAIN MESHING WORKFLOW

def run_meshing(case_name, preset_override=None, stage="import", unit="mm", overwrite=False, dry_run=False):
    """Run one stage of the meshing pipeline."""

    start_time = time.perf_counter()

    if not re.fullmatch(r"[A-Za-z0-9_-]+", case_name):
        raise ValueError("Invalid case name")

    if stage not in ("import", "surface", "volume"):
        raise ValueError(f"Invalid meshing stage: {stage}")

    case_dir = ROOT / "cases" / case_name

    if not case_dir.is_dir():
        raise FileNotFoundError(case_dir)

    config = load_config(case_name)

    if preset_override is not None:
        config["mesh"]["selected"] = preset_override

        presets_path = ROOT / "config" / "mesh_presets.yaml"

        import yaml

        with presets_path.open(encoding="utf-8") as file:
            presets = yaml.safe_load(file)["presets"]

        if preset_override not in presets:
            raise ValueError(f"Unknown mesh preset: {preset_override}")

        config["mesh"]["parameters"] = presets[preset_override]

    preset = config["mesh"]["selected"]

    geometry = find_geometry(case_dir)
    params = get_mesh_parameters(config, unit)

    expected = None

    if stage == "volume":
        expected = get_expected_boundaries(config)

    output_dir = case_dir / "meshes"
    output_dir.mkdir(parents=True, exist_ok=True)

    output_file = output_dir / f"{preset}.msh"

    if stage == "volume" and output_file.exists() and not overwrite:
        raise FileExistsError(f"Mesh already exists: {output_file}\nUse another preset or --overwrite.")

    print("\n" + "=" * 60)
    print("UROP AUTOMATIC MESH GENERATION")
    print("=" * 60)

    print(f"Case: {case_name}")
    print(f"Preset: {preset}")
    print(f"Stage: {stage}")
    print(f"Geometry: {geometry}")
    print(f"CAD units: {unit}")
    print(f"Target size: {params['element_size_cad']:.6f} {unit}")
    print(f"Expected boundaries: {expected}")

    if dry_run:
        print("\nDRY RUN: Fluent was not launched.")
        return

    run_id = f"{preset}_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    run_dir = case_dir / "meshing_runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)

    report_path = run_dir / "meshing_report.json"

    # Determine the number of stages required.

    total_steps = {
        "import": 1,
        "surface": 3,
        "volume": 9
    }[stage]

    completed_steps = 0
    step_start_time = None

    report = {
        "case": case_name,
        "preset": preset,
        "stage": stage,
        "geometry": str(geometry),
        "parameters": params,
        "expected_boundaries": expected,
        "output_file": None,
        "status": "RUNNING",
        "current_step": "launching_fluent",
        "last_completed_step": None,
        "completed_steps": 0,
        "total_steps": total_steps,
        "workflow_progress_percent": 0.0,
        "elapsed_seconds": 0.0,
        "stage_durations_seconds": {},
        "quality_verified": False
    }

    write_json(report_path, report)

    # Progress tracking helpers

    def start_step(step_name, description):
        """Record the beginning of a workflow stage."""

        nonlocal step_start_time

        step_start_time = time.perf_counter()

        report["current_step"] = step_name
        report["elapsed_seconds"] = round(time.perf_counter() - start_time, 2)

        write_json(report_path, report)

        print(f"\n[STAGE {completed_steps + 1}/{total_steps}] {description}", flush=True)

    def complete_step(step_name, description):
        """Record the completion and execution time of a workflow stage."""

        nonlocal completed_steps

        completed_steps += 1

        duration = time.perf_counter() - step_start_time
        elapsed = time.perf_counter() - start_time

        report["current_step"] = None
        report["last_completed_step"] = step_name
        report["completed_steps"] = completed_steps
        report["workflow_progress_percent"] = round(completed_steps / total_steps * 100, 2)
        report["elapsed_seconds"] = round(elapsed, 2)
        report["stage_durations_seconds"][step_name] = round(duration, 2)

        write_json(report_path, report)

        report_progress(completed_steps, total_steps, description)

        minutes, seconds = divmod(int(elapsed), 60)

        print(f"Stage duration: {duration:.2f} seconds")
        print(f"Total elapsed time: {minutes}m {seconds}s", flush=True)

    # Launch Fluent Meshing

    session = None

    try:
        import ansys.fluent.core as pyfluent

        update_checkpoint(case_dir, "meshing", "RUNNING", f"{preset}: {stage} meshing started")

        print("\nLaunching Fluent Meshing...")

        session = pyfluent.launch_fluent(
            product_version=pyfluent.FluentVersion.v241,
            mode="meshing",
            precision="double",
            processor_count=int(config["software"]["processor_count"]),
            ui_mode="no_gui_or_graphics",
            cwd=str(run_dir.resolve())
        )

        print("Fluent version:", session.get_fluent_version())

        workflow = session.workflow

        workflow.InitializeWorkflow(WorkflowType="Watertight Geometry")

        # 1. Import geometry

        start_step("import", "Importing CAD geometry")

        import_cad(workflow, geometry, unit)

        if stage == "import":
            inspect_geometry_zones(session)

        complete_step("import", "Geometry imported")

        if stage == "import":
            report["status"] = "IMPORTED"
            write_json(report_path, report)

            update_checkpoint(case_dir, "meshing", "IMPORTED", "Geometry imported for inspection")

            return

        # 2. Generate surface mesh

        start_step("surface_mesh", "Generating surface mesh")

        generate_surface_mesh(workflow, params)

        complete_step("surface_mesh", "Surface mesh generated")

        # 3. Describe geometry and update regions

        start_step("regions", "Updating boundaries and fluid regions")

        describe_geometry(workflow)

        print("\nBoundary zones before inflation:")
        session.tui.boundary.manage.list()

        complete_step("regions", "Boundaries and fluid regions updated")

        if stage == "surface":
            report["status"] = "SURFACE_MESHED_NEEDS_REVIEW"

            write_json(report_path, report)

            update_checkpoint(case_dir, "meshing", "SURFACE_MESHED_NEEDS_REVIEW", "Review surface mesh and boundary labels")

            return

        # 4. Configure inflation layers

        start_step("inflation", "Configuring boundary layers")

        add_boundary_layers(workflow, params)

        complete_step("inflation", "Boundary-layer configuration completed")

        # 5. Generate volume mesh

        start_step("volume_mesh", "Generating volume mesh")

        generate_volume_mesh(workflow)

        print("\nFinal boundary zones:")
        session.tui.boundary.manage.list()

        complete_step("volume_mesh", "Volume mesh generated")

        # 6. Mesh consistency check

        start_step("mesh_check", "Checking volume mesh consistency")

        session.tui.mesh.check_mesh()

        print("Fluent mesh check executed. Review its diagnostic output.")

        complete_step("mesh_check", "Mesh consistency check completed")

        # 7. Export candidate mesh

        start_step("mesh_written", "Exporting candidate mesh")

        candidate = run_dir / f"{preset}_candidate.msh"

        # Explicitly select legacy mesh format.
        session.tui.file.cff_files("no")

        run_with_progress(
            lambda: session.tui.file.write_mesh(str(candidate.resolve())),
            "Exporting candidate mesh"
        )

        if not candidate.is_file() or candidate.stat().st_size == 0:
            print("\nFiles currently in run directory:")

            for path in run_dir.iterdir():
                print(path.name)

            raise RuntimeError(f"Fluent did not write the expected candidate mesh: {candidate}")

        if not candidate.is_file() or candidate.stat().st_size == 0:
            raise RuntimeError("Fluent did not write the candidate mesh")

        complete_step("mesh_written", "Candidate mesh exported")

        # 8. Switch to solver and verify mesh

        start_step("mesh_quality_inspected", "Verifying boundary zones and inspecting mesh quality")

        print("\nSwitching to Fluent Solver...")

        solver = session.switch_to_solver()
        session = solver

        verification = verify_solver_zones(solver, expected)

        report["verification"] = verification

        inspect_mesh_quality(solver)

        complete_step("mesh_quality_inspected", "Boundary verification and mesh quality inspection completed")

        # 9. Publish final mesh

        start_step("mesh_published", "Publishing final computational mesh")

        if output_file.exists() and not overwrite:
            raise FileExistsError(output_file)

        candidate.replace(output_file)

        report["output_file"] = str(output_file)

        complete_step("mesh_published", "Final mesh published")

        # Record final status

        report["status"] = "MESH_GENERATED_NEEDS_QUALITY_REVIEW"
        report["elapsed_seconds"] = round(time.perf_counter() - start_time, 2)

        write_json(report_path, report)

        update_checkpoint(case_dir, "meshing", "MESH_GENERATED_NEEDS_QUALITY_REVIEW", f"Mesh generated: {output_file}")

        # Print final summary

        print("\n" + "=" * 60)
        print("MESH GENERATION COMPLETED")
        print("=" * 60)

        print(f"Case: {case_name}")
        print(f"Mesh preset: {preset}")
        print(f"Saved mesh: {output_file}")
        print(f"Report: {report_path}")

        print("\nStage execution times:")

        for name, duration in report["stage_durations_seconds"].items():
            print(f"  {name}: {duration:.2f} seconds")

        minutes, seconds = divmod(int(report["elapsed_seconds"]), 60)

        print(f"\nTotal meshing time: {minutes}m {seconds}s")
        print("Boundary names verified. Mesh quality and inflation need review.")

    except KeyboardInterrupt:
        report["status"] = "INTERRUPTED"
        report["elapsed_seconds"] = round(time.perf_counter() - start_time, 2)
        report["error"] = "Meshing interrupted by user"

        write_json(report_path, report)

        update_checkpoint(case_dir, "meshing", "INTERRUPTED", f"{preset}: Meshing interrupted by user")

        print("\nMeshing interrupted by user.")
        print(f"Last completed step: {report['last_completed_step']}")
        print(f"Interrupted step: {report['current_step']}")
        print(f"Report saved: {report_path}")

        raise

    except Exception as error:
        report["status"] = "FAILED"
        report["error"] = repr(error)
        report["elapsed_seconds"] = round(time.perf_counter() - start_time, 2)

        write_json(report_path, report)

        update_checkpoint(case_dir, "meshing", "FAILED", f"{preset}: {error}")

        print(f"\nFailed step: {report['current_step']}")
        print(f"Last completed step: {report['last_completed_step']}")
        print(f"Report saved: {report_path}")

        raise

    finally:
        if session is not None:
            session.exit()


# 10. COMMAND LINE INTERFACE

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate coronary meshes in Fluent")
    
    parser.add_argument("--case", required=True)
    
    parser.add_argument("--preset", choices=["coarse", "medium", "fine"])
    
    parser.add_argument("--stage", choices=["import", "surface", "volume"], default="import")
    
    parser.add_argument("--unit", choices=["mm", "cm", "m"], default="mm", help="CAD length unit")
    
    parser.add_argument("--overwrite", action="store_true")
    
    parser.add_argument("--dry-run", action="store_true")
    
    args = parser.parse_args()
    
    run_meshing(case_name=args.case, preset_override=args.preset, stage=args.stage, unit=args.unit, overwrite=args.overwrite, dry_run=args.dry_run)