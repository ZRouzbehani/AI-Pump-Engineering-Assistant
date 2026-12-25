import json
import os
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

from hysys_connector import HysysConnector, CASE_PATH


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-chat"

SYSTEM_PROMPT = """
You are a process engineering command parser for Aspen HYSYS.
Understand both English and Persian instructions.

Your task is ONLY to convert the user's request into valid JSON.
Do not calculate values. Do not invent missing values.

Supported operation:
1) calculate_scenarios:
   Calculate pump differential head for multiple requested discharge
   pressure scenarios WITHOUT changing the HYSYS case.

Return JSON only, using exactly one of these structures:

{
  "action": "calculate_scenarios",
  "pump_tag": "P-001",
  "parameter": "discharge_pressure",
  "values": [8, 12],
  "unit": "bar"
}

If required information is missing or ambiguous:
{
  "action": "clarification_required",
  "question": "..."
}

If unsupported:
{
  "action": "unsupported",
  "reason": "..."
}

Rules:
- "outlet pressure" and "discharge pressure" mean discharge_pressure.
- Preserve every requested scenario value.
- Do not treat suction pressure as discharge pressure.
- Default pump_tag to P-001 only when the user says "the pump" and no tag is specified.
- Default pressure unit to bar only when the user explicitly uses bar or the unit is unambiguous.
- This operation is read-only. Never request a HYSYS write or save.
- Do not add assumptions or extra JSON keys.
"""


def get_deepseek_client():
    if not DEEPSEEK_API_KEY:
        raise RuntimeError(
            "DEEPSEEK_API_KEY was not found. Add it to the .env file."
        )
    return OpenAI(
        api_key=DEEPSEEK_API_KEY,
        base_url=DEEPSEEK_BASE_URL,
    )


