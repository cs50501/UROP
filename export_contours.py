"""
export_contours.py

Extract saved CFD field data and render haemodynamic contours.

Usage:
    python export_contours.py --case case0004
    python export_contours.py --case case0004 --processors 2
    python export_contours.py
    python export_contours.py --render-only

No remeshing, initialization or solver iterations are performed.
"""

import argparse
import hashlib
import json
import subprocess
import sys

from pathlib import Path

import numpy as np
import pyvista as pv

from PIL import Image, ImageOps

from collect_results import (
    ROOT, OUTPUT, DATA, CASES,
    read_json, write_json, write_csv, pack_results
)


CONTOURS = OUTPUT / "contours"
CACHE = OUTPUT / "cache"

IMAGE_SIZE = (1100, 900)

MODELS = ("Newtonian", "Carreau")

FIELD_LABELS = {
    "pressure": "Static pressure (Pa)",
    "velocity": "Velocity magnitude (m/s)",
    "wss": "Wall shear stress (Pa)",
    "viscosity": "Apparent viscosity (Pa.s)"
}

FIELD_CANDIDATES = {
    "pressure": ("pressure", "static-pressure"),
    "velocity": ("velocity-magnitude",),
    "wss": ("wall-shear", "wall-shear-stress"),
    "viscosity": ("laminar-viscosity", "molecular-viscosity")
}

FIELD_DISPLAY_NAMES = {
    "pressure": ("static pressure",),
    "velocity": ("velocity magnitude",),
    "wss": ("wall shear stress", "wall shear stress magnitude"),
    "viscosity": ("laminar viscosity", "molecular viscosity")
}

COLOUR_MAPS = {
    "pressure": "viridis",
    "velocity": "turbo",
    "wss": "inferno",
    "viscosity": "viridis"
}


# 1. FILE AND CACHE HELPERS

def load_catalog():

    return read_json(DATA / "selected_solutions.json")


def get_solution(case, model):

    matches = [
        item for item in load_catalog()
        if item["case"] == case
        and item["fluid_model"] == model
    ]

    if len(matches) != 1:
        raise RuntimeError(f"Cannot identify solution: {case}, {model}")

    return matches[0]


def cache_folder(case, model):

    return CACHE / case / model.lower()


def source_signature(solution):

    records = []

    for key in ("case_file", "data_file"):

        path = ROOT / solution[key]
        stat = path.stat()

        records.append({
            "path": solution[key],
            "size": stat.st_size,
            "modified": stat.st_mtime_ns
        })

    payload = json.dumps(records, sort_keys=True)

    return hashlib.sha256(payload.encode()).hexdigest()


def cache_valid(case, model):

    folder = cache_folder(case, model)
    metadata_path = folder / "metadata.json"

    required = (
        "wall.vtp",
        "velocity_slice.vtp",
        "metadata.json"
    )

    if not all(
        (folder / name).is_file()
        and (folder / name).stat().st_size > 0
        for name in required
    ):
        return False

    metadata = read_json(metadata_path)

    if metadata.get("source_signature") != source_signature(
        get_solution(case, model)
    ):
        return False

    if model == "Carreau":

        baseline = cache_folder(case, "Newtonian") / "metadata.json"

        if not baseline.is_file():
            return False

        if metadata["plane"] != read_json(baseline)["plane"]:
            return False

    return True


# 2. FLUENT SESSION

def launch_session(folder, processors):

    import ansys.fluent.core as pyfluent

    return pyfluent.launch_fluent(
        product_version=pyfluent.FluentVersion.v241,
        mode="solver",
        precision="double",
        processor_count=processors,
        ui_mode="no_gui_or_graphics",
        cleanup_on_exit=True,
        cwd=str(folder.resolve())
    )


def close_session(session):

    if session is None:
        return

    try:

        session.exit(
            timeout=30,
            timeout_force=True,
            wait=30
        )

    except Exception as error:

        print(f"WARNING: Fluent cleanup: {error}")

        try:
            session.force_exit()

        except Exception as second_error:
            print(f"WARNING: Forced cleanup failed: {second_error}")


