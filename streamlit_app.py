# -*- coding: utf-8 -*-
"""Process Pump Agent - Streamlit UI with hydraulic dashboard and conversational pump assistant.

Run:
    streamlit run streamlit_app.py

Project files:
    hysys_connector.py
    process_pump_calculations.py
    deepseek_client.py
"""
from __future__ import annotations

import io
import json
import math
from pathlib import Path
from typing import Any

import streamlit as st

ROOT = Path(__file__).resolve().parent
UPLOAD_DIR = ROOT / "uploaded_cases"
UPLOAD_DIR.mkdir(exist_ok=True)
G = 9.80665

# ----------------------------- Helpers --------------------------------------
def num(d, keys):
    if not isinstance(d, dict):
        return None
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)) and math.isfinite(float(v)):
            return float(v)
    return None


def make_connector(case_path):
    import hysys_connector as hc
    last = None
    for cname in ("HysysConnector", "HYSYSConnector", "HysysConnection"):
        cls = getattr(hc, cname, None)
        if cls is None:
            continue
        for args, kwargs in (((case_path,), {}), ((), {"case_path": case_path}),
                             ((), {"file_path": case_path}), ((), {})):
            try:
                obj = cls(*args, **kwargs)
                if not args and not kwargs:
                    for mname in ("open_case", "load_case", "open", "connect"):
                        m = getattr(obj, mname, None)
                        if callable(m):
                            try:
                                m(case_path)
                                break
                            except TypeError:
                                try:
                                    m()
                                    break
                                except Exception:
                                    pass
                            except Exception:
                                pass
                return obj
            except Exception as e:
                last = e
    raise RuntimeError(f"Could not initialize HYSYS connector: {last or 'No supported class found'}")


def read_stream(conn, tag):
    errors = []
    # Support the project's HysysConnector API: get_stream(tag), then read_stream(COM object).
    if callable(getattr(conn, "get_stream", None)):
        try:
            stream = conn.get_stream(tag)
            if callable(getattr(conn, "read_stream", None)):
                value = conn.read_stream(stream)
                if isinstance(value, dict):
                    return value
        except Exception as e:
            errors.append(f"get_stream/read_stream: {e}")
    for name in ("read_stream_data", "get_stream_data", "read_stream", "get_stream"):
        fn = getattr(conn, name, None)
        if callable(fn):
            try:
                value = fn(tag)
                if isinstance(value, dict):
                    return value
                if hasattr(value, "__dict__"):
                    return vars(value)
            except Exception as e:
                errors.append(f"{name}: {e}")
    raise RuntimeError(f"Could not read stream {tag}. " + " | ".join(errors))


def map_props(s, d):
    rho = num(s, ("MassDensityValue", "density_kg_m3", "liquid_density_kg_m3"))
    visc_cp = num(s, ("ViscosityValue", "viscosity_raw", "viscosity_cP", "dynamic_viscosity_cP"))
    visc = visc_cp / 1000 if visc_cp is not None else num(s, ("dynamic_viscosity_Pa_s", "viscosity_Pa_s"))
    q = num(s, ("ActualVolumeFlowValue", "ActualLiqFlowValue", "volume_flow_m3_s"))
    if q is None:
        qh = num(s, ("volume_flow_m3_h", "volumetric_flow_m3_h"))
        q = qh / 3600 if qh is not None else None
    return {
        "density": rho, "viscosity": visc, "flow": q,
        "temperature": num(s, ("TemperatureValue", "temperature_C", "temperature_c")),
        "p_suction": num(s, ("PressureValue", "pressure_kPa_abs")),
        "p_discharge": num(d, ("PressureValue", "pressure_kPa_abs")),
        "vapor_pressure": num(s, ("VaporPressureValue", "VapourPressureValue",
                                  "vapor_pressure_kPa_abs", "vapour_pressure_kPa_abs")),
    }


def show(v, digits=3, suffix=""):
    try:
        if v is None or not math.isfinite(float(v)):
            return "—"
        return f"{float(v):,.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return "—"


def normalize_key(value):
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def walk_dict(obj, path=""):
    if isinstance(obj, dict):
        for key, value in obj.items():
            current = f"{path}.{key}" if path else str(key)
            yield normalize_key(key), value, current
            yield from walk_dict(value, current)
    elif isinstance(obj, (list, tuple)):
        for i, value in enumerate(obj):
            yield from walk_dict(value, f"{path}[{i}]")


def find_result_value(result, aliases):
    wanted = {normalize_key(x) for x in aliases}
    entries = list(walk_dict(result))
    for key, value, path in entries:
        if key in wanted and isinstance(value, (int, float)) and math.isfinite(float(value)):
            return float(value), path
    for key, value, path in entries:
        if any(alias in key for alias in wanted) and isinstance(value, (int, float)) and math.isfinite(float(value)):
            return float(value), path
    return None, None


