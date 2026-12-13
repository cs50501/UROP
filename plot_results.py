"""
plot_results.py

Generate statistical figures from consolidated CFD results.
Does not launch Fluent.

Usage:
    python plot_results.py
"""

import numpy as np
import pandas as pd

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

from collect_results import (
    OUTPUT, DATA, CASES, PRESETS, METRICS,
    RESIDUALS, pack_results
)


PLOTS = OUTPUT / "plots"
CONVERGENCE = OUTPUT / "convergence"
MESH_STUDIES = OUTPUT / "mesh_studies"

CASE_LABELS = [case.removeprefix("case") for case in CASES]

METRIC_LABELS = {
    "pressure_drop_pa": "Pressure drop (Pa)",
    "mean_wss_pa": "Mean WSS (Pa)",
    "max_wss_pa": "Maximum WSS (Pa)",
    "max_velocity_m_s": "Maximum velocity (m/s)"
}

MESH_COLOURS = {
    "coarse": "#A0A0A0",
    "medium": "#4477AA",
    "fine": "#228833"
}

MODEL_COLOURS = {
    "Newtonian": "#4477AA",
    "Carreau": "#EE7733"
}

RESIDUAL_COLOURS = {
    "continuity": "#222222",
    "x-velocity": "#4477AA",
    "y-velocity": "#228833",
    "z-velocity": "#AA3377"
}


# 1. FIGURE SETTINGS

def configure_style():

    plt.rcParams.update({
        "font.family": "serif",
        "font.serif": ["Times New Roman", "DejaVu Serif"],
        "font.size": 16,
        "axes.labelsize": 18,
        "axes.titlesize": 18,
        "axes.linewidth": 1.0,
        "legend.fontsize": 14,
        "xtick.labelsize": 14,
        "ytick.labelsize": 14,
        "figure.dpi": 120,
        "savefig.dpi": 300,
        "savefig.bbox": "tight",
        "pdf.fonttype": 42,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.axisbelow": True
    })


def save_figure(fig, folder, filename):

    folder.mkdir(parents=True, exist_ok=True)

    fig.savefig(folder / f"{filename}.png", dpi=300)
    fig.savefig(folder / f"{filename}.pdf")

    plt.close(fig)

    print(f"Saved: {filename}")


def configure_axis(ax, ylabel, cases=True):

    ax.set_ylabel(ylabel)

    ax.grid(axis="y", alpha=0.25, linewidth=0.6)

    if cases:

        ax.set_xticks(np.arange(len(CASES)))
        ax.set_xticklabels(CASE_LABELS, rotation=45, ha="right")
        ax.set_xlabel("Patient case")


def positive_only(values):

    # Zero residuals or mass imbalance cannot be plotted logarithmically.
    # Retain exact zeros in the CSV; omit them only from the log plot.
    return values.where(values > 0)


# 2. LOAD DATA

def load_data():

    return {
        "overall": pd.read_csv(DATA / "overall_summary.csv"),
        "simulations": pd.read_csv(DATA / "all_simulations.csv"),
        "mesh": pd.read_csv(DATA / "mesh_sensitivity_results.csv"),
        "mesh_comparison": pd.read_csv(
            DATA / "mesh_sensitivity_comparison.csv"
        ),
        "fluid": pd.read_csv(DATA / "fluid_sensitivity_results.csv"),
        "history": pd.read_csv(DATA / "convergence_history.csv")
    }


def ordered(df):

    return df.set_index("case").reindex(CASES)


# 3. GENERIC GROUPED BAR PLOT

def grouped_bars(ax, groups, ylabel, colours):

    x = np.arange(len(CASES))
    width = 0.75 / len(groups)

    for index, (label, values) in enumerate(groups.items()):

        offset = (index - (len(groups) - 1) / 2) * width

        ax.bar(
            x + offset, values, width=width,
            label=label, color=colours.get(label),
            edgecolor="black", linewidth=0.25
        )

    configure_axis(ax, ylabel)

    ax.legend(frameon=False)