def load_solution(session, solution):

    case_file = ROOT / solution["case_file"]
    data_file = ROOT / solution["data_file"]

    print(f"Reading case: {case_file}")
    session.settings.file.read_case(
        file_name=str(case_file.resolve())
    )

    print(f"Reading data: {data_file}")
    session.settings.file.read_data(
        file_name=str(data_file.resolve())
    )


# 3. IDENTIFY AVAILABLE FIELDS

def resolve_fields(session):

    available = session.fields.field_info.get_scalar_fields_info()

    resolved = {}

    for quantity, candidates in FIELD_CANDIDATES.items():

        field = next(
            (name for name in candidates if name in available),
            None
        )

        if field is None:

            for name, info in available.items():

                display_name = info.get(
                    "display_name", ""
                ).strip().lower()

                if display_name in FIELD_DISPLAY_NAMES[quantity]:

                    field = name
                    break

        if field is not None:

            resolved[quantity] = field
            print(f"{quantity}: {field}")

    for required in ("pressure", "velocity", "wss"):

        if required not in resolved:

            raise RuntimeError(
                f"Required field unavailable: {required}\n"
                f"Available fields: {list(available)}"
            )

    return resolved


# 4. EXTRACT SURFACE GEOMETRY

def extract_surface(session, surface):

    from ansys.fluent.core.field_data_interfaces import (
        SurfaceDataType,
        SurfaceFieldDataRequest
    )

    request = SurfaceFieldDataRequest(
        data_types=[
            SurfaceDataType.Vertices,
            SurfaceDataType.FacesConnectivity
        ],
        surfaces=[surface],
        flatten_connectivity=True
    )

    response = session.fields.field_data.get_field_data(request)

    geometry = response[surface]

    vertices = np.asarray(
        geometry.vertices, dtype=float
    ).reshape(-1, 3)

    connectivity = np.asarray(
        geometry.connectivity, dtype=np.int64
    ).reshape(-1)

    if vertices.size == 0 or connectivity.size == 0:
        raise RuntimeError(f"Empty surface: {surface}")

    if not np.all(np.isfinite(vertices)):
        raise RuntimeError(f"Invalid surface vertices: {surface}")

    mesh = pv.PolyData(vertices, connectivity)

    if mesh.n_cells == 0:
        raise RuntimeError(f"No surface cells: {surface}")

    return mesh


# 5. EXTRACT SCALAR FIELD VALUES

def extract_scalar(session, surface, field, node_value=False):

    from ansys.fluent.core.field_data_interfaces import (
        ScalarFieldDataRequest
    )

    request = ScalarFieldDataRequest(
        field_name=field,
        surfaces=[surface],
        node_value=node_value,
        boundary_value=True
    )

    response = session.fields.field_data.get_field_data(request)

    values = np.asarray(
        response[surface], dtype=float
    ).reshape(-1)

    if values.size == 0:
        raise RuntimeError(f"Empty field: {field} on {surface}")

    if not np.all(np.isfinite(values)):
        raise RuntimeError(f"Non-finite field values: {field}")

    return values


def attach_field(session, mesh, surface, field, name, node_value=False):

    values = extract_scalar(
        session, surface, field, node_value=node_value
    )

    expected = mesh.n_points if node_value else mesh.n_cells

    if values.size != expected:

        raise RuntimeError(
            f"{surface}: {field} returned {values.size} values; "
            f"expected {expected}."
        )

    if node_value:

        mesh.point_data[name] = values

    else:

        mesh.cell_data[name] = values

    return mesh


# 6. EXTRACT VESSEL WALLS

def extract_walls(session, solution, fields):

    actual_walls = list(
        session.settings.setup.boundary_conditions
        .wall.get_object_names()
    )

    walls = solution.get("zones", {}).get("walls") or actual_walls

    if not walls:
        raise RuntimeError("No vessel wall zones identified.")

    if set(walls) != set(actual_walls):
        raise RuntimeError("Saved wall zones do not match metrics.json.")

    meshes = []

    for wall in walls:

        print(f"Extracting wall: {wall}")

        mesh = extract_surface(session, wall)

        attach_field(
            session, mesh, wall,
            fields["pressure"], "pressure"
        )

        attach_field(
            session, mesh, wall,
            fields["wss"], "wss"
        )

        meshes.append(mesh)

    combined = meshes[0]

    for mesh in meshes[1:]:

        combined = combined.merge(
            mesh, merge_points=False
        ).extract_surface()

    return combined


