"""
04_solver_run.py

Run a configured ANSYS Fluent 2024 R1 steady-state CFD simulation.

Workflow:
1. Load configuration from YAML.
2. Find the configured Fluent case.
3. Launch Fluent Solver.
4. Load the configured case.
5. Perform hybrid initialization.
6. Run solver iterations in batches.
7. Save the solved case and data.
8. Record progress and checkpoints.

Note:
Completing iterations does NOT automatically mean convergence.
Residual and mass-balance verification will be added later.
"""


from __future__ import annotations
from pathlib import Path
from datetime import datetime
import argparse
import json
import re

from pipeline.config_loader import load_config
from pipeline.checkpoints import update_checkpoint
from pipeline.convergence import check_convergence


ROOT = Path(__file__).resolve().parents[1]


# 1. Validate inputs
def validate_inputs(case_name, config, max_iterations, batch_size):
    """validate configuration and locate the fluent case"""
    
    if not re.fullmatch(r"[A-Za-z0-9_-]+", case_name):
        raise ValueError("Case name contains invalid characters")
    
    case_dir = ROOT / "cases" / case_name
    mesh_preset = config["mesh"]["selected"]
    
    if not re.fullmatch(r"[A-Za-z0-9_-]+", str(mesh_preset)):
        raise ValueError("Invalid mesh preset name")    
    
    case_file = (case_dir / "solver" / mesh_preset / "configured.cas.h5")
    
    if not case_file.is_file():
        raise FileNotFoundError(f"Configured Fluent case not found: {case_file}")
    
    if case_file.stat().st_size == 0:
        raise RuntimeError(f"Configured Fluent case is empty: {case_file}")
    
    if config["software"]["fluent_version"] != "24.1":
        raise ValueError("This module currently targets Fluent 2024 R1")
    
    if config["solver"]["time"] != "steady":
        raise ValueError("Only steady-state simulations are supported")
    
    if config["run"]["initialization"] != "hybrid":
        raise ValueError("Only hybrid initialization is currently supported")
    
    if max_iterations <= 0:
        raise ValueError("Maximum iterations must be positive")
    
    if batch_size <= 0:
        raise ValueError("Batch size must be positive")
    
    print("\nInput validation completed.")
    
    return case_dir, case_file, mesh_preset


# 2. Load the case
def load_case(session, case_file):
    """load the configured fluent case"""
    
    print("\n" + "=" * 50)
    print("LOADING CONFIGURED CASE")
    print("=" * 50)
    
    print(f"Case File: {case_file}")
    
    session.settings.file.read_case(file_name=str(case_file.resolve()))
    
    print("\nConfigured case loaded successfully.")
    
    return True


def configure_residual_monitors(session, config):

    print("\n" + "=" * 50)
    print("CONFIGURING RESIDUAL MONITORS")
    print("=" * 50)

    target = float(config["convergence"]["residual_target"])

    residuals = session.settings.solution.monitor.residual

    equations = [
        "continuity",
        "x-velocity",
        "y-velocity",
        "z-velocity"
    ]

    for name in equations:

        equation = residuals.equations[name]

        # Continue monitoring residuals
        equation.monitor.set_state(True)

        # Disable Fluent's automatic residual-based stopping
        equation.check_convergence.set_state(False)

        # Verify settings
        monitor_enabled = equation.monitor.get_state()
        auto_stop = equation.check_convergence.get_state()

        if not monitor_enabled or auto_stop:
            raise RuntimeError(f"Residual monitor configuration failed: {name}")

        print(
            f"{name}: "
            f"Monitor={monitor_enabled}, "
            f"Auto-stop={auto_stop}"
        )

    print(f"Python residual target: {target:.2e}")
    print("Convergence is controlled by Python.")
    