def get_metric(result, aliases):
    return find_result_value(result, aliases)[0]


def safe_json(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False, default=str)


def make_excel_bytes(export_data):
    try:
        import pandas as pd
    except ImportError as e:
        raise RuntimeError("Install pandas and openpyxl to create Excel files.") from e
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.json_normalize(export_data.get("input", {}), sep=".").to_excel(writer, sheet_name="Inputs", index=False)
        pd.json_normalize(export_data.get("result", {}), sep=".").to_excel(writer, sheet_name="Calculation Results", index=False)
        pd.DataFrame(export_data.get("dashboard_metrics", [])).to_excel(writer, sheet_name="Dashboard Summary", index=False)
    buffer.seek(0)
    return buffer.getvalue()


def make_pdf_bytes(pump_tag, metrics, report_text):
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Preformatted
    except ImportError as e:
        raise RuntimeError("Install reportlab to create PDF reports.") from e
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=34, leftMargin=34, topMargin=34, bottomMargin=34)
    styles = getSampleStyleSheet()
    story = [Paragraph(f"Pump Hydraulic Calculation Report - {pump_tag}", styles["Title"]), Spacer(1, 12)]
    rows = [["Parameter", "Calculated value"]] + [[m["name"], m["value"]] for m in metrics]
    table = Table(rows, colWidths=[260, 230], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#20364F")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D5DDE5")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F6F9")]),
        ("PADDING", (0, 0), (-1, -1), 7),
    ]))
    story += [table, Spacer(1, 16), Paragraph("Calculation report", styles["Heading2"]),
              Preformatted(report_text or "No formatted report available.", styles["Code"])]
    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()


# ----------------------------- Page setup -----------------------------------
st.set_page_config(page_title="Pump Process Agent", page_icon="⚙️", layout="wide",
                   initial_sidebar_state="expanded")
st.markdown("""
<style>
.block-container {padding-top:1.5rem;padding-bottom:2.5rem;}
div[data-testid="stMetric"] {background:#F4F7FA;border:1px solid #E1E7EE;padding:14px 16px;border-radius:12px;min-height:112px;}
div[data-testid="stMetricLabel"] p {font-size:.88rem;color:#526273;}
div[data-testid="stMetricValue"] {font-size:1.65rem;color:#14283D;}
.section-note {color:#64748b;font-size:.88rem;}
</style>
""", unsafe_allow_html=True)
st.title("Pump Process Agent")
st.caption("HYSYS process data extraction, conversational pump data entry, hydraulic calculations, and engineering reports.")

for key, default in {
    "case_path": None, "props": None, "raw": None, "hysys_error": None,
    "result": None, "input_data": None, "assistant_pending": None,
    "assistant_history": [], "assistant_messages": [],
    "assistant_text": "", "pump_tag_value": "",
    "proc_density": None, "proc_viscosity": None, "proc_flow_m3h": None,
    "proc_temperature": None, "proc_vapor_pressure": None,
    "src_tag": "", "src_pressure": None, "src_elevation": None,
    "dst_tag": "", "dst_pressure": None, "dst_elevation": None,
    "suc_len": None, "suc_id": None, "suc_mat": None, "suc_mode": None,
    "suc_ratio": None, "suc_k": None, "suc_extra": None,
    "dis_len": None, "dis_id": None, "dis_mat": None, "dis_mode": None,
    "dis_ratio": None, "dis_k": None, "dis_extra": None,
}.items():
    if key not in st.session_state:
        st.session_state[key] = default

# Apply a reviewed assistant patch before widgets are instantiated. This avoids
# Streamlit's restriction on changing widget state after the widget is rendered.
if st.session_state.assistant_pending and st.session_state.get("assistant_apply_now"):
    _patch = st.session_state.assistant_pending.get("patch", {})
    _field_map = {
        "process": {
            "density_kg_m3": "proc_density",
            "dynamic_viscosity_Pa_s": "proc_viscosity",
            "volume_flow_m3_h": "proc_flow_m3h",
            "temperature_C": "proc_temperature",
            "vapor_pressure_kPa_abs": "proc_vapor_pressure",
        },
        "vessels": {
            "suction_source_tag": "src_tag",
            "suction_source_pressure_kPa_abs": "src_pressure",
            "suction_source_elevation_m": "src_elevation",
            "discharge_destination_tag": "dst_tag",
            "discharge_destination_pressure_kPa_abs": "dst_pressure",
            "discharge_destination_elevation_m": "dst_elevation",
        },
        "piping": {
            "suction_length_m": "suc_len", "suction_inner_diameter_mm": "suc_id",
            "suction_material": "suc_mat", "suction_fittings_mode": "suc_mode",
            "suction_equivalent_length_ratio": "suc_ratio",
            "suction_fittings_K_total": "suc_k",
            "suction_unknown_fittings_ratio": "suc_extra",
            "discharge_length_m": "dis_len", "discharge_inner_diameter_mm": "dis_id",
            "discharge_material": "dis_mat", "discharge_fittings_mode": "dis_mode",
            "discharge_equivalent_length_ratio": "dis_ratio",
            "discharge_fittings_K_total": "dis_k",
            "discharge_unknown_fittings_ratio": "dis_extra",
        },
    }
    for _group, _values in _patch.items():
        for _field, _value in (_values or {}).items():
            _target = _field_map.get(_group, {}).get(_field)
            if _target and _value is not None:
                st.session_state[_target] = _value
    st.session_state.assistant_pending = None
    st.session_state.assistant_apply_now = False
    st.session_state.result = None