# 7. CREATE INTERNAL VELOCITY PLANES

def create_plane(session, axis, coordinate, name):

    planes = session.settings.results.surfaces.plane_surface

    methods = {
        0: ("yz-plane", "x"),
        1: ("zx-plane", "y"),
        2: ("xy-plane", "z")
    }

    method, coordinate_name = methods[axis]

    if name in planes.get_object_names():

        raise RuntimeError(
            f"Post-processing surface already exists: {name}"
        )

    planes.create(name=name)

    plane = planes[name]

    allowed = plane.method.allowed_values()

    if method not in allowed:

        raise RuntimeError(
            f"Plane method {method} unavailable. "
            f"Allowed methods: {allowed}"
        )

    plane.method.set_state(method)

    getattr(plane, coordinate_name).set_state(
        float(coordinate)
    )

    if plane.bounded.is_active():

        plane.bounded.set_state(False)

    return name


def select_velocity_plane(session, wall):

    # Test the central coordinate planes.
    # Select the one exposing the largest internal area.

    points = np.asarray(wall.points)

    centre = (
        points.min(axis=0) + points.max(axis=0)
    ) / 2

    candidates = []

    for axis in range(3):

        name = f"urop-post-plane-{axis}"

        try:

            create_plane(
                session, axis, centre[axis], name
            )

            mesh = extract_surface(session, name)

            if mesh.area <= 0:
                continue

            candidates.append({
                "axis": axis,
                "coordinate_m": float(centre[axis]),
                "name": name,
                "area_m2": float(mesh.area)
            })

            print(
                f"Candidate plane {axis}: "
                f"area={mesh.area:.6e} m2"
            )

        except Exception as error:

            print(f"Plane {axis} unavailable: {error}")

    if not candidates:
        raise RuntimeError("No valid internal velocity planes created.")

    selected = max(
        candidates, key=lambda item: item["area_m2"]
    )

    print(f"Selected velocity plane: {selected}")

    return selected


def extract_velocity_slice(session, wall, fields, model, case):

    if model == "Newtonian":

        plane = select_velocity_plane(session, wall)

    else:

        metadata = read_json(
            cache_folder(case, "Newtonian") / "metadata.json"
        )

        plane = metadata["plane"]

        create_plane(
            session,
            plane["axis"],
            plane["coordinate_m"],
            plane["name"]
        )

    surface = plane["name"]

    mesh = extract_surface(session, surface)

    # Check that the generated plane occupies the intended coordinate.
    coordinates = mesh.points[:, plane["axis"]]

    if not np.allclose(
        coordinates, plane["coordinate_m"],
        rtol=0, atol=1e-6
    ):

        raise RuntimeError("Generated velocity plane position mismatch.")

    attach_field(
        session, mesh, surface,
        fields["velocity"], "velocity"
    )

    # Optional internal apparent-viscosity distribution.
    if model == "Carreau" and "viscosity" in fields:

        try:

            attach_field(
                session, mesh, surface,
                fields["viscosity"], "viscosity"
            )

        except Exception as error:

            print(f"WARNING: Viscosity field unavailable: {error}")

    return mesh, plane


# 8. ADDITIONAL AREA-WEIGHTED WSS STATISTICS

def wss_statistics(wall):

    sized = wall.compute_cell_sizes(
        length=False, area=True, volume=False
    )

    areas = np.asarray(
        sized.cell_data["Area"], dtype=float
    )

    values = np.asarray(
        sized.cell_data["wss"], dtype=float
    )

    valid = (
        np.isfinite(areas)
        & np.isfinite(values)
        & (areas > 0)
    )

    areas = areas[valid]
    values = values[valid]

    if areas.size == 0:
        raise RuntimeError("No valid WSS surface areas.")

    order = np.argsort(values)

    sorted_values = values[order]
    sorted_areas = areas[order]

    cumulative_area = np.cumsum(sorted_areas)

    total_area = cumulative_area[-1]

    def percentile(q):

        index = np.searchsorted(
            cumulative_area, q * total_area
        )

        return float(
            sorted_values[min(index, len(sorted_values) - 1)]
        )

    return {
        "wall_area_m2": float(total_area),
        "area_weighted_mean_wss_pa": float(
            np.average(values, weights=areas)
        ),
        "area_weighted_median_wss_pa": percentile(0.50),
        "area_weighted_p95_wss_pa": percentile(0.95),
        "area_weighted_p99_wss_pa": percentile(0.99),
        "maximum_face_wss_pa": float(values.max())
    }


