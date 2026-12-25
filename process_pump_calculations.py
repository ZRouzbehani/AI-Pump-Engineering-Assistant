"""
process_pump_calculations.py

Process-side pump hydraulic calculations for preliminary Process Data Sheet work.

Scope:
- Reads process conditions and source/destination/line geometry supplied by HYSYS
  and/or the user.
- Calculates suction/discharge line losses using Darcy-Weisbach.
- Supports detailed fittings, estimated fittings, or no fittings.
- Calculates required pump differential head, hydraulic power, and NPSHa.
- Does NOT calculate shaft power, motor rating, pump efficiency, NPSHr, RPM,
  or pump curve because these are not normally known at the start of a project.
- Does NOT modify or save the HYSYS case.

All internal calculations use SI units.

IMPORTANT ENGINEERING BASIS
---------------------------
The model treats the suction source and discharge destination as vessel/free-
surface or process boundary points. Enter source/destination pressures and
elevations at those boundary points. The pump head is calculated between these
points, including line losses.

For NPSHa, suction_source_elevation_m is the liquid-surface elevation relative
to the pump suction reference (normally pump centerline). A positive value
means the liquid surface is above the pump.

Fittings modes per line:
- "detailed": use fittings_K_total (sum of K values for all fittings).
- "estimate": add an equivalent-length allowance to the straight pipe length.
  Default ratio is 0.50 (equivalent length = 50% of straight length), intended
  only for preliminary screening when routing/fittings are unknown.
- "none": ignore fitting losses; this is a lower-bound estimate and must be
  clearly identified.

For partially known fittings, use "detailed" with known fittings_K_total AND
set unknown_fittings_equivalent_length_ratio to estimate the unknown portion.
The calculation then adds known K losses plus the estimated equivalent length.
Do not include the same fittings in both inputs.

Example:
    from process_pump_calculations import calculate_process_pump

    result = calculate_process_pump(data)
    print(format_report(result))
"""

from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite, log10, pi, sqrt
from typing import Any, Dict, Optional


G = 9.80665
PRESSURE_TO_PA = {
    "pa": 1.0,
    "kpa": 1_000.0,
    "bar": 100_000.0,
    "mpa": 1_000_000.0,
    "psi": 6_894.757293168,
}
# Absolute roughness in metres; approximate reference values.
ROUGHNESS_M = {
    "commercial_steel": 0.000045,
    "carbon_steel": 0.000045,
    "stainless_steel": 0.000015,
    "cast_iron": 0.00026,
    "pvc": 0.0000015,
    "hdpe": 0.000007,
    "copper": 0.0000015,
    "concrete": 0.0003,
    "smooth": 0.000001,
}


def _num(data: dict, key: str, default=None):
    value = data.get(key, default)
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be numeric; got {value!r}")
    if not isfinite(value):
        raise ValueError(f"{key} must be finite")
    return value


def _pressure_pa(value, unit):
    if value is None:
        return None
    factor = PRESSURE_TO_PA.get(str(unit).lower())
    if factor is None:
        raise ValueError(f"Unsupported pressure unit: {unit}")
    return float(value) * factor


def _absolute_pressure_pa(value, unit, reference, atmospheric_pressure):
    p = _pressure_pa(value, unit)
    if p is None:
        return None
    if str(reference).lower() == "absolute":
        return p
    if str(reference).lower() == "gauge":
        patm = _pressure_pa(atmospheric_pressure, unit)
        if patm is None:
            raise ValueError(
                "Gauge pressure was supplied. atmospheric_pressure is required "
                "to convert it to absolute pressure."
            )
        return p + patm
    raise ValueError("Pressure reference must be 'absolute' or 'gauge'.")


def _friction_factor(reynolds, relative_roughness):
    """Darcy friction factor: laminar 64/Re, turbulent Swamee-Jain."""
    if reynolds <= 0:
        raise ValueError("Reynolds number must be positive.")
    if reynolds < 2300:
        return 64.0 / reynolds
    # Swamee-Jain explicit approximation to Colebrook-White.
    return 0.25 / (
        log10(relative_roughness / 3.7 + 5.74 / (reynolds ** 0.9)) ** 2
    )