# ----------------------------- 1. HYSYS -------------------------------------
with st.expander("1. HYSYS Case and Stream Data", expanded=True):
    upload = st.file_uploader("Upload HYSYS case (.hsc)", type=["hsc"])
    if upload is not None:
        saved = UPLOAD_DIR / Path(upload.name).name
        saved.write_bytes(upload.getvalue())
        st.session_state.case_path = str(saved)
        st.caption(f"Selected file: {saved.name}")
    if st.session_state.case_path:
        st.success("HYSYS file uploaded. Enter the equipment and stream tags for this case.")
        c1, c2, c3 = st.columns(3)
        suction_tag = c1.text_input("Suction stream tag", value="", key="hysys_suction_tag")
        discharge_tag = c2.text_input("Discharge stream tag", value="", key="hysys_discharge_tag")
        pump_tag = c3.text_input("Pump tag", value="", key="hysys_pump_tag")
        st.session_state.pump_tag_value = pump_tag
    else:
        st.info("Upload a HYSYS case first. Stream and pump tag fields will appear after upload.")
        suction_tag = discharge_tag = pump_tag = ""
        pump_tag = st.session_state.get("pump_tag_value", "")
    if st.button("Open Case in HYSYS and Read Streams", type="primary",
                 disabled=not st.session_state.case_path or not suction_tag.strip() or not discharge_tag.strip(), use_container_width=True):
        try:
            with st.spinner("Opening case and reading streams..."):
                conn = make_connector(st.session_state.case_path)
                # Ensure COM connection/case is initialized for the supplied connector implementation.
                if callable(getattr(conn, "connect", None)):
                    conn.connect()
                if callable(getattr(conn, "open_case", None)):
                    conn.open_case()
                s = read_stream(conn, suction_tag.strip())
                d = read_stream(conn, discharge_tag.strip())
                st.session_state.raw = {"suction": s, "discharge": d}
                st.session_state.props = map_props(s, d)
                _hp = st.session_state.props
                for _key, _value in {
                    "proc_density": _hp.get("density"),
                    "proc_viscosity": _hp.get("viscosity"),
                    "proc_flow_m3h": (_hp.get("flow") * 3600 if _hp.get("flow") is not None else None),
                    "proc_temperature": _hp.get("temperature"),
                    "proc_vapor_pressure": _hp.get("vapor_pressure"),
                    "src_pressure": _hp.get("p_suction"),
                    "dst_pressure": _hp.get("p_discharge"),
                }.items():
                    if _value is not None:
                        st.session_state[_key] = float(_value)
                st.session_state.hysys_error = None
                st.session_state.result = None
        except Exception as e:
            st.session_state.hysys_error = str(e)
    if st.session_state.hysys_error:
        st.error(st.session_state.hysys_error)
    p = st.session_state.props or {}
    if p:
        st.success("HYSYS stream data read successfully.")
        available_metrics = []
        if p.get("density") is not None:
            available_metrics.append(("Liquid density", f"{show(p.get('density'), 2)} kg/m³"))
        if p.get("viscosity") is not None:
            available_metrics.append(("Viscosity", f"{show(p.get('viscosity'), 6)} Pa·s"))
        q = p.get("flow")
        if q is not None:
            available_metrics.append(("Flow rate", f"{show(q * 3600, 3)} m³/h"))
        if p.get("temperature") is not None:
            available_metrics.append(("Temperature", f"{show(p.get('temperature'), 2)} °C"))
        if p.get("p_suction") is not None:
            available_metrics.append(("Suction pressure", f"{show(p.get('p_suction'), 1)} kPa abs"))
        if p.get("p_discharge") is not None:
            available_metrics.append(("Discharge pressure", f"{show(p.get('p_discharge'), 1)} kPa abs"))
        if available_metrics:
            cols = st.columns(min(len(available_metrics), 4))
            for i, (label, value) in enumerate(available_metrics):
                cols[i % len(cols)].metric(label, value)
        with st.expander("Raw HYSYS stream data"):
            st.json(st.session_state.raw)