# 9. EXTRACT AND CACHE ONE SOLUTION

def extract_solution(case, model, processors):

    solution = get_solution(case, model)

    folder = cache_folder(case, model)
    folder.mkdir(parents=True, exist_ok=True)

    metadata_path = folder / "metadata.json"

    # A missing metadata file indicates an incomplete extraction.
    metadata_path.unlink(missing_ok=True)

    session = None

    try:

        print(f"\nExtracting {case}, {model}")

        session = launch_session(folder, processors)

        load_solution(session, solution)

        fields = resolve_fields(session)

        wall = extract_walls(
            session, solution, fields
        )

        velocity_slice, plane = extract_velocity_slice(
            session, wall, fields, model, case
        )

        stats = wss_statistics(wall)

        # Save extracted fields before closing Fluent.
        wall.save(folder / "wall.vtp")

        velocity_slice.save(
            folder / "velocity_slice.vtp"
        )

        metadata = {
            "case": case,
            "model": model,
            "mesh_preset": solution["mesh_preset"],
            "run_id": solution["run_id"],
            "source_signature": source_signature(solution),
            "fields": fields,
            "plane": plane,
            "wss_statistics": stats,
            "viscosity_available":
                "viscosity" in velocity_slice.cell_data
        }

    finally:

        close_session(session)

    # Mark extraction complete only after session cleanup.
    write_json(metadata_path, metadata)

    print(f"Extraction completed: {case}, {model}")


# 10. CAMERA SETTINGS

def make_camera(wall, axis=None):

    points = np.asarray(wall.points)

    minimum = points.min(axis=0)
    maximum = points.max(axis=0)

    centre = (minimum + maximum) / 2

    diagonal = np.linalg.norm(maximum - minimum)

    if diagonal <= 0:
        raise RuntimeError("Invalid geometry dimensions.")

    if axis is None:

        # Find a view approximately normal to the dominant
        # plane of the arterial geometry.
        centred = points - points.mean(axis=0)

        covariance = centred.T @ centred

        _, vectors = np.linalg.eigh(covariance)

        direction = vectors[:, 0]

        # Deterministic direction sign.
        if direction[np.argmax(np.abs(direction))] < 0:
            direction *= -1

    else:

        direction = np.zeros(3)
        direction[axis] = 1

    up = np.array([0.0, 0.0, 1.0])

    if abs(np.dot(direction, up)) > 0.95:

        up = np.array([0.0, 1.0, 0.0])

    position = centre + direction * diagonal * 3

    return {
        "position": position.tolist(),
        "centre": centre.tolist(),
        "up": up.tolist(),
        "parallel_scale": float(diagonal * 0.60)
    }


def apply_camera(plotter, camera):

    plotter.camera_position = [
        camera["position"],
        camera["centre"],
        camera["up"]
    ]

    plotter.enable_parallel_projection()

    plotter.camera.parallel_scale = camera["parallel_scale"]

    plotter.reset_camera_clipping_range()


# 11. SHARED COLOUR RANGES

def shared_range(meshes, field):

    arrays = [
        np.asarray(mesh.cell_data[field], dtype=float)
        for mesh in meshes
    ]

    minimum = min(float(values.min()) for values in arrays)
    maximum = max(float(values.max()) for values in arrays)

    if field in ("velocity", "wss"):

        minimum = 0.0

    if maximum <= minimum:

        maximum = minimum + max(
            abs(minimum) * 1e-6, 1e-12
        )

    return minimum, maximum


# 12. RENDER GEOMETRY AND MESH