# 4. MESH CELL COUNTS

def plot_mesh_cells(mesh):

    fig, ax = plt.subplots(figsize=(8, 4))

    groups = {
        preset: ordered(
            mesh[mesh["mesh_preset"] == preset]
        )["cells"] / 1e6
        for preset in PRESETS
    }

    grouped_bars(
        ax, groups, "Cell count (millions)", MESH_COLOURS
    )

    fig.tight_layout()

    save_figure(fig, PLOTS, "mesh_cell_counts")


# 5. MESH QUALITY

def plot_mesh_quality(mesh):

    fig, ax = plt.subplots(figsize=(8, 4))

    groups = {
        preset: ordered(
            mesh[mesh["mesh_preset"] == preset]
        )["min_orthogonal_quality"]
        for preset in PRESETS
    }

    grouped_bars(
        ax, groups, "Minimum orthogonal quality", MESH_COLOURS
    )

    ax.set_ylim(0, 0.5)

    fig.tight_layout()

    save_figure(fig, PLOTS, "mesh_quality")


# 6. EFFECTIVE REFINEMENT RATIOS

def plot_refinement_ratios(overall):

    fig, ax = plt.subplots(figsize=(8, 4))

    data = ordered(overall)

    groups = {
        "Coarse to medium": data["effective_refinement_ratio_cm"],
        "Medium to fine": data["effective_refinement_ratio_mf"]
    }

    colours = {
        "Coarse to medium": "#4477AA",
        "Medium to fine": "#228833"
    }

    grouped_bars(
        ax, groups, "Effective refinement ratio", colours
    )

    ax.axhline(1.0, color="black", linestyle="--", linewidth=0.8)

    fig.tight_layout()

    save_figure(fig, PLOTS, "effective_refinement_ratios")


# 7. CONVERGENCE ITERATIONS

def simulation_groups(simulations, field):

    groups = {}

    for preset in PRESETS:

        subset = simulations[
            (simulations["fluid_model"] == "Newtonian")
            & (simulations["mesh_preset"] == preset)
        ]

        groups[f"Newtonian {preset}"] = ordered(subset)[field]

    subset = simulations[simulations["fluid_model"] == "Carreau"]

    groups["Carreau selected"] = ordered(subset)[field]

    return groups


def simulation_colours():

    return {
        "Newtonian coarse": MESH_COLOURS["coarse"],
        "Newtonian medium": MESH_COLOURS["medium"],
        "Newtonian fine": MESH_COLOURS["fine"],
        "Carreau selected": MODEL_COLOURS["Carreau"]
    }


def plot_convergence_iterations(simulations):

    fig, ax = plt.subplots(figsize=(9, 4.5))

    groups = simulation_groups(
        simulations, "iterations_completed"
    )

    grouped_bars(
        ax, groups, "Iterations to convergence",
        simulation_colours()
    )

    ax.yaxis.set_major_locator(MaxNLocator(integer=True))

    fig.tight_layout()

    save_figure(fig, PLOTS, "convergence_iterations")


# 8. FINAL RESIDUALS

def plot_final_residuals(simulations):

    fig, axes = plt.subplots(
        2, 2, figsize=(10, 7), sharex=True
    )

    for ax, residual in zip(axes.flat, RESIDUALS):

        groups = simulation_groups(
            simulations, f"residual_{residual}"
        )

        for index, (label, values) in enumerate(groups.items()):

            offset = (index - 1.5) * 0.14

            ax.scatter(
                np.arange(len(CASES)) + offset,
                positive_only(values),
                s=24, marker="o",
                color=simulation_colours()[label],
                label=label
            )

        ax.set_yscale("log")

        ax.axhline(
            1e-5, color="#AA3333",
            linestyle="--", linewidth=1,
            label="Convergence threshold"
        )

        configure_axis(ax, "Scaled residual")

        ax.set_title(residual.capitalize())

    handles, labels = axes.flat[0].get_legend_handles_labels()

    fig.legend(
        handles, labels, loc="upper center",
        ncol=3, frameon=False
    )

    fig.tight_layout(rect=(0, 0, 1, 0.90))

    save_figure(fig, PLOTS, "final_residuals")


