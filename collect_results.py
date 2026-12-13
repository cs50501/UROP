"""
collect_results.py

Collect and validate numerical results from completed CFD studies.
Does not launch Fluent.

Usage:
    python collect_results.py
"""

import csv
import json
import math
import zipfile

from pathlib import Path


ROOT = Path(__file__).resolve().parent
CASES_DIR = ROOT / "cases"
OUTPUT = ROOT / "final_results"
DATA = OUTPUT / "data"

STATE_FILE = ROOT / "workflow_state.json"

CASES = (
    "case0004", "case0017", "case0025", "case0030",
    "case0056", "case0110", "case0116", "case0117",
    "case0118", "case0123"
)

CASE_OVERRIDES = {
    "case0004": "case0004_meshstudy"
}

PRESETS = ("coarse", "medium", "fine")

METRICS = (
    "pressure_drop_pa",
    "mean_wss_pa",
    "max_wss_pa",
    "max_velocity_m_s"
)

RESIDUALS = (
    "continuity", "x-velocity", "y-velocity", "z-velocity"
)


# 1. FILE HELPERS

def read_json(path):

    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, payload):

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, allow_nan=False),
        encoding="utf-8"
    )
    temporary.replace(path)


def write_csv(filename, rows):

    if not rows:
        raise RuntimeError(f"No data available for {filename}")

    DATA.mkdir(parents=True, exist_ok=True)

    fields = list(dict.fromkeys(
        key for row in rows for key in row
    ))

    path = DATA / filename

    with path.open("w", newline="", encoding="utf-8-sig") as file:

        writer = csv.DictWriter(file, fieldnames=fields)

        writer.writeheader()
        writer.writerows(rows)

    print(f"Saved: {filename} ({len(rows)} rows)")


def relative_path(path):

    return Path(path).resolve().relative_to(ROOT).as_posix()


def resolve_path(value):

    if not isinstance(value, str) or not value:
        return None

    path = Path(value)

    return path if path.is_absolute() else ROOT / path


def require_file(path):

    if not path.is_file() or path.stat().st_size == 0:
        raise FileNotFoundError(f"Missing or empty file: {path}")

    return path


def number(value):

    if value is None:
        return None

    value = float(value)

    if not math.isfinite(value):
        return None

    return value


# 2. PERCENTAGE CALCULATIONS

def percent_change(baseline, modified):

    baseline = number(baseline)
    modified = number(modified)

    if baseline is None or modified is None or baseline == 0:
        return None

    return (modified - baseline) / abs(baseline) * 100


def mesh_difference(coarser, finer):

    coarser = number(coarser)
    finer = number(finer)

    if coarser is None or finer is None or finer == 0:
        return None

    return abs(coarser - finer) / abs(finer) * 100


# 3. LOCATE COMPLETED STUDIES

def locate_study(case, entry):

    computational_case = entry.get(
        "computational_case", CASE_OVERRIDES.get(case, case)
    )

    parent = CASES_DIR / computational_case / "mesh_independence"

    study_id = entry.get("study_id")

    if study_id:

        study_dir = parent / study_id
        require_file(study_dir / "manifest.json")
        require_file(study_dir / "mesh_independence_report.json")

        return computational_case, study_dir

    # Fallback only when there is one unambiguous completed study.
    candidates = [
        path for path in parent.glob("study_*")
        if (path / "manifest.json").is_file()
        and (path / "mesh_independence_report.json").is_file()
        and read_json(
            path / "mesh_independence_report.json"
        ).get("solver_convergence_verified_all_three") is True
    ]

    if len(candidates) != 1:
        raise RuntimeError(
            f"{case}: Cannot uniquely identify the completed mesh study."
        )

    return computational_case, candidates[0]


def locate_fluid_report(entry, study_dir):

    for key in ("fluid_report", "fluid_report_path", "fluid_sensitivity_report"):

        path = resolve_path(entry.get(key))

        if path is not None and path.is_file():

            if not path.resolve().is_relative_to(study_dir.resolve()):
                raise RuntimeError("Fluid report is outside the selected study.")

            return path

    candidates = list(
        study_dir.rglob("fluid_sensitivity_report.json")
    )

    if len(candidates) != 1:
        raise RuntimeError(
            f"Cannot uniquely identify fluid sensitivity report in {study_dir}"
            f"\nCandidates: {candidates}"
        )

    return candidates[0]


# 4. VALIDATE ORIGINAL SIMULATIONS

