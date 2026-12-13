from pathlib import Path
from importlib import import_module

import ansys.fluent.core as pyfluent

from pipeline.config_loader import load_config
from pipeline.checkpoints import update_checkpoint

meshing = import_module("pipeline.02_meshing")

ROOT = Path(__file__).resolve().parent

case_name = "case0017"
case_dir = ROOT / "cases" / case_name

run_dir = case_dir / "meshing_runs" / "medium_20261213_082246_141893"

source = run_dir / "medium_candidate.msh.h5"
candidate = run_dir / "medium_recovered.msh"
destination = case_dir / "meshes" / "medium.msh"

config = load_config(case_name)
expected = meshing.get_expected_boundaries(config)

if not source.is_file():
    raise FileNotFoundError(source)

if candidate.exists():
    raise FileExistsError(candidate)

if destination.exists():
    raise FileExistsError(destination)

destination.parent.mkdir(parents=True, exist_ok=True)

session = pyfluent.launch_fluent(
    product_version=pyfluent.FluentVersion.v241,
    mode="meshing",
    precision="double",
    processor_count=4,
    ui_mode="no_gui_or_graphics",
    cwd=str(run_dir.resolve())
)

try:
    print("\nReading existing volume mesh...")

    session.tui.file.read_mesh(str(source.resolve()))

    print("\nConverting to legacy mesh format...")

    session.tui.file.cff_files("no")
    session.tui.file.write_mesh(str(candidate.resolve()))

    if not candidate.is_file() or candidate.stat().st_size == 0:
        raise RuntimeError("Legacy mesh export failed")

    print("\nSwitching to solver for verification...")

    session = session.switch_to_solver()

    verification = meshing.verify_solver_zones(session, expected)

    meshing.inspect_mesh_quality(session)

    print("\nPublishing recovered mesh...")

    if destination.exists():
        raise FileExistsError(destination)

    candidate.replace(destination)

    update_checkpoint(case_dir, "meshing", "MESH_GENERATED_NEEDS_QUALITY_REVIEW", f"Recovered mesh: {destination}")

    print(f"\nMesh recovered successfully: {destination}")

    print("Review mesh quality and inflation before simulation.")

finally:
    session.exit()