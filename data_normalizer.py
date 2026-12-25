
import json
from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP


# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent

INPUT_FILE = BASE_DIR / "pump_extracted.json"
OUTPUT_FILE = BASE_DIR / "pump_normalized.json"

GRAVITY = 9.80665


# ============================================================
# ENGINEERING DISPLAY PRECISION
# ============================================================

PRECISION = {
    "pressure_kpa": 1,
    "temperature_c": 1,
    "mass_flow_kg_h": 1,
    "volume_flow_m3_h": 2,
    "density_kg_m3": 1,
    "differential_pressure_kpa": 1,
    "head_m": 2,
    "power_kw": 2,
    "efficiency_percent": 1,
}


# ============================================================
# ROUNDING FUNCTIONS
# ============================================================

def round_numeric(value, digits):

    if value is None:
        return None

    quantum = Decimal("1").scaleb(-digits)

    return float(
        Decimal(str(value)).quantize(
            quantum,
            rounding=ROUND_HALF_UP
        )
    )


def format_value(value, digits):

    if value is None:
        return None

    quantum = Decimal("1").scaleb(-digits)

    rounded = Decimal(str(value)).quantize(
        quantum,
        rounding=ROUND_HALF_UP
    )

    return f"{rounded:.{digits}f}"


# ============================================================
# LOAD RAW DATA
# ============================================================

def load_json(file_path):

    if not file_path.exists():
        raise FileNotFoundError(
            f"Input file not found: {file_path}"
        )

    with open(file_path, "r", encoding="utf-8") as file:
        return json.load(file)


# ============================================================
# CALCULATION DATA
# Full precision - SI units
# ============================================================

def build_calculation_data(raw):

    suction = raw["suction"]
    discharge = raw["discharge"]
    pump = raw["pump"]
    calculations = raw["calculations"]

    return {

        "pump_tag": pump["pump_tag"],

        "suction": {

            "pressure_pa":
                suction["pressure_kpa"] * 1000,

            "temperature_k":
                suction["temperature_c"] + 273.15,

            "mass_flow_kg_s":
                suction["mass_flow_kg_s"],

            "volume_flow_m3_s":
                suction["volume_flow_m3_s"],

            "density_kg_m3":
                suction["density_kg_m3"]
        },

        "discharge": {

            "pressure_pa":
                discharge["pressure_kpa"] * 1000,

            "temperature_k":
                discharge["temperature_c"] + 273.15,

            "mass_flow_kg_s":
                discharge["mass_flow_kg_s"],

            "volume_flow_m3_s":
                discharge["volume_flow_m3_s"],

            "density_kg_m3":
                discharge["density_kg_m3"]
        },

        "pump": {

            "efficiency_fraction":
                pump["adiabatic_efficiency_raw"] / 100,

            "head_value_raw":
                pump["head_value_raw"]
        },

        "results": {

            "differential_pressure_pa":
                calculations["differential_pressure_pa"],

            "differential_pressure_kpa":
                calculations["differential_pressure_kpa"],

            "total_head_m":
                calculations["total_head_m_estimated"],

            "hydraulic_power_kw":
                calculations["hydraulic_power_kw"],

            "total_power_kw":
                calculations["total_power_kw_estimated"]
        }
    }


# ============================================================
# PRESENTATION DATA
# Fixed decimal places for Datasheet
# ============================================================

def build_presentation_data(raw, calculation):

    suction = raw["suction"]
    discharge = raw["discharge"]
    pump = raw["pump"]
    results = calculation["results"]

    return {

        "pump_tag": pump["pump_tag"],

        "suction": {

            "stream_tag": suction["stream_tag"],

            "pressure_kpa": format_value(
                suction["pressure_kpa"],
                PRECISION["pressure_kpa"]
            ),

            "temperature_c": format_value(
                suction["temperature_c"],
                PRECISION["temperature_c"]
            ),

            "mass_flow_kg_h": format_value(
                suction["mass_flow_kg_s"] * 3600,
                PRECISION["mass_flow_kg_h"]
            ),

            "volume_flow_m3_h": format_value(
                suction["volume_flow_m3_s"] * 3600,
                PRECISION["volume_flow_m3_h"]
            ),

            "density_kg_m3": format_value(
                suction["density_kg_m3"],
                PRECISION["density_kg_m3"]
            )
        },

        "discharge": {

            "stream_tag": discharge["stream_tag"],

            "pressure_kpa": format_value(
                discharge["pressure_kpa"],
                PRECISION["pressure_kpa"]
            ),

            "temperature_c": format_value(
                discharge["temperature_c"],
                PRECISION["temperature_c"]
            ),

            "mass_flow_kg_h": format_value(
                discharge["mass_flow_kg_s"] * 3600,
                PRECISION["mass_flow_kg_h"]
            ),

            "volume_flow_m3_h": format_value(
                discharge["volume_flow_m3_s"] * 3600,
                PRECISION["volume_flow_m3_h"]
            ),

            "density_kg_m3": format_value(
                discharge["density_kg_m3"],
                PRECISION["density_kg_m3"]
            )
        },

        "pump": {

            "efficiency_percent": format_value(
                pump["adiabatic_efficiency_raw"],
                PRECISION["efficiency_percent"]
            )
        },

        "results": {

            "differential_pressure_kpa": format_value(
                results["differential_pressure_kpa"],
                PRECISION["differential_pressure_kpa"]
            ),

            "total_head_m": format_value(
                results["total_head_m"],
                PRECISION["head_m"]
            ),

            "hydraulic_power_kw": format_value(
                results["hydraulic_power_kw"],
                PRECISION["power_kw"]
            ),

            "total_power_kw": format_value(
                results["total_power_kw"],
                PRECISION["power_kw"]
            )
        }
    }


# ============================================================
# MAIN NORMALIZATION
# ============================================================

def normalize_pump_data(raw):

    calculation_data = build_calculation_data(raw)

    presentation_data = build_presentation_data(
        raw,
        calculation_data
    )

    return {

        "metadata": raw.get("metadata", {}),

        "raw_data": raw,

        "calculation_data": calculation_data,

        "presentation_data": presentation_data
    }


# ============================================================
# SAVE OUTPUT
# ============================================================

def save_json(data, file_path):

    with open(file_path, "w", encoding="utf-8") as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )


# ============================================================
# MAIN
# ============================================================

def main():

    print("Loading HYSYS extracted data...")

    raw_data = load_json(INPUT_FILE)

    print("Normalizing engineering data...")

    normalized_data = normalize_pump_data(raw_data)

    save_json(
        normalized_data,
        OUTPUT_FILE
    )

    print("\nNormalization completed successfully.")

    print("\nPRESENTATION DATA:\n")

    print(
        json.dumps(
            normalized_data["presentation_data"],
            indent=4,
            ensure_ascii=False
        )
    )

    print(f"\nOutput file: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
