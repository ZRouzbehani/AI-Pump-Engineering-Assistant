import json
import pythoncom
import win32com.client

from pathlib import Path
from datetime import datetime


GRAVITY = 9.80665
BASE_DIR = Path(__file__).resolve().parent
CASE_PATH = BASE_DIR / "pump.hsc"
OUTPUT_PATH = BASE_DIR / "pump_extracted.json"


class HysysConnector:
    """
    Aspen HYSYS V14 COM connector.

    Supported write requests:
      - pressure: Pressure.SetValue(value, unit)
      - temperature: Temperature.SetValue(value, unit)
      - mass_flow: MassFlow.SetValue(value, unit)
      - volume_flow: tries known HYSYS variable names and reports
        the available candidates if none is writable.

    IMPORTANT:
    - Test on a COPY of the HYSYS case.
    - HYSYS may reject a write when the stream variable is calculated
      by upstream equipment or another active specification.
    - This class does not save the case automatically.
    """

    WRITE_VARIABLES = {
        "pressure": {
            "attributes": ("Pressure",),
            "units": {"kPa", "bar", "MPa", "Pa", "psi"},
            "read_attribute": "PressureValue",
            "read_unit": "kPa",
        },
        "temperature": {
            "attributes": ("Temperature",),
            "units": {"C", "K", "F", "degC", "degF"},
            "read_attribute": "TemperatureValue",
            "read_unit": "C",
        },
        "mass_flow": {
            "attributes": ("MassFlow",),
            "units": {"kg/s", "kg/h", "tonne/h", "lb/h"},
            "read_attribute": "MassFlowValue",
            "read_unit": "kg/s",
        },
        "volume_flow": {
            "attributes": (
                "ActualVolumeFlow",
                "ActVolumeFlow",
                "ActualLiqFlow",
                "VolumeFlow",
            ),
            "units": {"m3/s", "m3/h", "L/s", "L/min"},
            "read_attribute": "ActualVolumeFlowValue",
            "read_unit": "m3/s",
        },
    }

    def __init__(self, case_path=CASE_PATH, pump_tag="P-001"):
        self.case_path = Path(case_path).resolve()
        self.pump_tag = pump_tag
        self.hysys = None
        self.case = None
        self.flowsheet = None
        self.pump = None
        self.feed_stream = None
        self.product_stream = None
        self.com_initialized = False

    def connect(self):
        if self.com_initialized:
            return

        pythoncom.CoInitialize()
        self.com_initialized = True

        if not self.case_path.exists():
            raise FileNotFoundError(f"Case file not found: {self.case_path}")

        try:
            self.hysys = win32com.client.Dispatch("HYSYS.Application")
            print("Connected to Aspen HYSYS.")
        except Exception as exc:
            raise RuntimeError(f"HYSYS connection failed: {exc}") from exc

    def open_case(self):
        if self.case is not None and self.flowsheet is not None:
            return

        if self.hysys is None:
            self.connect()

        try:
            self.case = self.hysys.SimulationCases.Open(str(self.case_path))
            self.flowsheet = self.case.Flowsheet
            print(f"Case opened: {self.case_path.name}")
        except Exception as exc:
            raise RuntimeError(f"Could not open case: {exc}") from exc

    @staticmethod
    def read_property(obj, property_name):
        try:
            value = getattr(obj, property_name)
            if value is None:
                return None
            return float(value)
        except Exception:
            return None

    def get_stream(self, stream_tag):
        self.open_case()
        try:
            return self.flowsheet.MaterialStreams.Item(str(stream_tag))
        except Exception as exc:
            raise RuntimeError(
                f"Material stream '{stream_tag}' was not found: {exc}"
            ) from exc

    def get_pump(self):
        self.open_case()
        try:
            self.pump = self.flowsheet.Operations.Item(self.pump_tag)
            return self.pump
        except Exception as exc:
            raise RuntimeError(f"Pump '{self.pump_tag}' was not found: {exc}") from exc

    def get_connected_streams(self):
        pump = self.get_pump()
        try:
            self.feed_stream = self.get_stream(pump.FeedStream.Name)
            self.product_stream = self.get_stream(pump.ProductStream.Name)
            return self.feed_stream, self.product_stream
        except Exception as exc:
            raise RuntimeError(f"Could not identify pump streams: {exc}") from exc

    def read_stream(self, stream):
        return {
            "stream_tag": stream.Name,
            "pressure_kpa": self.read_property(stream, "PressureValue"),
            "temperature_c": self.read_property(stream, "TemperatureValue"),
            "mass_flow_kg_s": self.read_property(stream, "MassFlowValue"),
            "volume_flow_m3_s": self.read_property(
                stream, "ActualVolumeFlowValue"
            ),
            "actual_liquid_flow_m3_s": self.read_property(
                stream, "ActualLiqFlowValue"
            ),
            "density_kg_m3": self.read_property(stream, "MassDensityValue"),
            "average_liquid_density_raw": self.read_property(
                stream, "AvgLiqDensityValue"
            ),
            "viscosity_raw": self.read_property(stream, "ViscosityValue"),
            "vapor_fraction": self.read_property(stream, "VapourFractionValue"),
        }

    def read_pump(self):
        if self.pump is None:
            self.get_pump()
        return {
            "pump_tag": self.pump_tag,
            "feed_pressure_raw": self.read_property(
                self.pump, "FeedPressureValue"
            ),
            "product_pressure_raw": self.read_property(
                self.pump, "ProductPressureValue"
            ),
            "head_value_raw": self.read_property(self.pump, "HeadValue"),
            "adiabatic_efficiency_raw": self.read_property(
                self.pump, "AdiabaticEfficiencyValue"
            ),
            "mass_flow_raw": self.read_property(self.pump, "MassFlowValue"),
            "volume_flow_raw": self.read_property(self.pump, "VolumeFlowValue"),
        }

    @staticmethod
    def _get_solver(case):
        try:
            return case.Solver
        except Exception:
            return None

    def _set_solver_state(self, can_solve):
        solver = self._get_solver(self.case)
        if solver is None:
            return None, None
        try:
            old_state = bool(solver.CanSolve)
            solver.CanSolve = bool(can_solve)
            return solver, old_state
        except Exception as exc:
            raise RuntimeError(f"Could not change HYSYS Solver state: {exc}") from exc

    @staticmethod
    def _get_variable(stream, candidates):
        errors = []
        for attribute in candidates:
            try:
                variable = getattr(stream, attribute)
                if variable is not None and hasattr(variable, "SetValue"):
                    return attribute, variable
                errors.append(f"{attribute}: no SetValue method")
            except Exception as exc:
                errors.append(f"{attribute}: {exc}")
        raise RuntimeError(
            "No writable HYSYS variable was found. Tried: "
            + "; ".join(errors)
            + ". Use inspect_stream_variables() to inspect the COM object."
        )

    def inspect_stream_variables(self, stream_tag):
        """Diagnostic only; does not change the case."""
        stream = self.get_stream(stream_tag)
        result = {}
        for name in (
            "Pressure", "Temperature", "MassFlow",
            "ActualVolumeFlow", "ActVolumeFlow",
            "ActualLiqFlow", "VolumeFlow",
        ):
            try:
                variable = getattr(stream, name)
                result[name] = {
                    "exists": True,
                    "has_SetValue": hasattr(variable, "SetValue"),
                    "has_GetValue": hasattr(variable, "GetValue"),
                    "type": str(type(variable)),
                }
            except Exception as exc:
                result[name] = {"exists": False, "error": str(exc)}
        return result

    def set_stream_parameter(
        self,
        stream_tag,
        parameter,
        value,
        unit,
        run_solver=True,
        tolerance=1e-5,
    ):
        """
        Write one stream variable, optionally solve, then read it back.

        parameter: pressure | temperature | mass_flow | volume_flow
        """
        self.open_case()

        parameter = str(parameter).strip().lower()
        if parameter not in self.WRITE_VARIABLES:
            raise ValueError(
                f"Unsupported parameter '{parameter}'. "
                f"Allowed: {', '.join(self.WRITE_VARIABLES)}"
            )

        spec = self.WRITE_VARIABLES[parameter]
        unit = str(unit).strip()

        if unit not in spec["units"]:
            raise ValueError(
                f"Unsupported unit '{unit}' for {parameter}. "
                f"Allowed: {', '.join(sorted(spec['units']))}"
            )

        try:
            value = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("The requested value must be numeric.") from exc

        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("The requested value must be finite.")

        if parameter in ("pressure", "mass_flow", "volume_flow") and value < 0:
            raise ValueError(f"{parameter} cannot be negative.")

        stream = self.get_stream(stream_tag)
        old_value = None

        # Read the current value in the requested unit when possible.
        variable_name = None
        variable = None
        variable_name, variable = self._get_variable(
            stream, spec["attributes"]
        )

        try:
            old_value = float(variable.GetValue(unit))
        except Exception:
            old_value = self.read_property(stream, spec["read_attribute"])

        solver, old_solver_state = self._set_solver_state(False)

        try:
            variable.SetValue(value, unit)
        except Exception as exc:
            raise RuntimeError(
                f"HYSYS rejected writing {parameter} on stream "
                f"'{stream_tag}' using {variable_name}.SetValue"
                f"({value}, '{unit}'). The variable may be calculated "
                f"or the COM unit/property may differ. Original error: {exc}"
            ) from exc
        finally:
            if solver is not None and old_solver_state is not None:
                try:
                    solver.CanSolve = old_solver_state if not run_solver else True
                except Exception as exc:
                    raise RuntimeError(
                        f"Could not restore/run HYSYS Solver: {exc}"
                    ) from exc

        if run_solver and solver is None:
            # Solver object unavailable: still attempt read-back.
            pass

        # Read back in the same unit. This confirms the API value, not
        # necessarily that the entire flowsheet has converged.
        try:
            actual_value = float(variable.GetValue(unit))
        except Exception:
            actual_value = self.read_property(stream, spec["read_attribute"])

        if actual_value is None:
            raise RuntimeError(
                f"Write was sent, but read-back of {parameter} failed."
            )

        verified = abs(actual_value - value) <= max(
            tolerance, abs(value) * tolerance
        )

        return {
            "stream_tag": str(stream_tag),
            "parameter": parameter,
            "requested_value": value,
            "requested_unit": unit,
            "old_value": old_value,
            "actual_value": actual_value,
            "actual_unit": unit,
            "variable_used": variable_name,
            "verified": verified,
            "solver_run_requested": bool(run_solver),
            "timestamp": datetime.now().isoformat(),
            "status": "success" if verified else "readback_mismatch",
        }

    def set_stream_pressure(self, stream_tag, value, unit="bar", **kwargs):
        return self.set_stream_parameter(
            stream_tag, "pressure", value, unit, **kwargs
        )

    def set_stream_temperature(self, stream_tag, value, unit="C", **kwargs):
        return self.set_stream_parameter(
            stream_tag, "temperature", value, unit, **kwargs
        )

    def set_stream_mass_flow(self, stream_tag, value, unit="kg/h", **kwargs):
        return self.set_stream_parameter(
            stream_tag, "mass_flow", value, unit, **kwargs
        )

    def set_stream_volume_flow(self, stream_tag, value, unit="m3/h", **kwargs):
        return self.set_stream_parameter(
            stream_tag, "volume_flow", value, unit, **kwargs
        )

    @staticmethod
    def calculate_pump_parameters(suction, discharge, pump):
        required = (
            suction["pressure_kpa"],
            discharge["pressure_kpa"],
            suction["density_kg_m3"],
            suction["volume_flow_m3_s"],
            pump["adiabatic_efficiency_raw"],
        )
        if any(value is None for value in required):
            raise ValueError("Missing required data for pump calculations.")

        ps = suction["pressure_kpa"] * 1000.0
        pd = discharge["pressure_kpa"] * 1000.0
        rho = suction["density_kg_m3"]
        q = suction["volume_flow_m3_s"]
        efficiency_percent = pump["adiabatic_efficiency_raw"]

        if rho <= 0 or q < 0:
            raise ValueError("Invalid density or volume flow.")
        if not 0 < efficiency_percent <= 100:
            raise ValueError("Pump efficiency must be between 0 and 100%.")
        dp = pd - ps
        if dp < 0:
            raise ValueError("Discharge pressure is lower than suction pressure.")

        pressure_head = dp / (rho * GRAVITY)
        hydraulic_power = q * dp / 1000.0
        total_power = hydraulic_power / (efficiency_percent / 100.0)

        return {
            "differential_pressure_pa": dp,
            "differential_pressure_kpa": dp / 1000.0,
            "pressure_head_m": pressure_head,
            "total_head_m_estimated": pressure_head,
            "hydraulic_power_kw": hydraulic_power,
            "efficiency_percent": efficiency_percent,
            "total_power_kw_estimated": total_power,
            "calculation_assumptions": [
                "Suction density used for pressure head.",
                "Velocity head correction assumed negligible.",
                "Elevation difference assumed negligible.",
                "Pump efficiency interpreted as percent.",
                "Power calculated from actual suction volume flow.",
            ],
        }

    def extract_all_data(self):
        self.get_connected_streams()
        suction = self.read_stream(self.feed_stream)
        discharge = self.read_stream(self.product_stream)
        pump = self.read_pump()
        calculations = self.calculate_pump_parameters(
            suction, discharge, pump
        )
        return {
            "metadata": {
                "case_file": self.case_path.name,
                "pump_tag": self.pump_tag,
                "software": "Aspen HYSYS V14",
                "extraction_time": datetime.now().isoformat(),
                "pressure_unit": "kPa",
                "temperature_unit": "degC",
                "mass_flow_unit": "kg/s",
                "volume_flow_unit": "m3/s",
                "density_unit": "kg/m3",
            },
            "pump": pump,
            "suction": suction,
            "discharge": discharge,
            "calculations": calculations,
        }

    @staticmethod
    def save_json(data, output_path=OUTPUT_PATH):
        output_path = Path(output_path)
        with output_path.open("w", encoding="utf-8") as file:
            json.dump(data, file, indent=4, ensure_ascii=False)
        print(f"JSON saved: {output_path}")

    def disconnect(self):
        self.feed_stream = None
        self.product_stream = None
        self.pump = None
        self.flowsheet = None
        self.case = None
        self.hysys = None
        if self.com_initialized:
            pythoncom.CoUninitialize()
            self.com_initialized = False


