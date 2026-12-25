"""
process_pump_agent.py
Compatible with process_pump_calculations.py:
  calculate_process_pump(data)
  format_report(report)

HYSYS is read-only. User inputs are limited to vessel boundary conditions
and suction/discharge piping and fittings. Missing HYSYS process properties
are requested only when they cannot be extracted.
"""

import json
import math
from pathlib import Path
from datetime import datetime
from typing import Any, Optional

from process_pump_calculations import calculate_process_pump, format_report

RESULT_FILE = Path(__file__).with_name("process_pump_calculation_result.json")


def ask_text(prompt, default=None):
    while True:
        raw = input(f"{prompt}" + (f" [{default}]" if default is not None else "") + ": ").strip()
        if raw:
            return raw
        if default is not None:
            return default
        print("This field is required.")


def ask_float(prompt, default=None):
    while True:
        raw = input(f"{prompt}" + (f" [{default}]" if default is not None else "") + ": ").strip()
        if not raw and default is not None:
            return float(default)
        try:
            value = float(raw.replace(",", "."))
            if math.isfinite(value):
                return value
        except ValueError:
            pass
        print("Enter a valid number.")


def ask_optional_float(prompt):
    while True:
        raw = input(f"{prompt} (Enter = unavailable): ").strip()
        if not raw:
            return None
        try:
            value = float(raw.replace(",", "."))
            if math.isfinite(value):
                return value
        except ValueError:
            pass
        print("Enter a valid number or press Enter.")


def yes_no(prompt, default=True):
    hint = "Y/n" if default else "y/N"
    while True:
        raw = input(f"{prompt} [{hint}]: ").strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False


def choice(prompt, options, default):
    print(prompt)
    for key, label in options.items():
        print(f"  {key}) {label}")
    while True:
        value = input(f"Select [{default}]: ").strip().lower() or default
        if value in options:
            return value
        print("Invalid choice.")


# ---------------- HYSYS read-only adapter ----------------

def norm_key(value):
    return "".join(c.lower() for c in str(value) if c.isalnum())


def as_number(value):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError:
            return None
    for attr in ("Value", "value"):
        try:
            v = getattr(value, attr)
            if isinstance(v, (int, float)):
                return float(v)
        except Exception:
            pass
    return None


def as_dict(obj):
    if isinstance(obj, dict):
        return obj
    result = {}
    if obj is None:
        return result
    for name in dir(obj):
        if name.startswith("_"):
            continue
        try:
            value = getattr(obj, name)
            if not callable(value) and isinstance(value, (str, int, float, bool)):
                result[name] = value
        except Exception:
            pass
    return result


def lookup(data, *names):
    wanted = {norm_key(x) for x in names}
    for key, value in data.items():
        if norm_key(key) in wanted:
            return value
    return None


def call_method(obj, names, *args):
    for name in names:
        fn = getattr(obj, name, None)
        if callable(fn):
            try:
                return fn(*args)
            except TypeError:
                try:
                    return fn()
                except Exception:
                    pass
            except Exception:
                pass
    return None


def connect_hysys():
    import hysys_connector as hc
    cls = None
    for class_name in ("HysysConnector", "HYSYSConnector", "HysysConnection"):
        cls = getattr(hc, class_name, None)
        if cls:
            break
    if cls is None:
        raise RuntimeError("No HysysConnector class found in hysys_connector.py")
    obj = cls()
    call_method(obj, ("connect", "attach", "connect_to_hysys"))
    return obj


def read_stream(connector, stream_tag):
    raw = call_method(
        connector,
        ("read_stream_data", "get_stream_data", "read_stream", "get_stream"),
        stream_tag,
    )
    return as_dict(raw)