def load_simulation(case, computational_case, model, preset, run_id):

    run_dir = (
        CASES_DIR / computational_case
        / "solver" / preset / "runs" / run_id
    )

    summary_file = require_file(run_dir / "run_summary.json")
    metrics_file = require_file(run_dir / "metrics.json")
    case_file = require_file(run_dir / "solved.cas.h5")
    data_file = require_file(run_dir / "solved.dat.h5")

    summary = read_json(summary_file)
    metrics = read_json(metrics_file)

    expected = {
        "case": computational_case,
        "mesh_preset": preset,
        "run_id": run_id
    }

    for key, value in expected.items():

        if summary.get(key) != value or metrics.get(key) != value:
            raise RuntimeError(f"Identity mismatch: {run_dir} ({key})")

    if summary.get("status") != "CONVERGED_BY_CHECKS":
        raise RuntimeError(f"Unconverged solution: {run_dir}")

    if summary.get("convergence_verified") is not True:
        raise RuntimeError(f"Unverified convergence: {run_dir}")

    if metrics.get("solver_status") != "CONVERGED_BY_CHECKS":
        raise RuntimeError(f"Invalid post-processing metrics: {run_dir}")

    latest = summary["latest_convergence_check"]

    if latest.get("passed") is not True:
        raise RuntimeError(f"Final convergence assessment failed: {run_dir}")

    residuals = latest["residuals"]
    mass = latest["mass_balance"]

    row = {
        "case": case,
        "computational_case": computational_case,
        "fluid_model": model,
        "mesh_preset": preset,
        "run_id": run_id,
        "cells": int(metrics["cells"]),
        "min_orthogonal_quality": number(
            metrics.get("min_orthogonal_quality")
        ),
        "inlet_pressure_pa": number(metrics.get("inlet_pressure_pa")),
        "outlet_pressure_pa": number(metrics.get("outlet_pressure_pa")),
        "iterations_completed": int(residuals["iteration"]),
        "mass_imbalance_percent": number(mass["imbalance_percent"]),
        "residual_target": number(residuals.get("target", 1e-5)),
        "mass_imbalance_limit_percent": number(
            mass.get("limit_percent", 1.0)
        ),
        "solver_status": summary["status"],
        "convergence_verified": True
    }

    for name in METRICS:
        row[name] = number(metrics.get(name))

    for name in RESIDUALS:
        row[f"residual_{name}"] = number(residuals["values"][name])

    if row["cells"] <= 0:
        raise RuntimeError(f"Invalid cell count: {run_dir}")

    for name in ("pressure_drop_pa", "mean_wss_pa"):

        if row[name] is None or row[name] <= 0:
            raise RuntimeError(f"Invalid primary metric {name}: {run_dir}")

    history = []

    for item in summary.get("convergence_history", []):

        check = item.get("check", {})
        residual = check.get("residuals", {})
        balance = check.get("mass_balance", {})

        if residual.get("iteration") is None:
            continue

        point = {
            "case": case,
            "fluid_model": model,
            "mesh_preset": preset,
            "run_id": run_id,
            "iteration": int(residual["iteration"]),
            "mass_imbalance_percent": number(
                balance.get("imbalance_percent")
            ),
            "residual_target": row["residual_target"],
            "mass_imbalance_limit_percent":
                row["mass_imbalance_limit_percent"],
            "passed": check.get("passed", False)
        }

        for name in RESIDUALS:

            point[name] = number(
                residual.get("values", {}).get(name)
            )

        history.append(point)

    solution = {
        "case": case,
        "computational_case": computational_case,
        "fluid_model": model,
        "mesh_preset": preset,
        "run_id": run_id,
        "case_file": relative_path(case_file),
        "data_file": relative_path(data_file),
        "summary_file": relative_path(summary_file),
        "metrics_file": relative_path(metrics_file),
        "zones": metrics.get("zones", {})
    }

    return row, history, solution


# 5. LOCATE THE MATCHING CARREAU SOLUTION

def locate_carreau(case, computational_case, study_dir, report, preset):

    details = report.get("carreau_metrics", {})

    if not isinstance(details, dict):
        details = {}

    carreau_case = report.get("carreau_case") or details.get("case")
    run_id = report.get("carreau_run_id") or details.get("run_id")

    if isinstance(carreau_case, str) and isinstance(run_id, str):
        return carreau_case, run_id

    # Fallback based on the exact study identifier.
    stamp = study_dir.name.removeprefix("study_")

    candidates = []

    for prefix in {case, computational_case}:

        pattern = f"{prefix}_carreau_{preset}_{stamp}_a*"

        for folder in CASES_DIR.glob(pattern):

            if isinstance(carreau_case, str) and folder.name != carreau_case:
                continue

            runs = folder / "solver" / preset / "runs"

            for path in runs.glob("*/run_summary.json"):

                summary = read_json(path)

                if isinstance(run_id, str) and summary.get("run_id") != run_id:
                    continue

                if (
                    summary.get("status") == "CONVERGED_BY_CHECKS"
                    and summary.get("convergence_verified") is True
                    and (path.parent / "metrics.json").is_file()
                ):

                    candidates.append((folder.name, path.parent.name))

    candidates = list(set(candidates))

    if len(candidates) != 1:
        raise RuntimeError(
            f"{case}: Cannot uniquely identify the Carreau solution."
            f"\nCandidates: {candidates}"
        )

    return candidates[0]


