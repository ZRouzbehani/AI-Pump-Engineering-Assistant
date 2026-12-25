
from unit_converter import (
    pressure_kpa_to_pa,
    pressure_pa_to_kpa,
    mass_flow_kg_s_to_kg_h,
    pressure_difference_to_head
)


def calculate_pump_differential(
    suction_pressure_kpa,
    discharge_pressure_kpa,
    suction_density_kg_m3
):
    suction_pressure_pa = pressure_kpa_to_pa(
        suction_pressure_kpa
    )

    discharge_pressure_pa = pressure_kpa_to_pa(
        discharge_pressure_kpa
    )

    differential_pressure_pa = (
        discharge_pressure_pa - suction_pressure_pa
    )

    differential_pressure_kpa = pressure_pa_to_kpa(
        differential_pressure_pa
    )

    pressure_head_m = pressure_difference_to_head(
        differential_pressure_pa,
        suction_density_kg_m3
    )

    return {
        "suction_pressure_Pa": suction_pressure_pa,
        "discharge_pressure_Pa": discharge_pressure_pa,
        "differential_pressure_Pa": differential_pressure_pa,
        "differential_pressure_kPa": differential_pressure_kpa,
        "differential_pressure_bar": differential_pressure_pa / 100000,
        "pressure_head_difference_m": pressure_head_m
    }


if __name__ == "__main__":

    result = calculate_pump_differential(
        suction_pressure_kpa=100,
        discharge_pressure_kpa=800,
        suction_density_kg_m3=996.888575
    )

    for key, value in result.items():
        print(f"{key}: {value}")