# 3. Initialize solution
def initialize_solution(session, config):
    """perform hybrid initialization"""
    
    print("\n" + "=" * 50)
    print("INITIALIZING SOLUTION")
    print("=" * 50)
    
    method = config["run"]["initialization"]
    
    if method == "hybrid":
        print("Initialization method: Hybrid")
        session.settings.solution.initialization.hybrid_initialize()
        
    else:
        raise NotImplementedError(f"Initialization method not supported: {method}")
    
    print("\nSolution initialization completed.")
    
    return True


# 4. Run solver
def run_iterations(session, max_iterations, batch_size, on_batch_complete=None):
    """Run fluent solver iterations in batches"""
    
    print("\n" + "=" * 50)
    print("RUNNING CFD SOLVER")
    print("=" * 50)
    
    print(f"Maximum requested iterations: {max_iterations}")
    print(f"Iterations per batch: {batch_size}")
    
    submitted = 0
    
    while submitted < max_iterations:
        
        remaining = max_iterations - submitted
        
        current_batch = min(batch_size, remaining)
        
        print(f"\nSubmitting {current_batch} iterations " f"({submitted + current_batch}/{max_iterations} requested)")
        
        session.settings.solution.run_calculation.iterate(iter_count=current_batch)
        
        submitted += current_batch
        
        print(f"Completed iteration command for batch: {submitted}/{max_iterations} requested")
        
        if on_batch_complete is not None:
            stop_requested = on_batch_complete(submitted)
            
            if stop_requested:
                print("\nAutomated convergence criteria met. Stopping additional iteration batches")
                break
            
    print("\nAll requested iteration batches completed.")
    
    # This counts submitted iterations, not necessarily the number actually performed by Fluent.
    return submitted


# 5. save results
def save_results(session, run_dir):
    """save the solved case and data"""
    
    
    print("\n" + "=" * 50)
    print("SAVING SIMULATION RESULTS")
    print("=" * 50)
    
    case_output = (run_dir / "solved.cas.h5").resolve()
    
    data_output = (run_dir / "solved.dat.h5").resolve()
    
    # Save case file
    print("\nSaving Fluent case...")
    
    session.settings.file.write_case(file_name=str(case_output))
    
    # Save solution data
    print("\nSaving Fluent solution data...")
    
    session.settings.file.write_data(file_name=str(data_output))
    
    # verify both files exist and are nonempty
    for file in [case_output, data_output]:
        
        if not file.is_file():
            raise FileNotFoundError(f"Output file not found: {file}")
        
        if file.stat().st_size == 0:
            raise RuntimeError(f"Output file is empty: {file}")
        
    print("\nSimulation files saved successfully.")
    
    print(f"Case: {case_output}")
    print(f"Data: {data_output}")
    
    return case_output, data_output


# 6. main solver workflow