# 6. COLLECT RESULTS

def collect_results():

    DATA.mkdir(parents=True, exist_ok=True)

    state = read_json(STATE_FILE)

    simulations = []
    mesh_results = []
    mesh_comparisons = []
    fluid_results = []
    overall = []
    convergence = []
    selected_solutions = []

    source_files = {relative_path(STATE_FILE)}

    for case in CASES:

        print("\n" + "=" * 70)
        print(f"COLLECTING {case.upper()}")
        print("=" * 70)

        entry = state["cases"][case]

        if entry.get("status") != "COMPLETE":
            raise RuntimeError(f"{case} is not marked COMPLETE.")

        computational_case, study_dir = locate_study(case, entry)

        manifest_path = study_dir / "manifest.json"
        mesh_report_path = study_dir / "mesh_independence_report.json"
        fluid_report_path = locate_fluid_report(entry, study_dir)

        manifest = read_json(manifest_path)
        mesh_report = read_json(mesh_report_path)
        fluid_report = read_json(fluid_report_path)

        for path in (
            manifest_path, mesh_report_path, fluid_report_path
        ):

            source_files.add(relative_path(path))

        if mesh_report.get("solver_convergence_verified_all_three") is not True:
            raise RuntimeError(f"{case}: Incomplete Newtonian mesh study.")

        selected = fluid_report.get("mesh_preset")

        if selected not in PRESETS:

            # Expected report hierarchy:
            # fluid_sensitivity/<preset>/attempt_XX/report.json
            matches = [
                preset for preset in PRESETS
                if preset in fluid_report_path.parts
            ]

            if len(matches) != 1:
                raise RuntimeError(f"{case}: Selected mesh not identified.")

            selected = matches[0]

        verdict = mesh_report["verdict"]
        tolerance = mesh_report.get("tolerance_percent", 5.0)

        newtonian_rows = {}
        newtonian_solutions = {}

        # A. Three Newtonian mesh resolutions

        for preset in PRESETS:

            run_id = manifest["runs"][preset]["run_id"]

            row, history, solution = load_simulation(
                case, computational_case, "Newtonian",
                preset, run_id
            )

            row["selected_mesh"] = preset == selected
            row["mesh_verdict"] = verdict

            newtonian_rows[preset] = row
            newtonian_solutions[preset] = solution

            simulations.append(row)
            mesh_results.append(row)
            convergence.extend(history)

            source_files.update([
                solution["summary_file"],
                solution["metrics_file"]
            ])

            print(f"Newtonian {preset}: {row['cells']:,} cells")

        # B. Mesh sensitivity assessment

        coarse = newtonian_rows["coarse"]
        medium = newtonian_rows["medium"]
        fine = newtonian_rows["fine"]

        for metric in METRICS:

            mesh_comparisons.append({
                "case": case,
                "metric": metric,
                "coarse": coarse[metric],
                "medium": medium[metric],
                "fine": fine[metric],
                "coarse_to_medium_percent": mesh_difference(
                    coarse[metric], medium[metric]
                ),
                "medium_to_fine_percent": mesh_difference(
                    medium[metric], fine[metric]
                ),
                "tolerance_percent": tolerance,
                "primary_metric": metric in (
                    "pressure_drop_pa", "mean_wss_pa"
                ),
                "selected_mesh": selected,
                "mesh_verdict": verdict
            })

        # C. Carreau simulation

        carreau_case, carreau_run = locate_carreau(
            case, computational_case,
            study_dir, fluid_report, selected
        )

        carreau, history, carreau_solution = load_simulation(
            case, carreau_case, "Carreau", selected, carreau_run
        )

        newtonian = newtonian_rows[selected]

        if newtonian["cells"] != carreau["cells"]:
            raise RuntimeError(f"{case}: Fluid comparison cell count mismatch.")

        # Verify the reported baseline identity where available.
        baseline_metrics = fluid_report.get("newtonian_metrics", {})

        if isinstance(baseline_metrics, dict):

            baseline_run = baseline_metrics.get("run_id")

            if baseline_run and baseline_run != newtonian["run_id"]:
                raise RuntimeError(f"{case}: Newtonian baseline mismatch.")

        carreau["selected_mesh"] = True
        carreau["mesh_verdict"] = verdict

        simulations.append(carreau)
        convergence.extend(history)

        source_files.update([
            carreau_solution["summary_file"],
            carreau_solution["metrics_file"]
        ])

        selected_solutions.extend([
            newtonian_solutions[selected],
            carreau_solution
        ])

        print(f"Carreau {selected}: {carreau['cells']:,} cells")

        # D. Paired viscosity comparison

        for metric in METRICS:

            fluid_results.append({
                "case": case,
                "mesh_preset": selected,
                "cells": newtonian["cells"],
                "metric": metric,
                "newtonian": newtonian[metric],
                "carreau": carreau[metric],
                "percent_change": percent_change(
                    newtonian[metric], carreau[metric]
                )
            })

        # E. Overall patient summary

        summary = {
            "case": case,
            "computational_case": computational_case,
            "study_id": study_dir.name,
            "selected_mesh": selected,
            "mesh_verdict": verdict,
            "mesh_screen_passed":
                verdict == "PRELIMINARY_MESH_SCREEN_PASSED",
            "cell_counts_increasing":
                coarse["cells"] < medium["cells"] < fine["cells"],
            "coarse_cells": coarse["cells"],
            "medium_cells": medium["cells"],
            "fine_cells": fine["cells"],
            "selected_cells": newtonian["cells"],
            "effective_refinement_ratio_cm":
                (medium["cells"] / coarse["cells"]) ** (1 / 3),
            "effective_refinement_ratio_mf":
                (fine["cells"] / medium["cells"]) ** (1 / 3),
            "newtonian_iterations":
                newtonian["iterations_completed"],
            "carreau_iterations":
                carreau["iterations_completed"],
            "min_orthogonal_quality":
                newtonian["min_orthogonal_quality"],
            "newtonian_mass_imbalance_percent":
                newtonian["mass_imbalance_percent"],
            "carreau_mass_imbalance_percent":
                carreau["mass_imbalance_percent"]
        }

        for metric in METRICS:

            summary[f"newtonian_{metric}"] = newtonian[metric]
            summary[f"carreau_{metric}"] = carreau[metric]

            summary[f"change_{metric}_percent"] = percent_change(
                newtonian[metric], carreau[metric]
            )

        overall.append(summary)

    # F. Export consolidated datasets

    expected = len(CASES) * 4

    if len(simulations) != expected:
        raise RuntimeError(
            f"Expected {expected} simulations, found {len(simulations)}."
        )

    write_csv("overall_summary.csv", overall)
    write_csv("all_simulations.csv", simulations)
    write_csv("mesh_sensitivity_results.csv", mesh_results)
    write_csv("mesh_sensitivity_comparison.csv", mesh_comparisons)
    write_csv("fluid_sensitivity_results.csv", fluid_results)
    write_csv("convergence_history.csv", convergence)

    write_json(DATA / "selected_solutions.json", selected_solutions)
    write_json(DATA / "source_files.json", sorted(source_files))

    # G. Print overall results

    print("\n" + "=" * 70)
    print("OVERALL RESULTS")
    print("=" * 70)

    passed = sum(row["mesh_screen_passed"] for row in overall)

    print(f"Completed patients: {len(overall)}")
    print(f"Newtonian simulations: {len(mesh_results)}")
    print(f"Carreau simulations: {len(overall)}")
    print(f"Total successful simulations: {len(simulations)}")
    print(f"Mesh sensitivity screens passed: {passed}/{len(overall)}")

    print("\nSELECTED MESHES")

    for preset in PRESETS:

        count = sum(row["selected_mesh"] == preset for row in overall)

        print(f"{preset}: {count}")

    print("\nPATIENT RESULTS")

    print(
        f"{'Case':10s} | {'Mesh':7s} | {'Cells':>10s} | "
        f"{'Newtonian dP':>13s} | {'Carreau dP':>13s} | {'Change':>9s}"
    )

    for row in overall:

        print(
            f"{row['case']:10s} | "
            f"{row['selected_mesh']:7s} | "
            f"{row['selected_cells']:10,d} | "
            f"{row['newtonian_pressure_drop_pa']:13.3f} | "
            f"{row['carreau_pressure_drop_pa']:13.3f} | "
            f"{row['change_pressure_drop_pa_percent']:8.3f}%"
        )

    pack_results()


# 7. CREATE SHAREABLE RESULTS ARCHIVE

def pack_results():

    OUTPUT.mkdir(parents=True, exist_ok=True)

    zip_path = OUTPUT / "workflow_results.zip"

    allowed_extensions = {
        ".csv", ".json", ".png", ".pdf", ".txt"
    }

    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED
    ) as archive:

        for path in sorted(OUTPUT.rglob("*")):

            if (
                path.is_file()
                and path.suffix.lower() in allowed_extensions
                and "cache" not in path.relative_to(OUTPUT).parts
            ):

                archive.write(
                    path, path.relative_to(OUTPUT).as_posix()
                )

        sources = DATA / "source_files.json"

        if sources.is_file():

            for item in read_json(sources):

                path = ROOT / item

                if path.is_file():

                    archive.write(path, "raw/" + item)

    print(f"\nArchive saved: {zip_path}")


if __name__ == "__main__":

    collect_results()