def main():
    connector = HysysConnector(CASE_PATH, pump_tag="P-001")
    try:
        connector.connect()
        connector.open_case()

        print("\nHYSYS stream write test")
        print("1. Set pressure")
        print("2. Set temperature")
        print("3. Set mass flow")
        print("4. Set volume flow")
        choice = input("Select (1-4), or Enter to extract only: ").strip()

        if choice in {"1", "2", "3", "4"}:
            stream_tag = input("Stream tag: ").strip()
            value = float(input("New value: ").strip())
            defaults = {
                "1": ("pressure", "bar"),
                "2": ("temperature", "C"),
                "3": ("mass_flow", "kg/h"),
                "4": ("volume_flow", "m3/h"),
            }
            parameter, default_unit = defaults[choice]
            unit = input(f"Unit [{default_unit}]: ").strip() or default_unit

            print(
                "\nWARNING: This changes the open HYSYS case in memory. "
                "Use a COPY of pump.hsc. The case will not be saved."
            )
            confirm = input("Type YES to apply: ").strip()
            if confirm != "YES":
                print("Cancelled.")
                return

            result = connector.set_stream_parameter(
                stream_tag=stream_tag,
                parameter=parameter,
                value=value,
                unit=unit,
                run_solver=True,
            )
            print(json.dumps(result, indent=4, ensure_ascii=False))

        data = connector.extract_all_data()
        connector.save_json(data)
        print("\nExtraction completed.")

    except Exception as exc:
        print(f"\nERROR: {exc}")
        try:
            if connector.flowsheet is not None:
                stream_tag = input(
                    "For COM diagnosis, enter stream tag (or Enter to skip): "
                ).strip()
                if stream_tag:
                    print(json.dumps(
                        connector.inspect_stream_variables(stream_tag),
                        indent=4,
                        ensure_ascii=False,
                    ))
        except Exception:
            pass
    finally:
        connector.disconnect()


if __name__ == "__main__":
    main()