# 9. MASS CONSERVATION

def plot_mass_imbalance(simulations):

    fig, ax = plt.subplots(figsize=(9, 4.5))

    groups = simulation_groups(
        simulations, "mass_imbalance_percent"
    )

    for index, (label, values) in enumerate(groups.items()):

        offset = (index - 1.5) * 0.14

        ax.scatter(
            np.arange(len(CASES)) + offset,
            positive_only(values),
            s=30, color=simulation_colours()[label],
            label=label
        )

    ax.axhline(
        1.0, color="#AA3333", linestyle="--",
        linewidth=1, label="Acceptance threshold"
    )

    ax.set_yscale("log")

    configure_axis(ax, "Global mass imbalance (%)")

    ax.legend(frameon=False, ncol=2)

    fig.tight_layout()

    save_figure(fig, PLOTS, "mass_imbalance")


# 10. ALL-CASE MESH SENSITIVITY

def plot_mesh_sensitivity(comparison):

    fig, axes = plt.subplots(
        2, 2, figsize=(10, 7), sharex=True
    )

    for ax, metric in zip(axes.flat, METRICS):

        subset = ordered(comparison[comparison["metric"] == metric])

        groups = {
            "Coarse to medium": subset["coarse_to_medium_percent"],
            "Medium to fine": subset["medium_to_fine_percent"]
        }

        grouped_bars(
            ax, groups, "Relative difference (%)",
            {
                "Coarse to medium": "#4477AA",
                "Medium to fine": "#228833"
            }
        )

        if metric in ("pressure_drop_pa", "mean_wss_pa"):

            ax.axhline(
                5.0, color="#AA3333",
                linestyle="--", linewidth=1,
                label="5% tolerance"
            )

        ax.set_title(METRIC_LABELS[metric])
        ax.set_yscale("symlog", linthresh=0.1)

        ax.legend(frameon=False, fontsize=8)

    fig.tight_layout()

    save_figure(fig, PLOTS, "mesh_sensitivity_all_metrics")


# 11. PRIMARY MESH ACCEPTANCE CRITERIA

def plot_primary_mesh_sensitivity(comparison):

    fig, ax = plt.subplots(figsize=(9, 4.5))

    pressure = ordered(
        comparison[comparison["metric"] == "pressure_drop_pa"]
    )

    wss = ordered(
        comparison[comparison["metric"] == "mean_wss_pa"]
    )

    groups = {
        "Pressure drop": pressure["medium_to_fine_percent"],
        "Mean WSS": wss["medium_to_fine_percent"]
    }

    grouped_bars(
        ax, groups, "Medium-to-fine difference (%)",
        {
            "Pressure drop": "#4477AA",
            "Mean WSS": "#228833"
        }
    )

    ax.axhline(
        5.0, linestyle="--", color="#AA3333",
        label="5% tolerance"
    )

    ax.set_yscale("symlog", linthresh=0.1)
    ax.legend(frameon=False)

    fig.tight_layout()

    save_figure(fig, PLOTS, "mesh_sensitivity_primary")


# 12. INDIVIDUAL MESH STUDIES