def read_hysys(pump_tag, suction_tag, discharge_tag):
    connector = connect_hysys()
    pump = as_dict(call_method(
        connector,
        ("read_pump_data", "get_pump_data", "read_pump", "get_pump"),
        pump_tag,
    ))

    # Use explicit stream tags from pump object if available.
    st = lookup(pump, "suction_stream_tag", "inlet_stream_tag")
    dt = lookup(pump, "discharge_stream_tag", "outlet_stream_tag")
    if st:
        suction_tag = str(st)
    if dt:
        discharge_tag = str(dt)

    suction = read_stream(connector, suction_tag)
    discharge = read_stream(connector, discharge_tag)

    def find(data, *keys):
        return as_number(lookup(data, *keys))

    # Connector returns HYSYS COM property names. Convert their native
    # engineering units here:
    # MassDensityValue: kg/m3
    # ViscosityValue: cP -> Pa.s (multiply by 1e-3)
    # ActualVolumeFlowValue: m3/s -> m3/h (multiply by 3600)
    # MassFlowValue: kg/s -> kg/h (multiply by 3600)
    def first_value(*values):
        for value in values:
            if value is not None:
                return value
        return None

    density = first_value(
        find(suction, "density_kg_m3", "liquid_density_kg_m3", "MassDensityValue"),
        find(discharge, "density_kg_m3", "liquid_density_kg_m3", "MassDensityValue"),
    )

    viscosity_raw = first_value(
        find(suction, "dynamic_viscosity_Pa_s", "viscosity_Pa_s"),
        find(discharge, "dynamic_viscosity_Pa_s", "viscosity_Pa_s"),
    )
    if viscosity_raw is None:
        viscosity_raw = first_value(
            find(suction, "ViscosityValue"),
            find(discharge, "ViscosityValue"),
        )
        viscosity = viscosity_raw * 1e-3 if viscosity_raw is not None else None
    else:
        viscosity = viscosity_raw

    volume_flow = first_value(
        find(suction, "volume_flow_m3_h", "volumetric_flow_m3_h"),
        find(discharge, "volume_flow_m3_h", "volumetric_flow_m3_h"),
    )
    if volume_flow is None:
        volume_flow_s = first_value(
            find(suction, "ActualVolumeFlowValue", "ActualLiqFlowValue"),
            find(discharge, "ActualVolumeFlowValue", "ActualLiqFlowValue"),
        )
        volume_flow = volume_flow_s * 3600.0 if volume_flow_s is not None else None

    mass_flow = first_value(
        find(suction, "mass_flow_kg_h"),
        find(discharge, "mass_flow_kg_h"),
    )
    if mass_flow is None:
        mass_flow_s = first_value(
            find(suction, "MassFlowValue"),
            find(discharge, "MassFlowValue"),
        )
        mass_flow = mass_flow_s * 3600.0 if mass_flow_s is not None else None

    props = {
        "density_kg_m3": density,
        "dynamic_viscosity_Pa_s": viscosity,
        "volume_flow_m3_h": volume_flow,
        "mass_flow_kg_h": mass_flow,
        # Vapor pressure is not exposed in the supplied stream dump.
        "vapor_pressure_kPa": first_value(
            find(suction, "vapor_pressure_kPa_abs", "vapour_pressure_kPa_abs",
                 "vapor_pressure_kPa", "vapour_pressure_kPa"),
            find(discharge, "vapor_pressure_kPa_abs", "vapour_pressure_kPa_abs",
                 "vapor_pressure_kPa", "vapour_pressure_kPa"),
        ),
        "temperature_C": first_value(
            find(suction, "temperature_C", "temperature_c", "TemperatureValue"),
            find(discharge, "temperature_C", "temperature_c", "TemperatureValue"),
        ),
        "suction_pressure_kPa": find(suction, "PressureValue"),
        "discharge_pressure_kPa": find(discharge, "PressureValue"),
    }
    print("\n--- HYSYS SUCTION STREAM ---")
    print(json.dumps(suction, indent=2, ensure_ascii=False, default=str))
    print("\n--- HYSYS DISCHARGE STREAM ---")
    print(json.dumps(discharge, indent=2, ensure_ascii=False, default=str))
    print("\nRecognised process properties:")
    print(json.dumps(props, indent=2, ensure_ascii=False))
    return suction_tag, discharge_tag, props


def get_hysys_data(pump_tag, suction_tag, discharge_tag):
    print("\nConnecting to HYSYS (READ-ONLY)...")
    try:
        return read_hysys(pump_tag, suction_tag, discharge_tag)
    except Exception as exc:
        print(f"HYSYS automatic reading failed: {exc}")
        print("Only unavailable process properties will be requested manually.")
        return suction_tag, discharge_tag, {}


def hysys_or_prompt(label, value, unit, required=True):
    if value is not None:
        print(f"{label} from HYSYS: {value:g} {unit}")
        if yes_no("Use this HYSYS value?", True):
            return value
    if required:
        return ask_float(f"{label} ({unit})")
    return ask_optional_float(f"{label} ({unit})")


# ---------------- vessel and piping data ----------------

def collect_vessel(title):
    print(f"\n--- {title} ---")
    tag = ask_text("Equipment tag")
    pressure = ask_float("Boundary pressure (kPa absolute)")
    elevation = ask_float("Elevation relative to pump centreline (m)")
    return {"tag": tag, "pressure": pressure, "elevation_m": elevation}