def parse_command(user_text):
    client = get_deepseek_client()

    response = client.chat.completions.create(
        model=DEEPSEEK_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_text},
        ],
        temperature=0,
        response_format={"type": "json_object"},
    )

    try:
        command = json.loads(response.choices[0].message.content)
    except (TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("DeepSeek did not return valid JSON.") from exc

    return validate_command(command)


def validate_command(command):
    if not isinstance(command, dict):
        raise ValueError("Invalid command format.")

    action = command.get("action")

    if action in {"clarification_required", "unsupported"}:
        return command

    if action != "calculate_scenarios":
        raise ValueError(f"Unsupported action: {action}")

    pump_tag = command.get("pump_tag", "P-001")
    parameter = command.get("parameter")
    unit = command.get("unit")
    values = command.get("values")

    if parameter != "discharge_pressure":
        raise ValueError("Only discharge_pressure scenarios are supported.")

    if unit not in {"bar", "kPa", "MPa", "psi"}:
        raise ValueError("Pressure unit must be bar, kPa, MPa, or psi.")

    if not isinstance(values, list) or len(values) < 2:
        raise ValueError("At least two scenario pressure values are required.")

    clean_values = []
    for value in values:
        if isinstance(value, bool):
            raise ValueError("Scenario pressure values must be numeric.")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("Scenario pressure values must be numeric.") from exc

        if number <= 0 or not (number < float("inf")):
            raise ValueError("Scenario pressures must be positive finite values.")
        clean_values.append(number)

    return {
        "action": "calculate_scenarios",
        "pump_tag": str(pump_tag),
        "parameter": "discharge_pressure",
        "values": clean_values,
        "unit": unit,
    }


def pressure_to_kpa(value, unit):
    factors = {
        "bar": 100.0,
        "kPa": 1.0,
        "MPa": 1000.0,
        "psi": 6.894757293168,
    }
    return value * factors[unit]


def calculate_pump_head_scenarios(
    connector,
    pump_tag,
    discharge_pressures,
    pressure_unit,
):
    """
    Read suction conditions from HYSYS and calculate alternative
    discharge-pressure cases without writing to HYSYS.
    Assumptions: elevation and velocity-head differences are negligible.
    """
    if connector.case is None:
        connector.open_case()

    connector.pump_tag = pump_tag
    feed_stream, product_stream = connector.get_connected_streams()

    suction = connector.read_stream(feed_stream)
    current_discharge = connector.read_stream(product_stream)
    pump = connector.read_pump()

    required = {
        "suction_pressure_kpa": suction.get("pressure_kpa"),
        "suction_density_kg_m3": suction.get("density_kg_m3"),
        "suction_volume_flow_m3_s": suction.get("volume_flow_m3_s"),
        "pump_efficiency_percent": pump.get("adiabatic_efficiency_raw"),
    }

    missing = [key for key, value in required.items() if value is None]
    if missing:
        raise RuntimeError(
            "Required HYSYS data is missing: " + ", ".join(missing)
        )

    ps_kpa = float(required["suction_pressure_kpa"])
    rho = float(required["suction_density_kg_m3"])
    q = float(required["suction_volume_flow_m3_s"])
    efficiency_percent = float(required["pump_efficiency_percent"])

    if rho <= 0:
        raise ValueError("Suction density must be greater than zero.")
    if q < 0:
        raise ValueError("Suction volume flow cannot be negative.")
    if not 0 < efficiency_percent <= 100:
        raise ValueError("Pump efficiency must be between 0 and 100 percent.")

    results = []

    for index, discharge_pressure in enumerate(discharge_pressures, start=1):
        pd_kpa = pressure_to_kpa(discharge_pressure, pressure_unit)

        if pd_kpa <= ps_kpa:
            raise ValueError(
                f"Scenario {index}: discharge pressure must be higher "
                "than suction pressure."
            )

        differential_pressure_kpa = pd_kpa - ps_kpa
        differential_pressure_pa = differential_pressure_kpa * 1000.0
        head_m = differential_pressure_pa / (rho * 9.80665)
        hydraulic_power_kw = q * differential_pressure_pa / 1000.0
        estimated_shaft_power_kw = (
            hydraulic_power_kw / (efficiency_percent / 100.0)
        )

        results.append({
            "case": index,
            "suction_pressure_kpa": ps_kpa,
            "discharge_pressure": discharge_pressure,
            "discharge_pressure_unit": pressure_unit,
            "discharge_pressure_kpa": pd_kpa,
            "differential_pressure_kpa": differential_pressure_kpa,
            "differential_head_m": head_m,
            "suction_density_kg_m3": rho,
            "suction_volume_flow_m3_h": q * 3600.0,
            "hydraulic_power_kw": hydraulic_power_kw,
            "estimated_shaft_power_kw": estimated_shaft_power_kw,
            "efficiency_percent": efficiency_percent,
        })

    return {
        "pump_tag": pump_tag,
        "feed_stream": feed_stream.Name,
        "product_stream": product_stream.Name,
        "current_suction_pressure_kpa": ps_kpa,
        "current_discharge_pressure_kpa": current_discharge.get(
            "pressure_kpa"
        ),
        "scenarios": results,
        "method": (
            "Differential pressure head = (Pdis - Psuc) / (rho * g). "
            "Elevation and velocity-head differences assumed negligible."
        ),
        "hysys_case_modified": False,
        "hysys_case_saved": False,
    }


def print_comparison(result):
    print("\n" + "=" * 76)
    print(f"PUMP SCENARIO COMPARISON - {result['pump_tag']}")
    print("=" * 76)
    print(
        f"{'Case':<10}{'Disch. P':>14}{'Delta P':>14}"
        f"{'Head (m)':>14}{'Shaft P (kW)':>16}"
    )
    print("-" * 76)

    for item in result["scenarios"]:
        pressure_text = (
            f"{item['discharge_pressure']:g} "
            f"{item['discharge_pressure_unit']}"
        )
        print(
            f"{item['case']:<10}"
            f"{pressure_text:>14}"
            f"{item['differential_pressure_kpa']:>14.2f}"
            f"{item['differential_head_m']:>14.2f}"
            f"{item['estimated_shaft_power_kw']:>16.3f}"
        )

    print("-" * 76)
    print("HYSYS case modified: NO")
    print("HYSYS case saved: NO")
    print("\nCalculation assumptions:")
    print(result["method"])
    print("=" * 76)


def main():
    print("HYSYS Pump Engineering Agent")
    print("Enter an English or Persian instruction.")
    print("Example: For pump P-001 calculate head at 8 and 12 bar discharge.")
    print("Type exit to quit.\n")

    connector = HysysConnector(
        case_path=CASE_PATH,
        pump_tag="P-001",
    )

    try:
        connector.connect()
        connector.open_case()

        while True:
            user_text = input("\nYou: ").strip()

            if user_text.lower() in {"exit", "quit"}:
                break
            if not user_text:
                continue

            try:
                command = parse_command(user_text)

                if command["action"] == "clarification_required":
                    print("Agent:", command.get("question", "Please clarify."))
                    continue

                if command["action"] == "unsupported":
                    print("Agent:", command.get("reason", "Unsupported request."))
                    continue

                result = calculate_pump_head_scenarios(
                    connector=connector,
                    pump_tag=command["pump_tag"],
                    discharge_pressures=command["values"],
                    pressure_unit=command["unit"],
                )

                print_comparison(result)

                output_path = BASE_DIR / "pump_scenario_results.json"
                with output_path.open("w", encoding="utf-8") as file:
                    json.dump(result, file, indent=4, ensure_ascii=False)

                print(f"\nResults saved to: {output_path}")

            except Exception as exc:
                print(f"\nERROR: {exc}")

    finally:
        connector.disconnect()


if __name__ == "__main__":
    main()