def run_solver(case_name, max_override = None, batch_override = None, run_id = None, mesh_override=None):
    """Execute the complete solver workflow"""
    
    # Step 1: load yaml configuration
    
    config = load_config(case_name)
    
    if mesh_override is not None:
        config["mesh"]["selected"] = mesh_override
    
    run_config = config["run"]
    
    max_iterations = int(max_override if max_override is not None else run_config["max_iterations"])
    
    batch_size = int(batch_override if batch_override is not None else run_config["iterations_per_batch"])
    
    # Step 2: validate inputs
    
    case_dir, case_file, mesh_preset = validate_inputs(case_name, config, max_iterations, batch_size)
    
    # Step 3: create unique simulation directory
    
    if run_id is None:
        
        run_id = ("run_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
        
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise ValueError("Run ID contains invalid characters")
    
    run_dir = (case_dir / "solver" / mesh_preset / "runs" / run_id)
    
    # Prevent overwriting an existing simulation.
    run_dir.mkdir(parents=True,exist_ok=False)
    
    summary_path = run_dir / "run_summary.json"
    
    # Step 4: initialize run summary
    
    summary = {
        "case": case_name,
        "mesh_preset": mesh_preset,
        "source_case": str(case_file.resolve()),
        "run_id": run_id,
        "max_iterations_requested": max_iterations,
        "batch_size_requested": batch_size,
        "iterations_submitted": 0,
        "iterations_completed": 0,  # NEW
        "status": "STARTING",
        "convergence_verified": False,
        "mass_balance_verified": False,
        "files": {},
        "convergence_history": [],
        "latest_convergence_check": None,
        "residuals_verified": False,
    }
    
    def write_summary():
        """Save simulation progress as JSON."""
        
        summary_path.write_text(json.dumps(summary, indent=2),encoding="utf-8")
        
    write_summary()
    
    print("\n" + "=" * 60)
    print("UROP CFD SOLVER AUTOMATION")
    print("=" * 60)
    
    print(f"Case: {case_name}")
    print(f"Mesh preset: {mesh_preset}")
    print(f"Configured case: {case_file}")
    print(f"Output directory: {run_dir}")
    
    print(f"\nMaximum iterations: {max_iterations}")
    print(f"Batch size: {batch_size}")
    
    session = None
    
    try:
        
        # Step 5: launch fluent solver
        
        import ansys.fluent.core as pyfluent
        
        update_checkpoint(case_dir, "solve", "RUNNING", f"Simulation {run_id} starting")
        
        print("\nLaunching Fluent Solver...")
        
        session = pyfluent.launch_fluent(
            product_version=pyfluent.FluentVersion.v241,
            mode="solver",
            precision="double",
            processor_count=int(
                config["software"]["processor_count"]
            ),
            ui_mode="no_gui_or_graphics",
            cwd=str(run_dir.resolve())
        )
        
        print(
            "Fluent version:",
            session.get_fluent_version()
        )
        
        # Step 6: load configured case
        
        load_case(session, case_file)
        
        # Step 7: initialize solution
        
        configure_residual_monitors(session, config)
        initialize_solution(session, config)
        
        summary["status"] = "INITIALIZED"
        
        write_summary()
        
        update_checkpoint(case_dir, "solve", "INITIALIZED", f"Run {run_id}: Hybrid initialization completed")
        
        # Step 8: run simulation in batches
        
        # Convergence checks across successive batches
        consecutive_passes = 0
        previous_iteration = None
        
        minimum_iterations = int(config["convergence"].get("min_iterations", 100))
        
        required_passes = int(config["convergence"].get("consecutive_passes", 2))
        
        if minimum_iterations < 1 or required_passes < 1:
            raise ValueError("Convergence safeguards must be positive")
        
        def record_batch(submitted):
            nonlocal consecutive_passes, previous_iteration
            
            # Measure the current CFD solution
            report = check_convergence(session, config)
            
            residual = report["residuals"]
            mass = report["mass_balance"]
            
            actual_iteration = residual["iteration"]
            
            summary["iterations_submitted"] = submitted
            
            # Record actual Fluent iterations
            if residual["available"] and actual_iteration is not None:
                summary["iterations_completed"] = int(actual_iteration)
                
            summary["status"] = "ITERATING"
            summary["latest_convergence_check"] = report
            
            summary["convergence_history"].append({"requested_iterations": submitted, "check": report})
            
            summary["residuals_verified"] = bool(residual["passed"])
            
            summary["mass_balance_verified"] = bool(mass["passed"])
            
            print("\n--- CONVERGENCE CHECK ---")
            
            if residual["available"]:
                print(f"Actual monitored iteration: {actual_iteration}")
                
                for name, value in residual["values"].items():
                    print(f"{name}: {value:.6e}")
                
                print(f"Residual criteria passed: {residual['passed']}")
            
            else:
                print("Residual monitor unavailable:", residual["error"])
                
            if mass["available"]:
                print("\nComputed boundary mass flows:")
                
                for name, value in mass["flows_kg_s"].items():
                    print(f"  {name}: {value:.8e} kg/s")
                    
                print(f"Mass imbalance: {mass['imbalance_percent']:.4f}%")
                
                print(f"Mass-balance criterion passed: {mass['passed']}")
            
            else:
                print("Mass-balance measurement unavailable:", mass["error"])
            
            # Require a fresh monitored iteration, rather than
            # counting the same monitor data multiple times.
            new_iteration = (actual_iteration is not None and (previous_iteration is None or actual_iteration > previous_iteration))
            
            if new_iteration:
                previous_iteration = actual_iteration
                
            eligible = (report["passed"] and new_iteration and actual_iteration >= minimum_iterations)
            
            if eligible:
                consecutive_passes += 1
            else:
                consecutive_passes = 0
                
            summary["consecutive_passes"] = consecutive_passes
            
            write_summary()
            
            update_checkpoint(case_dir, "solve", "RUNNING", (f"Run {run_id}: {submitted} iterations requested; consecutive convergence passes: {consecutive_passes}"))
            
            return consecutive_passes >= required_passes
        
        submitted = run_iterations(session, max_iterations, batch_size, on_batch_complete=record_batch)
        
        # Step 9: save results
        
        case_output, data_output = save_results(session, run_dir)
        
        # Step 10: record completion
        
        summary["iterations_submitted"] = submitted
        
        summary["files"] = {"case": str(case_output), "data": str(data_output)}
        
        # Do not claim convergence without verification.
        if consecutive_passes >= required_passes:
            final_status = "CONVERGED_BY_CHECKS"
            
        else:
            last_check = summary["latest_convergence_check"]
            
            measurements_available = (last_check is not None and last_check["residuals"]["available"] and last_check["mass_balance"]["available"])
            
            final_status = ("NOT_CONVERGED" if measurements_available else "FINISHED_UNVERIFIED")
            
        summary["status"] = final_status

        summary["convergence_verified"] = (final_status == "CONVERGED_BY_CHECKS")

        if final_status == "CONVERGED_BY_CHECKS":
            print("\nConvergence successfully verified.")

        elif final_status == "NOT_CONVERGED":
            print("\nWARNING: Convergence criteria not satisfied.")

        elif final_status == "FINISHED_UNVERIFIED":
            print("\nWARNING: Unable to verify convergence.")
            
        write_summary()

        update_checkpoint(case_dir, "solve", final_status, f"Run {run_id}: {final_status}")

        print(f"\nStatus: {final_status}")
        
        print("\n" + "=" * 60)
        print("SIMULATION FINISHED")
        print("=" * 60)
        
        print(f"Case: {case_output}")
        print(f"Data: {data_output}")
        print(f"Summary: {summary_path}")
        
        print(f"\nIterations completed: {summary['iterations_completed']}")
        print(f"Final status: {summary['status']}")
        
    except Exception as error:
        
        summary["status"] = "FAILED"
        summary["error"] = repr(error)
        
        write_summary()
        
        update_checkpoint(case_dir, "solve", "FAILED", f"Run {run_id}: {error}")
        
        raise
    
    finally:
        
        # ----------------------------------------------------
        # Step 11: Close Fluent session
        # ----------------------------------------------------
        
        if session is not None:
            session.exit()
            
            
# 7. command line interface

if __name__ == "__main__":
    
    parser = argparse.ArgumentParser(description="Run saved Fluent CFD in batches")
    
    parser.add_argument("--case", required=True, help="Case name, e.g. case0004")
    
    parser.add_argument("--max-iterations", type=int, default=None, help="Override YAML maximum iterations")
    
    parser.add_argument("--batch-size", type=int, help="Override YAML iterations per batch")
    
    parser.add_argument("--run-id", help="Optional unique run ID")
    
    parser.add_argument("--mesh-preset", choices=["coarse", "medium", "fine"], help="Override the YAML mesh selection")
    
    args = parser.parse_args()
    
    run_solver( case_name=args.case, max_override=args.max_iterations, batch_override=args.batch_size, run_id=args.run_id, mesh_override=args.mesh_preset)