def _line_calculation(name, line, flow_m3_s, density, viscosity_pa_s):
    """
    Calculate line velocity, Reynolds number and pressure loss.

    Required:
      length_m, inner_diameter_m
    Optional:
      roughness_m OR material
      fittings_mode: detailed | estimate | none
      fittings_K_total: sum of known K values (detailed mode)
      unknown_fittings_equivalent_length_ratio: additional Leq/L ratio
      estimated_equivalent_length_ratio: Leq/L in estimate mode (default 0.50)
    """
    length = _num(line, "length_m")
    diameter = _num(line, "inner_diameter_m")
    if length is None or diameter is None:
        return {
            "name": name, "available": False,
            "missing": [k for k, v in (
                ("length_m", length), ("inner_diameter_m", diameter)
            ) if v is None],
        }
    if length < 0 or diameter <= 0:
        raise ValueError(f"{name}: length must be >= 0 and diameter > 0.")
    if density <= 0 or viscosity_pa_s <= 0:
        raise ValueError("Density and dynamic viscosity must be positive.")

    area = pi * diameter**2 / 4.0
    velocity = flow_m3_s / area
    reynolds = density * abs(velocity) * diameter / viscosity_pa_s

    roughness = _num(line, "roughness_m")
    if roughness is None:
        material = str(line.get("material", "commercial_steel")).lower()
        if material not in ROUGHNESS_M:
            raise ValueError(
                f"{name}: unknown material '{material}'. Provide roughness_m "
                f"or choose one of {', '.join(ROUGHNESS_M)}."
            )
        roughness = ROUGHNESS_M[material]

    relative_roughness = roughness / diameter
    friction_factor = _friction_factor(max(reynolds, 1e-12), relative_roughness)
    velocity_head = velocity**2 / (2.0 * G)

    mode = str(line.get("fittings_mode", "estimate")).lower()
    known_k = _num(line, "fittings_K_total", 0.0) or 0.0
    extra_ratio = _num(line, "unknown_fittings_equivalent_length_ratio", 0.0) or 0.0

    if known_k < 0 or extra_ratio < 0:
        raise ValueError(f"{name}: fittings K and equivalent-length ratio cannot be negative.")

    if mode == "detailed":
        estimated_ratio = extra_ratio
        estimated_le = length * estimated_ratio
        fitting_loss = known_k * velocity_head
        mode_description = (
            "Known fittings represented by total K; unknown fittings, if any, "
            "represented by the additional equivalent-length ratio."
        )
    elif mode == "estimate":
        if known_k != 0:
            raise ValueError(
                f"{name}: do not combine fittings_K_total with fittings_mode='estimate'. "
                "Use 'detailed' for known K plus an estimated unknown portion."
            )
        estimated_ratio = _num(line, "estimated_equivalent_length_ratio", 0.50)
        if estimated_ratio is None or estimated_ratio < 0:
            raise ValueError(f"{name}: estimated_equivalent_length_ratio must be >= 0.")
        estimated_le = length * estimated_ratio
        fitting_loss = 0.0
        mode_description = (
            f"Fittings estimated as equivalent length = {estimated_ratio:.2f} "
            "times straight pipe length."
        )
    elif mode == "none":
        if known_k != 0 or extra_ratio != 0:
            raise ValueError(f"{name}: fittings_mode='none' cannot include fitting inputs.")
        estimated_ratio = 0.0
        estimated_le = 0.0
        fitting_loss = 0.0
        mode_description = "Fitting losses ignored; result is a lower-bound estimate."
    else:
        raise ValueError(f"{name}: fittings_mode must be detailed, estimate, or none.")

    straight_pipe_loss = friction_factor * (length / diameter) * velocity_head
    equivalent_length_loss = (
        friction_factor * (estimated_le / diameter) * velocity_head
    )
    total_head_loss = straight_pipe_loss + equivalent_length_loss + fitting_loss
    pressure_loss_pa = density * G * total_head_loss

    return {
        "name": name,
        "available": True,
        "length_m": length,
        "inner_diameter_m": diameter,
        "material": line.get("material", "user-specified roughness"),
        "roughness_m": roughness,
        "flow_m3_s": flow_m3_s,
        "velocity_m_s": velocity,
        "reynolds_number": reynolds,
        "flow_regime": "Laminar" if reynolds < 2300 else ("Transition" if reynolds < 4000 else "Turbulent"),
        "darcy_friction_factor": friction_factor,
        "straight_pipe_head_loss_m": straight_pipe_loss,
        "fittings_head_loss_m": equivalent_length_loss + fitting_loss,
        "total_head_loss_m": total_head_loss,
        "pressure_loss_kPa": pressure_loss_pa / 1000.0,
        "fittings_mode": mode,
        "estimated_equivalent_length_m": estimated_le,
        "estimated_equivalent_length_ratio": estimated_ratio,
        "known_fittings_K_total": known_k,
        "fittings_method": mode_description,
    }