def plot_individual_mesh_studies(mesh):

    for case in CASES:

        subset = mesh[mesh["case"] == case].set_index(
            "mesh_preset"
        ).reindex(PRESETS)

        fig, axes = plt.subplots(
            2, 2, figsize=(8, 6), sharex=True
        )

        for ax, metric in zip(axes.flat, METRICS):

            ax.plot(
                subset["cells"] / 1e6,
                subset[metric],
                color="#4477AA",
                marker="o",
                linewidth=1.5
            )

            for preset, row in subset.iterrows():

                ax.annotate(
                    preset.capitalize(),
                    (row["cells"] / 1e6, row[metric]),
                    xytext=(3, 5),
                    textcoords="offset points",
                    fontsize=8
                )

            ax.set_xlabel("Cell count (millions)")
            ax.set_ylabel(METRIC_LABELS[metric])

            ax.ticklabel_format(
                axis="y", style="plain", useOffset=False
            )

            ax.grid(alpha=0.2)

        fig.suptitle(f"{case.upper()} — Newtonian mesh study")

        fig.tight_layout()

        save_figure(fig, MESH_STUDIES, case)


# 13. ABSOLUTE FLUID MODEL COMPARISON

def plot_fluid_comparison(fluid):

    fig, axes = plt.subplots(
        2, 2, figsize=(10, 7), sharex=True
    )

    for ax, metric in zip(axes.flat, METRICS):

        subset = ordered(fluid[fluid["metric"] == metric])

        groups = {
            "Newtonian": subset["newtonian"],
            "Carreau": subset["carreau"]
        }

        grouped_bars(
            ax, groups, METRIC_LABELS[metric], MODEL_COLOURS
        )

    fig.tight_layout()

    save_figure(fig, PLOTS, "fluid_sensitivity_comparison")


# 14. SIGNED PERCENTAGE CHANGE

def plot_fluid_percentage(fluid):

    fig, axes = plt.subplots(
        2, 2, figsize=(10, 7), sharex=True
    )

    for ax, metric in zip(axes.flat, METRICS):

        subset = ordered(fluid[fluid["metric"] == metric])

        changes = subset["percent_change"]

        colours = [
            "#4477AA" if value >= 0 else "#EE7733"
            for value in changes
        ]

        ax.bar(
            np.arange(len(CASES)), changes,
            color=colours, edgecolor="black", linewidth=0.25
        )

        ax.axhline(0, color="black", linewidth=0.8)

        configure_axis(ax, "")

        ax.set_title(METRIC_LABELS[metric].split(" (")[0])

        if ax in axes[0]:
            ax.set_xlabel("")

    fig.supylabel("Change relative to Newtonian (%)")

    fig.tight_layout(rect=(0.04, 0, 1, 1))


# 15. CONVERGENCE HISTORY FOR ALL SIMULATIONS

def plot_convergence_histories(history):

    grouped = history.groupby(
        ["case", "fluid_model", "mesh_preset", "run_id"]
    )

    for (case, model, preset, run_id), subset in grouped:

        subset = subset.sort_values("iteration").drop_duplicates(
            subset="iteration", keep="last"
        )

        fig, ax = plt.subplots(figsize=(7, 4.5))

        for residual in RESIDUALS:

            ax.semilogy(
                subset["iteration"],
                positive_only(subset[residual]),
                marker="o",
                markersize=3,
                linewidth=1.3,
                color=RESIDUAL_COLOURS[residual],
                label=residual
            )

        target = subset["residual_target"].iloc[-1]

        ax.axhline(
            target, color="#AA3333",
            linestyle="--", linewidth=1,
            label="Convergence threshold"
        )

        ax.set_xlabel("Solver iteration")
        ax.set_ylabel("Scaled residual")

        ax.set_title(f"{case.upper()} — {model}, {preset} mesh")

        ax.legend(frameon=False, ncol=2)
        ax.grid(alpha=0.2, which="major")

        fig.tight_layout()

        filename = f"{model.lower()}_{preset}"

        save_figure(fig, CONVERGENCE / case, filename)


# 16. DESCRIPTIVE STATISTICS