def render_geometry(wall, camera, output, show_edges=False):

    plotter = pv.Plotter(
        off_screen=True,
        window_size=IMAGE_SIZE
    )

    try:

        plotter.set_background("white")

        plotter.add_mesh(
            wall,
            color="#CBD5E1",
            show_edges=show_edges,
            edge_color="#334155",
            line_width=0.5,
            smooth_shading=not show_edges
        )

        apply_camera(plotter, camera)

        plotter.show(
            screenshot=str(output),
            auto_close=False
        )

    finally:

        plotter.close()

    print(f"Saved: {output.name}")


# 13. RENDER FIELD CONTOURS

def render_contour(
    mesh, field, camera, colour_range,
    output, title, reference_wall=None
):

    plotter = pv.Plotter(
        off_screen=True,
        window_size=IMAGE_SIZE
    )

    try:

        plotter.set_background("white")

        if reference_wall is not None:

            plotter.add_mesh(
                reference_wall,
                color="#CBD5E1",
                opacity=0.12,
                show_scalar_bar=False
            )

        plotter.add_mesh(
            mesh,
            scalars=field,
            preference="cell",
            cmap=COLOUR_MAPS[field],
            clim=colour_range,
            show_edges=False,
            lighting=False,
            scalar_bar_args={
                "title": FIELD_LABELS[field],
                "color": "black",
                "vertical": True,
                "n_labels": 5,
                "fmt": "%.3g",
                "position_x": 0.83,
                "position_y": 0.18,
                "height": 0.64,
                "width": 0.10,
                "title_font_size": 15,
                "label_font_size": 12,
                "font_family": "times"
            }
        )

        plotter.add_text(
            title,
            position="upper_left",
            font_size=12,
            color="black",
            font="times"
        )

        apply_camera(plotter, camera)

        plotter.show(
            screenshot=str(output),
            auto_close=False
        )

    finally:

        plotter.close()

    print(f"Saved: {output.name}")


# 14. COMBINE PAIRED CONTOURS

def combine_contours(folder):

    fields = ("pressure", "velocity", "wss")

    images = []

    for model in MODELS:

        row = []

        for field in fields:

            path = folder / f"{model.lower()}_{field}.png"

            with Image.open(path) as image:

                row.append(
                    ImageOps.contain(
                        image.convert("RGB"), IMAGE_SIZE
                    )
                )

        images.append(row)

    width, height = IMAGE_SIZE

    canvas = Image.new(
        "RGB", (width * 3, height * 2), "white"
    )

    for row_index, row in enumerate(images):

        for column_index, image in enumerate(row):

            canvas.paste(
                image,
                (column_index * width, row_index * height)
            )

    canvas.save(
        folder / "contour_comparison.png",
        dpi=(300, 300)
    )


# 15. RENDER ONE PATIENT CASE