# ----------------------------- 2. Process properties ------------------------
st.divider()
st.subheader("2. Process Data")
st.caption("Values are prefilled from HYSYS when available. Confirm units and property values.")
p = st.session_state.props or {}
a, b, c, d = st.columns(4)
rho = a.number_input("Liquid density (kg/m³)", min_value=0.001, step=0.1, key="proc_density")
mu = b.number_input("Dynamic viscosity (Pa·s)", min_value=0.000001, step=0.00001, format="%.6f", key="proc_viscosity")
q_m3h = c.number_input("Volume flow (m³/h)", min_value=0.0001, step=0.1, key="proc_flow_m3h")
temp = d.number_input("Temperature (°C)", step=0.1, key="proc_temperature")
if st.session_state.proc_vapor_pressure is None:
    st.warning("Vapor pressure is not available from HYSYS. Enter a verified value from the property package or a trusted fluid-property source.")
vp = st.number_input("Vapor pressure (kPa absolute)", min_value=0.0, step=0.01,
                     help="Enter the liquid vapor pressure at the operating temperature.", key="proc_vapor_pressure")

# ----------------------------- 3. Vessels -----------------------------------
st.divider()
st.subheader("3. Vessel Data")
left, right = st.columns(2)
with left:
    st.markdown("**Suction source**")
    src_tag = st.text_input("Source equipment tag", key="src_tag")
    src_p = st.number_input("Source pressure (kPa absolute)", min_value=0.0, step=1.0, key="src_pressure")
    src_z = st.number_input("Liquid level elevation from pump centerline (m)", step=0.1, key="src_elevation")
with right:
    st.markdown("**Discharge destination**")
    dst_tag = st.text_input("Destination equipment tag", key="dst_tag")
    dst_p = st.number_input("Destination pressure (kPa absolute)", min_value=0.0, step=1.0, key="dst_pressure")
    dst_z = st.number_input("Liquid level elevation from pump centerline (m)", step=0.1, key="dst_elevation")

# ----------------------------- 4. Piping ------------------------------------
st.divider()
st.subheader("4. Piping Data")
materials = ["carbon_steel", "stainless_steel", "cast_iron", "ductile_iron", "PVC", "HDPE", "copper"]
modes = ["estimate", "detailed", "none"]

def pipe_form(title, key):
    st.markdown(f"**{title}**")
    x, y = st.columns(2)
    length = x.number_input("Straight length (m)", min_value=0.0, step=1.0, key=key+"_len")
    diameter = y.number_input("Actual internal diameter (mm)", min_value=0.1, step=0.5, key=key+"_id")
    x, y = st.columns(2)
    material = x.selectbox("Pipe material", materials, index=None, placeholder="Select material", key=key+"_mat")
    mode = y.selectbox("Fittings method", modes, index=None, placeholder="Select method", key=key+"_mode")
    ratio = kval = extra = 0.0
    if mode == "estimate":
        ratio = st.number_input("Equivalent length allowance (Le/L)", min_value=0.0, step=0.1, key=key+"_ratio")
    elif mode == "detailed":
        x, y = st.columns(2)
        kval = x.number_input("Known total fitting K", min_value=0.0, step=0.1, key=key+"_k")
        extra = y.number_input("Unknown fittings allowance (Le/L)", min_value=0.0, step=0.1, key=key+"_extra")
    return {"length_m": length, "inner_diameter_m": diameter / 1000 if diameter is not None else None, "material": material,
            "fittings_mode": mode, "estimated_equivalent_length_ratio": ratio,
            "fittings_K_total": kval, "unknown_fittings_equivalent_length_ratio": extra}

x, y = st.columns(2)
with x:
    suction_line = pipe_form("Suction line", "suc")
with y:
    discharge_line = pipe_form("Discharge line", "dis")