def calculate_process_pump(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Calculate preliminary process-side pump head, line losses, hydraulic power,
    and NPSHa.

    Required top-level inputs:
      pressure_unit: kPa/bar/Pa/MPa/psi
      pressure_reference: absolute or gauge
      atmospheric_pressure: required if gauge
      density_kg_m3
      dynamic_viscosity_Pa_s
      volume_flow_m3_s
      suction_source.pressure
      suction_source.elevation_m (liquid surface relative to pump centreline)
      discharge_destination.pressure
      discharge_destination.elevation_m
      suction_line.length_m, inner_diameter_m
      discharge_line.length_m, inner_diameter_m

    vapor_pressure must be supplied as an absolute pressure in pressure_unit
    for NPSHa. For HYSYS, convert vapor pressure to the selected unit first.
    """
    if not isinstance(data, dict):
        raise TypeError("data must be a dictionary.")

    unit = str(data.get("pressure_unit", "kPa"))
    reference = str(data.get("pressure_reference", "absolute")).lower()
    patm = _num(data, "atmospheric_pressure")

    rho = _num(data, "density_kg_m3")
    mu = _num(data, "dynamic_viscosity_Pa_s")
    q = _num(data, "volume_flow_m3_s")
    if rho is None or rho <= 0:
        raise ValueError("density_kg_m3 is required and must be positive.")
    if mu is None or mu <= 0:
        raise ValueError("dynamic_viscosity_Pa_s is required and must be positive.")
    if q is None or q <= 0:
        raise ValueError("volume_flow_m3_s is required and must be positive.")

    src = data.get("suction_source", {})
    dst = data.get("discharge_destination", {})
    sl = data.get("suction_line", {})
    dl = data.get("discharge_line", {})

    p_source_abs = _absolute_pressure_pa(
        _num(src, "pressure"), unit, reference, patm
    )
    p_dest_abs = _absolute_pressure_pa(
        _num(dst, "pressure"), unit, reference, patm
    )
    z_source = _num(src, "elevation_m")
    z_dest = _num(dst, "elevation_m")

    suction = _line_calculation("Suction line", sl, q, rho, mu)
    discharge = _line_calculation("Discharge line", dl, q, rho, mu)

    missing = []
    if p_source_abs is None:
        missing.append("Suction source operating pressure")
    if p_dest_abs is None:
        missing.append("Discharge destination required pressure")
    if z_source is None:
        missing.append("Suction source liquid-level elevation relative to pump centreline")
    if z_dest is None:
        missing.append("Discharge destination elevation")
    if not suction["available"]:
        missing.extend("Suction line " + x for x in suction["missing"])
    if not discharge["available"]:
        missing.extend("Discharge line " + x for x in discharge["missing"])

    total_head = None
    differential_pressure_kpa = None
    if (
        p_source_abs is not None and p_dest_abs is not None
        and z_source is not None and z_dest is not None
        and suction["available"] and discharge["available"]
    ):
        # Bernoulli between source and destination boundary points.
        # Boundary velocities are assumed negligible for vessels/tanks.
        delta_p = p_dest_abs - p_source_abs
        differential_pressure_kpa = delta_p / 1000.0
        total_head = (
            delta_p / (rho * G)
            + (z_dest - z_source)
            + suction["total_head_loss_m"]
            + discharge["total_head_loss_m"]
        )

    hydraulic_power_kw = None
    if total_head is not None:
        hydraulic_power_kw = rho * G * q * total_head / 1000.0

    mass_flow = rho * q
    source_name = src.get("tag", src.get("name", "Not specified"))
    destination_name = dst.get("tag", dst.get("name", "Not specified"))

    # NPSHa at pump suction flange:
    # (Psource_abs - Pv)/(rho*g) + zsource - hL_suction.
    vapor_pressure_abs = _absolute_pressure_pa(
        _num(data, "vapor_pressure"), unit, "absolute", None
    )
    npsha = None
    if (
        p_source_abs is not None and vapor_pressure_abs is not None
        and z_source is not None and suction["available"]
    ):
        npsha = (
            (p_source_abs - vapor_pressure_abs) / (rho * G)
            + z_source
            - suction["total_head_loss_m"]
        )

    assumptions = [
        "Steady-state, incompressible, single-phase liquid flow.",
        "Darcy-Weisbach equation with Swamee-Jain turbulent friction-factor approximation.",
        "Source and destination boundary velocities are assumed negligible (e.g. vessel/free-surface boundaries).",
        "Pipe fittings are treated according to each line's selected fittings_mode.",
        "No pump efficiency, NPSHr, RPM, or pump curve is assumed at this project stage.",
    ]
    if suction.get("fittings_mode") == "estimate" or discharge.get("fittings_mode") == "estimate":
        assumptions.append(
            "Estimated fitting losses are preliminary allowances, not a substitute "
            "for a confirmed piping isometric/fitting list."
        )
    if suction.get("fittings_mode") == "none" or discharge.get("fittings_mode") == "none":
        assumptions.append("At least one line ignores fitting losses; calculated head is likely a lower bound.")
    if total_head is None:
        assumptions.append("Required pump head is incomplete because one or more boundary/line inputs are missing.")
    if npsha is None:
        assumptions.append("NPSHa not calculated: absolute suction pressure, vapor pressure, suction elevation, and suction-line data are required.")

    return {
        "pump_tag": data.get("pump_tag", "P-001"),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "source": source_name,
        "destination": destination_name,
        "basis": {
            "pressure_unit_input": unit,
            "pressure_reference_input": reference,
            "density_kg_m3": rho,
            "dynamic_viscosity_Pa_s": mu,
            "volume_flow_m3_s": q,
            "volume_flow_m3_h": q * 3600.0,
            "mass_flow_kg_s": mass_flow,
            "mass_flow_kg_h": mass_flow * 3600.0,
            "source_pressure_absolute_kPa": None if p_source_abs is None else p_source_abs / 1000.0,
            "destination_pressure_absolute_kPa": None if p_dest_abs is None else p_dest_abs / 1000.0,
            "source_elevation_m": z_source,
            "destination_elevation_m": z_dest,
        },
        "suction_line": suction,
        "discharge_line": discharge,
        "results": {
            "boundary_pressure_difference_kPa": differential_pressure_kpa,
            "suction_line_loss_m": suction.get("total_head_loss_m"),
            "discharge_line_loss_m": discharge.get("total_head_loss_m"),
            "total_line_loss_m": (
                suction["total_head_loss_m"] + discharge["total_head_loss_m"]
                if suction["available"] and discharge["available"] else None
            ),
            "required_pump_differential_head_m": total_head,
            "hydraulic_power_kW": hydraulic_power_kw,
            "npsha_m": npsha,
            "pump_shaft_power_kW": None,
            "motor_rating_kW": None,
            "npshr_m": None,
            "npsh_margin_m": None,
        },
        "missing_data": missing,
        "assumptions": assumptions,
    }


def _f(value, digits=3, suffix=""):
    return "N/A" if value is None else f"{value:,.{digits}f}{suffix}"


def format_report(report: Dict[str, Any]) -> str:
    b = report["basis"]
    r = report["results"]
    s = report["suction_line"]
    d = report["discharge_line"]

    lines = [
        "=" * 76,
        f"PRELIMINARY PROCESS PUMP HYDRAULIC CALCULATION - {report['pump_tag']}",
        "=" * 76,
        f"Source: {report['source']}    Destination: {report['destination']}",
        "",
        "PROCESS DATA",
        f"Mass flow                 : {_f(b['mass_flow_kg_h'])} kg/h",
        f"Volume flow               : {_f(b['volume_flow_m3_h'])} m3/h",
        f"Liquid density            : {_f(b['density_kg_m3'])} kg/m3",
        f"Dynamic viscosity         : {_f(b['dynamic_viscosity_Pa_s'], 6)} Pa.s",
        f"Source pressure (abs)     : {_f(b['source_pressure_absolute_kPa'])} kPa",
        f"Destination pressure (abs): {_f(b['destination_pressure_absolute_kPa'])} kPa",
        f"Source elevation          : {_f(b['source_elevation_m'])} m",
        f"Destination elevation     : {_f(b['destination_elevation_m'])} m",
        "",
        "SUCTION LINE",
    ]

    if s["available"]:
        lines += [
            f"Velocity                  : {_f(s['velocity_m_s'])} m/s",
            f"Reynolds number            : {_f(s['reynolds_number'], 0)}",
            f"Flow regime                : {s['flow_regime']}",
            f"Darcy friction factor     : {_f(s['darcy_friction_factor'], 5)}",
            f"Straight pipe loss        : {_f(s['straight_pipe_head_loss_m'])} m",
            f"Fittings loss              : {_f(s['fittings_head_loss_m'])} m",
            f"Total suction line loss   : {_f(s['total_head_loss_m'])} m",
            f"Fittings basis             : {s['fittings_method']}",
        ]
    else:
        lines.append("Not calculated: " + ", ".join(s["missing"]))

    lines.append("")
    lines.append("DISCHARGE LINE")
    if d["available"]:
        lines += [
            f"Velocity                  : {_f(d['velocity_m_s'])} m/s",
            f"Reynolds number            : {_f(d['reynolds_number'], 0)}",
            f"Flow regime                : {d['flow_regime']}",
            f"Darcy friction factor     : {_f(d['darcy_friction_factor'], 5)}",
            f"Straight pipe loss        : {_f(d['straight_pipe_head_loss_m'])} m",
            f"Fittings loss              : {_f(d['fittings_head_loss_m'])} m",
            f"Total discharge line loss : {_f(d['total_head_loss_m'])} m",
            f"Fittings basis             : {d['fittings_method']}",
        ]
    else:
        lines.append("Not calculated: " + ", ".join(d["missing"]))

    lines += [
        "",
        "PUMP PROCESS REQUIREMENTS",
        f"Boundary pressure difference: {_f(r['boundary_pressure_difference_kPa'])} kPa",
        f"Total suction + discharge loss: {_f(r['total_line_loss_m'])} m",
        f"Required differential head: {_f(r['required_pump_differential_head_m'])} m",
        f"Hydraulic power            : {_f(r['hydraulic_power_kW'])} kW",
        "",
        "NPSH",
        f"NPSHa                     : {_f(r['npsha_m'])} m",
        "NPSHr                     : Not specified at this project stage",
        "NPSH margin               : Not available until Vendor NPSHr is received",
        "",
        "NOT CALCULATED AT THIS PROJECT STAGE",
        "- Pump efficiency and shaft power",
        "- Motor rating",
        "- NPSHr and NPSH margin",
        "- RPM and pump curve",
        "",
        "MISSING DATA",
    ]
    lines.extend([f"- {item}" for item in report["missing_data"]] or ["- None"])
    lines += ["", "ENGINEERING BASIS / ASSUMPTIONS"]
    lines.extend([f"- {item}" for item in report["assumptions"]])
    lines.append("=" * 76)
    return "\n".join(lines)


if __name__ == "__main__":
    # Demonstration data only. Replace with HYSYS values and user-provided geometry.
    demo = {
        "pump_tag": "P-001",
        "pressure_unit": "kPa",
        "pressure_reference": "absolute",
        "density_kg_m3": 996.9,
        "dynamic_viscosity_Pa_s": 0.00089,
        "volume_flow_m3_s": 0.0013904,
        "vapor_pressure": 4.24,  # kPa abs, example water vapour pressure near 30 C
        "suction_source": {
            "tag": "TK-101",
            "pressure": 100.0,
            "elevation_m": 2.0,  # liquid surface 2 m above pump centreline
        },
        "discharge_destination": {
            "tag": "V-201",
            "pressure": 800.0,
            "elevation_m": 12.0,
        },
        "suction_line": {
            "length_m": 10.0,
            "inner_diameter_m": 0.0525,
            "material": "carbon_steel",
            "fittings_mode": "estimate",
            "estimated_equivalent_length_ratio": 0.50,
        },
        "discharge_line": {
            "length_m": 40.0,
            "inner_diameter_m": 0.0525,
            "material": "carbon_steel",
            "fittings_mode": "estimate",
            "estimated_equivalent_length_ratio": 0.50,
        },
    }
    print(format_report(calculate_process_pump(demo)))