def generate_statistics(data):

    rows = []

    def add_statistics(group, metric, values):

        values = pd.to_numeric(values, errors="coerce").dropna()

        if values.empty:
            return

        rows.append({
            "group": group,
            "metric": metric,
            "count": len(values),
            "mean": values.mean(),
            "median": values.median(),
            "standard_deviation": values.std(),
            "minimum": values.min(),
            "maximum": values.max()
        })

    simulations = data["simulations"]
    overall = data["overall"]
    fluid = data["fluid"]
    mesh_comparison = data["mesh_comparison"]

    for model in ("Newtonian", "Carreau"):

        subset = simulations[simulations["fluid_model"] == model]

        fields = (
            "cells",
            "min_orthogonal_quality",
            "iterations_completed",
            "mass_imbalance_percent",
            *METRICS
        )

        for field in fields:

            add_statistics(
                f"All {model} simulations", field, subset[field]
            )

        selected = subset[
            subset["selected_mesh"].astype(str).str.lower() == "true"
        ]

        for field in METRICS:

            add_statistics(
                f"Selected {model} meshes", field, selected[field]
            )

    for metric in METRICS:

        subset = fluid[fluid["metric"] == metric]

        add_statistics(
            "Carreau signed percentage change",
            metric, subset["percent_change"]
        )

        add_statistics(
            "Carreau absolute percentage change",
            metric, subset["percent_change"].abs()
        )

        mesh_subset = mesh_comparison[
            mesh_comparison["metric"] == metric
        ]

        add_statistics(
            "Medium-to-fine percentage difference",
            metric, mesh_subset["medium_to_fine_percent"]
        )

    for field in (
        "effective_refinement_ratio_cm",
        "effective_refinement_ratio_mf"
    ):

        add_statistics("Mesh refinement", field, overall[field])

    pd.DataFrame(rows).to_csv(
        DATA / "descriptive_statistics.csv", index=False
    )

    passed = (
        overall["mesh_verdict"] == "PRELIMINARY_MESH_SCREEN_PASSED"
    ).sum()

    lines = [
        "CFD RESULTS SUMMARY",
        "=" * 60,
        f"Patient cases: {len(overall)}",
        f"Successful simulations: {len(simulations)}",
        f"Preliminary mesh screens passed: {passed}/{len(overall)}",
        f"Minimum mesh cell count: {simulations['cells'].min():,}",
        f"Maximum mesh cell count: {simulations['cells'].max():,}",
        f"Maximum convergence iterations: "
        f"{simulations['iterations_completed'].max()}",
        f"Maximum final mass imbalance: "
        f"{simulations['mass_imbalance_percent'].max():.6e}%",
        "",
        "SELECTED MESH COUNTS",
        overall["selected_mesh"].value_counts().to_string(),
        "",
        "FLUID MODEL SENSITIVITY"
    ]

    for metric in METRICS:

        subset = fluid[fluid["metric"] == metric]
        values = subset["percent_change"].dropna()

        lines.append(
            f"{METRIC_LABELS[metric]}: "
            f"mean={values.mean():.3f}%, "
            f"median={values.median():.3f}%, "
            f"range={values.min():.3f}% to {values.max():.3f}%"
        )

    text = "\n".join(lines)

    (DATA / "research_summary.txt").write_text(
        text, encoding="utf-8"
    )

    print("\n" + text)


# 17. MAIN

def main():

    configure_style()

    data = load_data()

    plot_mesh_cells(data["mesh"])
    plot_mesh_quality(data["mesh"])
    plot_refinement_ratios(data["overall"])

    plot_convergence_iterations(data["simulations"])
    plot_final_residuals(data["simulations"])
    plot_mass_imbalance(data["simulations"])

    plot_mesh_sensitivity(data["mesh_comparison"])
    plot_primary_mesh_sensitivity(data["mesh_comparison"])
    plot_individual_mesh_studies(data["mesh"])

    plot_fluid_comparison(data["fluid"])
    plot_fluid_percentage(data["fluid"])

    plot_convergence_histories(data["history"])

    generate_statistics(data)

    pack_results()

    print("\nALL STATISTICAL FIGURES GENERATED")


if __name__ == "__main__":

    main()