# ----------------------------- 5. Calculate ---------------------------------
st.divider()
st.subheader("5. Calculate")
pump_tag = pump_tag or st.session_state.get("pump_tag_value", "Pump") or "Pump"
if st.button("Calculate Pump Requirements", type="primary", use_container_width=True):
    required_values = [rho, mu, q_m3h, vp, src_p, src_z, dst_p, dst_z,
                       suction_line["length_m"], suction_line["inner_diameter_m"],
                       discharge_line["length_m"], discharge_line["inner_diameter_m"]]
    if any(value is None for value in required_values):
        st.error("Complete all process, vessel, and suction/discharge piping fields before calculating.")
    elif suction_line["material"] is None or discharge_line["material"] is None or suction_line["fittings_mode"] is None or discharge_line["fittings_mode"] is None:
        st.error("Select the material and fittings method for both piping lines.")
    elif min(rho, mu, q_m3h) <= 0:
        st.error("Density, viscosity, and flow must be greater than zero.")
    elif vp <= 0:
        st.error("Enter a verified vapor pressure greater than zero.")
    elif vp >= src_p:
        st.error("Vapor pressure must be lower than suction source absolute pressure.")
    else:
        data = {"pump_tag": pump_tag, "pressure_unit": "kPa", "pressure_reference": "absolute",
                "density_kg_m3": float(rho), "dynamic_viscosity_Pa_s": float(mu),
                "volume_flow_m3_s": float(q_m3h)/3600, "temperature_C": float(temp) if temp is not None else None, "vapor_pressure": float(vp),
                "suction_source": {"tag": src_tag, "pressure": float(src_p), "elevation_m": float(src_z)},
                "discharge_destination": {"tag": dst_tag, "pressure": float(dst_p), "elevation_m": float(dst_z)},
                "suction_line": suction_line, "discharge_line": discharge_line}
        try:
            from process_pump_calculations import calculate_process_pump, format_report
            with st.spinner("Running hydraulic calculations..."):
                result = calculate_process_pump(data)
                report_text = format_report(result)
                st.session_state.result = {"raw": result, "text": report_text}
                st.session_state.input_data = data
        except Exception as e:
            st.exception(e)

