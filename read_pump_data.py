
import os
import json
import pythoncom
import win32com.client


CASE_PATH = os.path.abspath("pump.hsc")


def safe_get(obj, prop):
    try:
        return getattr(obj, prop)
    except Exception as exc:
        return f"ERROR: {exc}"


def read_property(obj, prop):
    """Read a HYSYS property and preserve its raw value."""
    value = safe_get(obj, prop)

    if isinstance(value, str) and value.startswith("ERROR:"):
        return {"error": value}

    try:
        return {"value": float(value)}
    except (TypeError, ValueError):
        return {"raw": str(value)}


def inspect_variable(obj, prop):
    """
    Inspect the HYSYS variable object to discover
    how its value and units are exposed.
    """
    variable = safe_get(obj, prop)

    result = {"property": prop}

    if isinstance(variable, str):
        result["error"] = variable
        return result

    for name in ("Value", "Units", "Unit", "UnitString"):
        value = safe_get(variable, name)

        if not (
            isinstance(value, str)
            and value.startswith("ERROR:")
        ):
            result[name] = str(value)

    get_value = safe_get(variable, "GetValue")

    if not (
        isinstance(get_value, str)
        and get_value.startswith("ERROR:")
    ):
        result["GetValue_available"] = True

    return result


def main():
    pythoncom.CoInitialize()

    app = win32com.client.GetActiveObject(
        "HYSYS.Application"
    )

    case = app.SimulationCases.Open(CASE_PATH)
    flowsheet = case.Flowsheet

    streams = flowsheet.MaterialStreams
    operations = flowsheet.Operations

    inlet = streams.Item("100")
    outlet = streams.Item("101")
    pump = operations.Item("P-001")

    # Check pump connections.
    feed = safe_get(pump, "FeedStream")
    product = safe_get(pump, "ProductStream")

    print("\n========== PUMP CONNECTIONS ==========")
    print("Pump:", safe_get(pump, "name"))
    print("Feed stream:", safe_get(feed, "name"))
    print("Product stream:", safe_get(product, "name"))

    properties = [
        "PressureValue",
        "TemperatureValue",
        "MassFlowValue",
        "ActualVolumeFlowValue",
        "ActualLiqFlowValue",
        "MassDensityValue",
        "AvgLiqDensityValue",
        "ViscosityValue",
        "VapourFractionValue",
    ]

    results = {}

    for tag, stream in [
        ("100", inlet),
        ("101", outlet)
    ]:
        print(f"\n========== STREAM {tag} ==========")

        results[tag] = {}

        for prop in properties:
            data = read_property(stream, prop)
            results[tag][prop] = data

            print(f"{prop}: {data}")

        print("\n--- Variable inspection ---")

        results[tag]["variable_inspection"] = {}

        for prop in ("Pressure", "Temperature", "MassFlow"):
            info = inspect_variable(stream, prop)
            results[tag]["variable_inspection"][prop] = info
            print(info)

    # Save extracted data.
    with open(
        "pump_reading.json",
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            results,
            file,
            indent=4,
            ensure_ascii=False
        )

    print("\nData saved to pump_reading.json")


if __name__ == "__main__":
    main()
