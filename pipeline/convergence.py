"""
convergence.py

Check Fluent residuals and inlet/outlet mass conservation.

Designed for use with pipeline/04_solver_run.py.
"""

import importlib
import math


def read_residuals(session, target):
    """Read the latest Fluent residual monitor values."""
    
    result = {
        "available": False,
        "passed": False,
        "iteration": None,
        "values": {},
        "target": target,
        "error": None
    }
    
    try:
        # Older PyFluent releases use monitors_manager.
        manager = getattr(session, "monitors_manager", None)
        
        if manager is None:
            manager = getattr(session, "monitors", None)
            
        if manager is None:
            raise RuntimeError("PyFluent monitor manager is unavailable")
            
        data = manager.get_monitor_set_data("residual")
        
        # Expected form:
        # (iteration_numbers, {residual_name: values})
        iterations, series = data
        
        if len(iterations) == 0:
            raise RuntimeError("Residual history is empty")
        
        expected = ("continuity", "x-velocity", "y-velocity", "z-velocity")
        
        missing = [name for name in expected if name not in series or len(series[name]) == 0]
        
        if missing:
            raise RuntimeError(f"Missing residual fields: {missing}")
        
        latest = {}
        
        for name in expected:
            value = float(series[name][-1])
            
            if not math.isfinite(value) or value < 0:
                raise RuntimeError(f"Invalid residual for {name}: {value}")
                
            latest[name] = value
            
        result["available"] = True
        result["iteration"] = int(iterations[-1])
        result["values"] = latest
        result["passed"] = all(value <= target for value in latest.values())
    
    except Exception as error:
        result["error"] = str(error)
    
    return result


def get_boundary_mass_flow(session, zone_name):
    """
    Obtain computed mass flow through one Fluent boundary.
    
    Tries available PyFluent reduction interfaces.
    Does not substitute the prescribed inlet flow.
    """
    
    modules = ("ansys.fluent.core.solver.function.reduction", "ansys.fluent.core.fields.reduction.functional")
    
    errors = []
    
    for module_name in modules:
        try:
            reduction = importlib.import_module(module_name)
            
            value = float(reduction.mass_flow(locations=[zone_name], ctxt=session))
            
            if not math.isfinite(value):
                raise ValueError("Non-finite mass flow")
            
            return value
        
        except Exception as error:
            errors.append(f"{module_name}: {error}")
    
    raise RuntimeError(f"Could not measure mass flow at {zone_name}. " + " | ".join(errors))


def check_mass_balance(session, config, max_percent):
    """Check computed inlet and outlet mass conservation."""
    
    result = {
        "available": False,
        "passed": False,
        "flows_kg_s": {},
        "net_flow_kg_s": None,
        "imbalance_percent": None,
        "limit_percent": max_percent,
        "direction_ok": False,
        "error": None
    }
    
    try:
        boundaries = config["boundaries"]
        
        inlets = [item["name"] for item in boundaries["inlets"]]
        
        outlets = [item["name"]for item in boundaries["outlets"]]
        
        flows = {}
        
        for name in inlets + outlets:
            flows[name] = get_boundary_mass_flow(session, name)
            
        inlet_total = sum(abs(flows[name]) for name in inlets)
        
        if inlet_total <= 0:
            raise RuntimeError("Measured inlet mass flow is zero")
        
        # Fluent flux reports conventionally give positive inlet flow and negative outlet flow.
        direction_ok = (all(flows[name] > 0 for name in inlets) and all(flows[name] < 0 for name in outlets))
        
        net_flow = sum(flows.values())
        
        imbalance = (abs(net_flow) / inlet_total * 100.0)
        
        result["available"] = True
        result["flows_kg_s"] = flows
        result["net_flow_kg_s"] = net_flow
        result["imbalance_percent"] = imbalance
        result["direction_ok"] = direction_ok
        result["passed"] = (direction_ok and imbalance <= max_percent)
        
    except Exception as error:
        result["error"] = str(error)
    
    return result


def check_convergence(session, config):
    """Evaluate residual and mass-balance criteria together."""
    
    criteria = config["convergence"]
    
    residual_target = float(criteria["residual_target"])
    
    imbalance_limit = float(criteria["mass_imbalance_max_percent"])
    
    residuals = read_residuals(session,residual_target)
    
    mass_balance = check_mass_balance(session, config, imbalance_limit)
    
    passed = (residuals["available"] and mass_balance["available"] and residuals["passed"] and mass_balance["passed"])
    
    return {"passed": bool(passed), "residuals": residuals, "mass_balance": mass_balance}