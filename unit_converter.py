
def pressure_kpa_to_pa(value):
    return value * 1000.0


def pressure_pa_to_kpa(value):
    return value / 1000.0


def temperature_c_to_k(value):
    return value + 273.15


def temperature_k_to_c(value):
    return value - 273.15


def mass_flow_kg_s_to_kg_h(value):
    return value * 3600.0


def mass_flow_kg_h_to_kg_s(value):
    return value / 3600.0


def volume_flow_m3_s_to_m3_h(value):
    return value * 3600.0


def volume_flow_m3_h_to_m3_s(value):
    return value / 3600.0


def density_kg_m3(value):
    return value


def viscosity_cp_to_pa_s(value):
    return value * 0.001


def viscosity_pa_s_to_cp(value):
    return value * 1000.0


def pressure_difference_to_head(dp_pa, density):
    gravity = 9.80665
    return dp_pa / (density * gravity)