MATERIALS = {
    "carbon steel": "carbon_steel",
    "commercial steel": "commercial_steel",
    "stainless steel": "stainless_steel",
    "cast iron": "cast_iron",
    "pvc": "pvc",
    "hdpe": "hdpe",
    "copper": "copper",
    "concrete": "concrete",
    "smooth": "smooth",
}


def collect_line(title):
    print(f"\n--- {title} ---")
    length = ask_float("Straight pipe length (m)")
    id_mm = ask_float("Actual internal diameter / ID (mm)")
    material_raw = ask_text("Pipe material", "carbon steel").lower()
    material = MATERIALS.get(material_raw, material_raw.replace(" ", "_"))

    mode = choice(
        "Fittings data mode:",
        {
            "d": "Detailed: known total K",
            "e": "Estimate: equivalent length allowance",
            "n": "None: ignore fittings (lower-bound estimate)",
        },
        "e",
    )

    line = {
        "length_m": length,
        "inner_diameter_m": id_mm / 1000.0,
        "material": material,
        "fittings_mode": {"d": "detailed", "e": "estimate", "n": "none"}[mode],
    }
    if mode == "d":
        line["fittings_K_total"] = ask_float("Sum of known fitting K values")
        if yes_no("Are there additional unknown fittings to estimate?", False):
            line["unknown_fittings_equivalent_length_ratio"] = ask_float(
                "Unknown fittings Leq / straight length ratio", 0.5
            )
    elif mode == "e":
        line["estimated_equivalent_length_ratio"] = ask_float(
            "Equivalent length / straight length ratio", 0.5
        )
    return line


# ---------------- main workflow ----------------

def main():
    print("=" * 72)
    print("PROCESS PUMP HYDRAULIC AGENT")
    print("HYSYS process data | User vessel + piping data")
    print("READ-ONLY HYSYS - NO CASE WRITE / NO SAVE")
    print("=" * 72)

    pump_tag = ask_text("Pump tag", "P-001")
    suction_tag = ask_text("Suction stream tag", "100")
    discharge_tag = ask_text("Discharge stream tag", "101")

    st, dt, props = get_hysys_data(pump_tag, suction_tag, discharge_tag)

    print("\n--- Process properties: HYSYS first ---")
    density = hysys_or_prompt(
        "Liquid density", props.get("density_kg_m3"), "kg/m3"
    )
    viscosity = hysys_or_prompt(
        "Dynamic viscosity", props.get("dynamic_viscosity_Pa_s"), "Pa.s"
    )

    volume_flow = props.get("volume_flow_m3_h")
    if volume_flow is not None:
        volume_flow = hysys_or_prompt("Volume flow", volume_flow, "m3/h")
    else:
        mass_flow = hysys_or_prompt(
            "Mass flow", props.get("mass_flow_kg_h"), "kg/h", required=False
        )
        if mass_flow is not None:
            volume_flow = mass_flow / density
        else:
            volume_flow = ask_float("Volume flow (m3/h)")

    vapor_pressure = hysys_or_prompt(
        "Vapour pressure at operating temperature",
        props.get("vapor_pressure_kPa"),
        "kPa absolute",
        required=False,
    )

    source = collect_vessel("UPSTREAM VESSEL / SUCTION SOURCE")
    destination = collect_vessel("DOWNSTREAM VESSEL / DISCHARGE DESTINATION")
    suction_line = collect_line("SUCTION PIPING")
    discharge_line = collect_line("DISCHARGE PIPING")

    data = {
        "pump_tag": pump_tag,
        "pressure_unit": "kPa",
        "pressure_reference": "absolute",
        "density_kg_m3": density,
        "dynamic_viscosity_Pa_s": viscosity,
        "volume_flow_m3_s": volume_flow / 3600.0,
        "vapor_pressure": vapor_pressure,
        "suction_source": source,
        "discharge_destination": destination,
        "suction_line": suction_line,
        "discharge_line": discharge_line,
    }

    print("\n--- INPUT SUMMARY ---")
    print(json.dumps(data, indent=2, ensure_ascii=False))
    if not yes_no("Run preliminary hydraulic calculation?", True):
        print("Cancelled. HYSYS case was not modified or saved.")
        return

    report = calculate_process_pump(data)
    print("\n" + format_report(report))

    saved = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "hysys_read_only": True,
        "hysys_case_modified": False,
        "hysys_case_saved": False,
        "hysys_streams": {"suction": st, "discharge": dt},
        "input_data": data,
        "calculation_report": report,
    }
    RESULT_FILE.write_text(
        json.dumps(saved, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    print(f"\nResults saved: {RESULT_FILE}")
    print("HYSYS modified: NO | HYSYS saved: NO")


if __name__ == "__main__":
    main()