# ----------------------------- 6. Results dashboard -------------------------
if st.session_state.result:
    raw_result = st.session_state.result["raw"]
    report_text = st.session_state.result.get("text", "")
    data = st.session_state.input_data or {}
    total_head = get_metric(raw_result, ["required_differential_head_m", "total_head_m", "total_differential_head_m", "differential_head_m", "required_head_m"])
    hydraulic_power = get_metric(raw_result, ["hydraulic_power_kw", "water_power_kw", "hydraulic_power"])
    npsha = get_metric(raw_result, ["npsha_m", "npsh_available_m", "available_npsh_m"])
    dp_result = get_metric(raw_result, ["boundary_pressure_difference_kpa", "differential_pressure_kpa", "pressure_difference_kpa", "delta_p_kpa"])
    suc_loss = get_metric(raw_result, ["suction_line_loss_m", "suction_loss_m", "suction_friction_loss_m"])
    dis_loss = get_metric(raw_result, ["discharge_line_loss_m", "discharge_loss_m", "discharge_friction_loss_m"])
    total_loss = get_metric(raw_result, ["total_line_loss_m", "total_piping_loss_m", "total_friction_loss_m"])
    if total_loss is None and suc_loss is not None and dis_loss is not None:
        total_loss = suc_loss + dis_loss
    suction_head = data["suction_source"]["pressure"]*1000/(data["density_kg_m3"]*G) + data["suction_source"]["elevation_m"]
    discharge_head = data["discharge_destination"]["pressure"]*1000/(data["density_kg_m3"]*G) + data["discharge_destination"]["elevation_m"]
    dp_derived = data["discharge_destination"]["pressure"] - data["suction_source"]["pressure"]
    if dp_result is None:
        dp_result = dp_derived
    if total_head is None and total_loss is not None:
        total_head = discharge_head - suction_head + total_loss
    q_m3s = data["volume_flow_m3_s"]
    if hydraulic_power is None and total_head is not None:
        hydraulic_power = data["density_kg_m3"]*G*q_m3s*total_head/1000

    def pipe_flow_results(line):
        diameter = line["inner_diameter_m"]
        area = math.pi*diameter**2/4
        velocity = q_m3s/area if area > 0 else None
        reynolds = data["density_kg_m3"]*velocity*diameter/data["dynamic_viscosity_Pa_s"] if velocity is not None else None
        return velocity, reynolds

    v_suc, re_suc = pipe_flow_results(data["suction_line"])
    v_dis, re_dis = pipe_flow_results(data["discharge_line"])
    st.divider()
    st.markdown("## Results Dashboard")
    st.caption(f"{data.get('pump_tag', 'Pump')} · Hydraulic calculation summary · Values shown in engineering units")
    k1, k2, k3 = st.columns(3)
    k1.metric("Suction Head", f"{show(suction_head, 2)} m")
    k2.metric("Discharge Head", f"{show(discharge_head, 2)} m")
    k3.metric("Total Required Head", f"{show(total_head, 2)} m")
    k4, k5, k6 = st.columns(3)
    k4.metric("Differential Pressure", f"{show(dp_result, 2)} kPa")
    k5.metric("Hydraulic Power", f"{show(hydraulic_power, 3)} kW")
    k6.metric("NPSH Available (NPSHa)", f"{show(npsha, 2)} m")
    tab_overview, tab_head, tab_piping, tab_npsh, tab_basis = st.tabs(["Overview", "Head Breakdown", "Piping Results", "NPSH Analysis", "Calculation Basis"])
    with tab_overview:
        st.markdown("### Operating point")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Flow rate", f"{show(q_m3s*3600, 2)} m³/h")
        c2.metric("Liquid density", f"{show(data['density_kg_m3'], 2)} kg/m³")
        c3.metric("Dynamic viscosity", f"{show(data['dynamic_viscosity_Pa_s']*1000, 3)} cP")
        c4.metric("Temperature", f"{show(data.get('temperature_C', temp), 2)} °C")
        st.markdown("### Hydraulic performance summary")
        st.table([{"Parameter": n, "Value": show(v, 3), "Unit": u} for n, v, u in [
            ("Suction boundary head", suction_head, "m"), ("Discharge boundary head", discharge_head, "m"),
            ("Differential pressure", dp_result, "kPa"), ("Total piping loss", total_loss, "m"),
            ("Total required head", total_head, "m"), ("Hydraulic power", hydraulic_power, "kW"), ("NPSHa", npsha, "m")]])
    with tab_head:
        st.markdown("### Total head components")
        pressure_head = dp_result*1000/(data["density_kg_m3"]*G)
        elevation_head = data["discharge_destination"]["elevation_m"] - data["suction_source"]["elevation_m"]
        head_rows = [{"Component": "Pressure differential head", "Head (m)": pressure_head},
                     {"Component": "Static elevation difference", "Head (m)": elevation_head}]
        if suc_loss is not None:
            head_rows.append({"Component": "Suction line loss", "Head (m)": suc_loss})
        if dis_loss is not None:
            head_rows.append({"Component": "Discharge line loss", "Head (m)": dis_loss})
        elif total_loss is not None and suc_loss is None:
            head_rows.append({"Component": "Total piping loss", "Head (m)": total_loss})
        st.dataframe([{"Component": r["Component"], "Head (m)": show(r["Head (m)"], 3)} for r in head_rows], use_container_width=True, hide_index=True)
        chart_data = {r["Component"]: r["Head (m)"] for r in head_rows if r["Head (m)"] is not None}
        if chart_data:
            st.bar_chart(chart_data, horizontal=True)
        st.info("Total required head is based on pressure head + elevation difference + suction piping loss + discharge piping loss. Boundary heads are calculated at source and destination liquid surfaces.")
    with tab_piping:
        st.markdown("### Piping hydraulic results")
        p1, p2 = st.columns(2)
        with p1:
            st.markdown("**Suction line**")
            st.metric("Line velocity", f"{show(v_suc, 3)} m/s")
            st.metric("Reynolds number", show(re_suc, 0))
            st.metric("Line head loss", f"{show(suc_loss, 3)} m")
            st.caption(f"Length: {show(data['suction_line']['length_m'], 1)} m · Actual ID: {show(data['suction_line']['inner_diameter_m']*1000, 1)} mm")
        with p2:
            st.markdown("**Discharge line**")
            st.metric("Line velocity", f"{show(v_dis, 3)} m/s")
            st.metric("Reynolds number", show(re_dis, 0))
            st.metric("Line head loss", f"{show(dis_loss, 3)} m")
            st.caption(f"Length: {show(data['discharge_line']['length_m'], 1)} m · Actual ID: {show(data['discharge_line']['inner_diameter_m']*1000, 1)} mm")
        st.markdown("### Line configuration")
        st.table([
            {"Line": "Suction", "Material": data["suction_line"]["material"], "Fittings method": data["suction_line"]["fittings_mode"], "Length (m)": show(data["suction_line"]["length_m"], 2), "Actual ID (mm)": show(data["suction_line"]["inner_diameter_m"]*1000, 2)},
            {"Line": "Discharge", "Material": data["discharge_line"]["material"], "Fittings method": data["discharge_line"]["fittings_mode"], "Length (m)": show(data["discharge_line"]["length_m"], 2), "Actual ID (mm)": show(data["discharge_line"]["inner_diameter_m"]*1000, 2)}])
    with tab_npsh:
        st.markdown("### NPSH assessment")
        n1, n2, n3 = st.columns(3)
        n1.metric("NPSH Available", f"{show(npsha, 3)} m")
        n2.metric("Vapor pressure", f"{show(data['vapor_pressure'], 3)} kPa abs")
        n3.metric("Suction source pressure", f"{show(data['suction_source']['pressure'], 2)} kPa abs")
        st.write("NPSHa is calculated from absolute suction-source pressure, liquid vapor pressure, source elevation relative to pump centerline, and suction-line loss.")
        st.warning("NPSHr and NPSH margin are not evaluated until the pump vendor provides the certified NPSHr at the specified operating flow.")
    with tab_basis:
        st.markdown("### Calculation basis and assumptions")
        st.write("- Steady-state, incompressible, single-phase liquid flow.\n- Darcy-Weisbach pressure-loss calculation.\n- Source and destination boundary velocities are assumed negligible.\n- Pressures are entered as kPa absolute.\n- Pipe diameter is actual internal diameter, not nominal pipe size.\n- Fitting losses follow the selected method for each line.\n- Pump efficiency, shaft power, motor rating, RPM, pump curve and NPSHr are not assumed at this project stage.")
        st.markdown("### Full calculation output")
        with st.expander("Formatted calculation report"):
            st.code(report_text or "No formatted report available.", language="text")
        with st.expander("Raw calculation result"):
            st.json(raw_result)

    metrics_for_export = [
        {"name": "Suction Head", "value": f"{show(suction_head, 3)} m"},
        {"name": "Discharge Head", "value": f"{show(discharge_head, 3)} m"},
        {"name": "Total Required Head", "value": f"{show(total_head, 3)} m"},
        {"name": "Differential Pressure", "value": f"{show(dp_result, 3)} kPa"},
        {"name": "Hydraulic Power", "value": f"{show(hydraulic_power, 3)} kW"},
        {"name": "NPSHa", "value": f"{show(npsha, 3)} m"},
        {"name": "Suction Line Loss", "value": f"{show(suc_loss, 3)} m"},
        {"name": "Discharge Line Loss", "value": f"{show(dis_loss, 3)} m"},
        {"name": "Total Piping Loss", "value": f"{show(total_loss, 3)} m"},
        {"name": "Suction Velocity", "value": f"{show(v_suc, 3)} m/s"},
        {"name": "Discharge Velocity", "value": f"{show(v_dis, 3)} m/s"},
        {"name": "Suction Reynolds Number", "value": show(re_suc, 0)},
        {"name": "Discharge Reynolds Number", "value": show(re_dis, 0)}]
    export = {"input": data, "result": raw_result, "dashboard_metrics": metrics_for_export,
              "hysys_case_modified": False, "hysys_case_saved": False}
    st.divider()
    st.markdown("### Export Results")
    e1, e2, e3 = st.columns(3)
    e1.download_button("Download JSON", safe_json(export), file_name=f"{pump_tag}_pump_results.json", mime="application/json", use_container_width=True)
    try:
        e2.download_button("Download Excel", make_excel_bytes(export), file_name=f"{pump_tag}_pump_results.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)
    except Exception:
        e2.button("Excel export unavailable", disabled=True, use_container_width=True, help="Install pandas and openpyxl.")
    try:
        e3.download_button("Download PDF", make_pdf_bytes(pump_tag, metrics_for_export, report_text),
                           file_name=f"{pump_tag}_pump_results.pdf", mime="application/pdf", use_container_width=True)
    except Exception:
        e3.button("PDF export unavailable", disabled=True, use_container_width=True, help="Install reportlab.")

# ----------------------------- 7. Pump Engineering Assistant ----------------
st.divider()
st.subheader("7. Pump Engineering Assistant")
st.caption("Describe your system naturally in English. You can provide data gradually, combine text entry with manual edits, and review every proposed change before it is applied. This assistant does not write to HYSYS.")

for _message in st.session_state.assistant_messages:
    with st.chat_message(_message["role"]):
        st.markdown(_message["content"])

assistant_input = st.chat_input(
    "Describe your pump system or add more information in ordinary English..."
)

if assistant_input:
    try:
        from deepseek_client import send_pump_message
        current_form_data = {
            "process": {
                "density_kg_m3": st.session_state.proc_density,
                "dynamic_viscosity_Pa_s": st.session_state.proc_viscosity,
                "volume_flow_m3_h": st.session_state.proc_flow_m3h,
                "temperature_C": st.session_state.proc_temperature,
                "vapor_pressure_kPa_abs": st.session_state.proc_vapor_pressure,
            },
            "vessels": {
                "suction_source_tag": st.session_state.src_tag,
                "suction_source_pressure_kPa_abs": st.session_state.src_pressure,
                "suction_source_elevation_m": st.session_state.src_elevation,
                "discharge_destination_tag": st.session_state.dst_tag,
                "discharge_destination_pressure_kPa_abs": st.session_state.dst_pressure,
                "discharge_destination_elevation_m": st.session_state.dst_elevation,
            },
            "piping": {
                "suction_length_m": st.session_state.suc_len,
                "suction_inner_diameter_mm": st.session_state.suc_id,
                "suction_material": st.session_state.suc_mat,
                "suction_fittings_mode": st.session_state.suc_mode,
                "suction_equivalent_length_ratio": st.session_state.suc_ratio,
                "suction_fittings_K_total": st.session_state.suc_k,
                "suction_unknown_fittings_ratio": st.session_state.suc_extra,
                "discharge_length_m": st.session_state.dis_len,
                "discharge_inner_diameter_mm": st.session_state.dis_id,
                "discharge_material": st.session_state.dis_mat,
                "discharge_fittings_mode": st.session_state.dis_mode,
                "discharge_equivalent_length_ratio": st.session_state.dis_ratio,
                "discharge_fittings_K_total": st.session_state.dis_k,
                "discharge_unknown_fittings_ratio": st.session_state.dis_extra,
            },
        }
        with st.spinner("Interpreting your engineering description..."):
            parsed = send_pump_message(
                assistant_input.strip(),
                current_data=current_form_data,
                conversation_history=st.session_state.assistant_history,
            )
        _reply = parsed.get("assistant_message", "") or "I reviewed the description."
        _questions = parsed.get("questions", [])
        if _questions:
            _reply += "\n\n" + "\n".join(f"- {q}" for q in _questions)
        st.session_state.assistant_history.extend([
            {"role": "user", "content": assistant_input.strip()},
            {"role": "assistant", "content": _reply},
        ])
        st.session_state.assistant_messages.extend([
            {"role": "user", "content": assistant_input.strip()},
            {"role": "assistant", "content": _reply},
        ])
        if parsed.get("action") == "apply":
            st.session_state.assistant_pending = parsed
        else:
            st.session_state.assistant_pending = None
            if parsed.get("questions"):
                for question in parsed["questions"]:
                    st.info(question)
        st.rerun()
    except Exception as e:
        st.error(f"Assistant request failed: {e}")

pending = st.session_state.assistant_pending
if pending:
    st.markdown("### Review extracted information")
    st.write(pending.get("assistant_message") or "The assistant extracted the following values.")
    _labels = {
        "density_kg_m3": ("Liquid density", "kg/m³"),
        "dynamic_viscosity_Pa_s": ("Dynamic viscosity", "Pa·s"),
        "volume_flow_m3_h": ("Volume flow", "m³/h"),
        "temperature_C": ("Temperature", "°C"),
        "vapor_pressure_kPa_abs": ("Vapor pressure", "kPa abs"),
        "suction_source_tag": ("Suction source tag", ""),
        "suction_source_pressure_kPa_abs": ("Suction source pressure", "kPa abs"),
        "suction_source_elevation_m": ("Suction liquid level elevation", "m"),
        "discharge_destination_tag": ("Discharge destination tag", ""),
        "discharge_destination_pressure_kPa_abs": ("Destination pressure", "kPa abs"),
        "discharge_destination_elevation_m": ("Destination liquid level elevation", "m"),
        "suction_length_m": ("Suction pipe length", "m"),
        "suction_inner_diameter_mm": ("Suction pipe internal diameter", "mm"),
        "suction_material": ("Suction pipe material", ""),
        "suction_fittings_mode": ("Suction fittings method", ""),
        "suction_equivalent_length_ratio": ("Suction equivalent length ratio", ""),
        "suction_fittings_K_total": ("Suction fitting K total", ""),
        "suction_unknown_fittings_ratio": ("Suction unknown fittings ratio", ""),
        "discharge_length_m": ("Discharge pipe length", "m"),
        "discharge_inner_diameter_mm": ("Discharge pipe internal diameter", "mm"),
        "discharge_material": ("Discharge pipe material", ""),
        "discharge_fittings_mode": ("Discharge fittings method", ""),
        "discharge_equivalent_length_ratio": ("Discharge equivalent length ratio", ""),
        "discharge_fittings_K_total": ("Discharge fitting K total", ""),
        "discharge_unknown_fittings_ratio": ("Discharge unknown fittings ratio", ""),
    }
    _rows = []
    for _group in ("process", "vessels", "piping"):
        for _field, _value in (pending.get("patch", {}).get(_group, {}) or {}).items():
            _label, _unit = _labels.get(_field, (_field, ""))
            _rows.append({"Field": _label, "Extracted value": str(_value), "Unit": _unit})
    if _rows:
        st.dataframe(_rows, use_container_width=True, hide_index=True)
    else:
        st.info("No valid field updates were extracted.")
    if pending.get("questions"):
        st.markdown("**Clarifications still needed**")
        for _q in pending["questions"]:
            st.warning(_q)
    _apply_col, _discard_col = st.columns(2)
    if _apply_col.button("Apply extracted values to form", type="primary", use_container_width=True):
        st.session_state.assistant_apply_now = True
        st.rerun()
    if _discard_col.button("Discard proposed changes", use_container_width=True):
        st.session_state.assistant_pending = None
        st.rerun()

st.caption("Review pressure basis carefully: all vessel pressures used in calculations must be absolute. Confirm vapor pressure and all pipe/fitting assumptions before running a design calculation. HYSYS is used only for case and stream-data reading; the assistant never modifies the case.")