def render_case(case):

    folder = CONTOURS / case
    folder.mkdir(parents=True, exist_ok=True)

    walls = {}
    slices = {}
    metadata = {}

    for model in MODELS:

        cache = cache_folder(case, model)

        if not cache_valid(case, model):

            raise RuntimeError(
                f"Missing or outdated cache: {case}, {model}"
            )

        walls[model] = pv.read(cache / "wall.vtp")

        slices[model] = pv.read(
            cache / "velocity_slice.vtp"
        )

        metadata[model] = read_json(
            cache / "metadata.json"
        )

    reference_wall = walls["Newtonian"]

    wall_camera = make_camera(reference_wall)

    slice_camera = make_camera(
        reference_wall,
        axis=metadata["Newtonian"]["plane"]["axis"]
    )

    ranges = {
        "pressure": shared_range(
            list(walls.values()), "pressure"
        ),
        "wss": shared_range(
            list(walls.values()), "wss"
        ),
        "velocity": shared_range(
            list(slices.values()), "velocity"
        )
    }

    render_geometry(
        reference_wall, wall_camera,
        folder / "geometry.png"
    )

    render_geometry(
        reference_wall, wall_camera,
        folder / "mesh.png",
        show_edges=True
    )

    for model in MODELS:

        wall = walls[model]
        velocity_slice = slices[model]

        prefix = model.lower()

        title = (
            f"{case.upper()} - {model}"
        )

        render_contour(
            wall, "pressure", wall_camera,
            ranges["pressure"],
            folder / f"{prefix}_pressure.png",
            title
        )

        render_contour(
            wall, "wss", wall_camera,
            ranges["wss"],
            folder / f"{prefix}_wss.png",
            title
        )

        render_contour(
            velocity_slice, "velocity", slice_camera,
            ranges["velocity"],
            folder / f"{prefix}_velocity.png",
            title, reference_wall=reference_wall
        )

        if "viscosity" in velocity_slice.cell_data:

            ranges["viscosity"] = shared_range(
                [velocity_slice], "viscosity"
            )

            render_contour(
                velocity_slice, "viscosity",
                slice_camera, ranges["viscosity"],
                folder / f"{prefix}_viscosity.png",
                title, reference_wall=reference_wall
            )

    combine_contours(folder)

    write_json(folder / "contour_settings.json", {
        "case": case,
        "colour_ranges": ranges,
        "wall_camera": wall_camera,
        "slice_camera": slice_camera,
        "plane": metadata["Newtonian"]["plane"],
        "newtonian_run": metadata["Newtonian"]["run_id"],
        "carreau_run": metadata["Carreau"]["run_id"],
        "note": (
            "Colour scales are shared between Newtonian and Carreau "
            "within each patient case, not across different patients."
        )
    })

    rows = []

    for model in MODELS:

        rows.append({
            "case": case,
            "fluid_model": model,
            "mesh_preset": metadata[model]["mesh_preset"],
            **metadata[model]["wss_statistics"]
        })

    write_json(
        folder / "additional_wss_metrics.json", rows
    )

    print(f"All contours rendered: {case}")


# 16. CONSOLIDATE ADDITIONAL WSS METRICS

def export_additional_metrics():

    rows = []

    for case in CASES:

        path = CONTOURS / case / "additional_wss_metrics.json"

        if path.is_file() and all(
            cache_valid(case, model) for model in MODELS
        ):

            rows.extend(read_json(path))

    if rows:

        write_csv("additional_wss_metrics.csv", rows)


# 17. RUN FLUENT EXTRACTION IN SEPARATE PROCESSES

def run_worker(case, model, processors):

    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--case", case,
        "--model", model,
        "--processors", str(processors)
    ]

    subprocess.run(
        command,
        cwd=str(ROOT),
        check=True
    )


# 18. MAIN CONTROLLER

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--case", choices=CASES)

    parser.add_argument(
        "--processors", type=int, default=2
    )

    parser.add_argument(
        "--render-only", action="store_true"
    )

    parser.add_argument(
        "--overwrite", action="store_true"
    )

    parser.add_argument(
        "--worker", action="store_true"
    )

    parser.add_argument(
        "--model", choices=MODELS
    )

    args = parser.parse_args()

    if args.processors < 1:
        parser.error("--processors must be at least 1")

    if args.worker:

        if not args.case or not args.model:
            parser.error("--worker requires --case and --model")

        extract_solution(
            args.case, args.model, args.processors
        )

        return

    selected_cases = [args.case] if args.case else CASES

    failures = []

    for index, case in enumerate(selected_cases, start=1):

        print("\n" + "=" * 70)
        print(f"CONTOUR EXPORT: {case.upper()}")
        print(f"Case {index}/{len(selected_cases)}")
        print("=" * 70)

        try:

            if not args.render_only:

                for model in MODELS:

                    if cache_valid(case, model) and not args.overwrite:

                        print(f"Reusing cache: {case}, {model}")
                        continue

                    run_worker(
                        case, model, args.processors
                    )

            render_case(case)

        except Exception as error:

            failures.append({
                "case": case,
                "error": str(error)
            })

            print(f"\nFAILED: {case}")
            print(error)

            # Stop rather than launch more Fluent sessions
            # after a possible resource or process failure.
            break

    export_additional_metrics()

    write_json(
        OUTPUT / "contour_export_failures.json",
        failures
    )

    pack_results()

    if failures:

        print("\nCONTOUR EXPORT STOPPED")
        print("Completed caches and images have been preserved.")
        print("Correct the problem and execute the script again.")

        sys.exit(1)

    print("\nALL REQUESTED CONTOURS GENERATED")


if __name__ == "__main__":

    main()