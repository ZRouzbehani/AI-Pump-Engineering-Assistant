# -*- coding: utf-8 -*-
"""Streamlit text-command panel for safe, confirmed HYSYS stream changes."""

import math
import streamlit as st

from deepseek_client import process_user_command


ALLOWED_UNITS = {
    "pressure": {"kPa", "bar", "MPa", "Pa", "psi"},
    "temperature": {"C", "K", "F", "degC", "degF"},
    "mass_flow": {"kg/s", "kg/h", "tonne/h", "lb/h"},
    "volume_flow": {"m3/s", "m3/h", "L/s", "L/min"},
}


def _validate_command(command):
    if not isinstance(command, dict):
        raise ValueError("Invalid command response.")

    action = command.get("action")

    if action == "clarification_required":
        return "clarification", command

    if action == "unsupported":
        return "unsupported", command

    if action == "read_stream":
        tag = command.get("stream_tag")
        if not isinstance(tag, (str, int)) or not str(tag).strip():
            raise ValueError("A valid stream tag is required.")
        return "read", {"stream_tag": str(tag).strip()}

    if action != "modify_stream":
        raise ValueError("Only stream read and modification commands are supported.")

    tag = command.get("stream_tag")
    parameter = command.get("parameter")
    value = command.get("value")
    unit = command.get("unit")

    if not isinstance(tag, (str, int)) or not str(tag).strip():
        raise ValueError("A valid stream tag is required.")

    if parameter not in ALLOWED_UNITS:
        raise ValueError("Unsupported stream parameter.")

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("The requested value must be numeric.")

    value = float(value)
    if not math.isfinite(value):
        raise ValueError("The requested value must be finite.")

    if unit not in ALLOWED_UNITS[parameter]:
        raise ValueError(
            f"Unsupported unit '{unit}' for {parameter}. "
            f"Allowed units: {', '.join(sorted(ALLOWED_UNITS[parameter]))}"
        )

    if parameter in {"pressure", "mass_flow", "volume_flow"} and value < 0:
        raise ValueError(f"{parameter} cannot be negative.")

    if parameter in {"pressure", "mass_flow", "volume_flow"} and value == 0:
        raise ValueError(f"{parameter} must be greater than zero.")

    safe_command = {
        "action": "modify_stream",
        "stream_tag": str(tag).strip(),
        "parameter": parameter,
        "value": value,
        "unit": unit,
        "requires_confirmation": True,
    }
    return "modify", safe_command


def _read_current_value(connector, stream_tag, parameter, unit):
    stream = connector.get_stream(stream_tag)
    spec = connector.WRITE_VARIABLES[parameter]
    variable_name, variable = connector._get_variable(stream, spec["attributes"])

    try:
        return float(variable.GetValue(unit))
    except Exception:
        raw = connector.read_property(stream, spec["read_attribute"])
        if raw is None:
            raise RuntimeError("Could not read the current stream value from HYSYS.")
        return float(raw)


def render_text_command_ui(case_path):
    """Render the command panel. Call this after the HYSYS case upload section."""

    st.divider()
    st.subheader("Text Command")
    st.caption(
        "Enter a Persian or English command to read or modify a material stream. "
        "HYSYS changes are applied only after confirmation."
    )

    if "text_command_pending" not in st.session_state:
        st.session_state.text_command_pending = None
    if "text_command_message" not in st.session_state:
        st.session_state.text_command_message = None

    command_text = st.text_area(
        "Engineering command",
        placeholder=(
            "Examples:\n"
            "Set stream 100 pressure to 150 kPa\n"
            "Change stream 100 temperature to 35 C\n"
            "Set stream 100 mass flow to 2 kg/s\n"
            "Read stream 101"
        ),
        height=110,
        key="text_command_input",
    )

    c1, c2 = st.columns([1, 4])
    analyze_clicked = c1.button(
        "Analyze Command",
        type="primary",
        use_container_width=True,
        disabled=not bool(case_path),
        key="analyze_text_command",
    )
    c2.caption("The command is interpreted by DeepSeek; it cannot execute HYSYS actions.")

    if analyze_clicked:
        st.session_state.text_command_pending = None
        st.session_state.text_command_message = None
        if not command_text.strip():
            st.warning("Enter a command first.")
        else:
            try:
                with st.spinner("Analyzing command..."):
                    parsed = process_user_command(command_text.strip())
                    kind, safe = _validate_command(parsed)

                if kind == "clarification":
                    st.session_state.text_command_message = (
                        "clarification",
                        safe.get("question", "Please clarify the command."),
                    )
                elif kind == "unsupported":
                    st.session_state.text_command_message = (
                        "error",
                        safe.get("message", "This operation is not supported."),
                    )
                elif kind == "read":
                    st.session_state.text_command_pending = {
                        "kind": "read",
                        "command": safe,
                    }
                else:
                    st.session_state.text_command_pending = {
                        "kind": "modify",
                        "command": safe,
                    }
            except Exception as exc:
                st.session_state.text_command_message = ("error", str(exc))

    message = st.session_state.text_command_message
    if message:
        if message[0] == "clarification":
            st.info(message[1])
        else:
            st.error(message[1])

    pending = st.session_state.text_command_pending
    if not pending:
        return

    command = pending["command"]

    if pending["kind"] == "read":
        st.info(f"Read material stream **{command['stream_tag']}** from HYSYS.")
        if st.button("Read Stream Data", key="execute_stream_read"):
            try:
                from hysys_connector import HysysConnector

                connector = HysysConnector(case_path)
                try:
                    connector.connect()
                    stream = connector.get_stream(command["stream_tag"])
                    stream_data = connector.read_stream(stream)
                    st.session_state.text_command_message = None
                    st.success("Stream data read from HYSYS.")
                    st.json(stream_data)
                finally:
                    connector.disconnect()
            except Exception as exc:
                st.error(f"HYSYS read failed: {exc}")
        return

    st.markdown("#### Proposed HYSYS change")
    st.warning("This operation will modify the open HYSYS case in memory. It will not save the case.")
    p1, p2, p3 = st.columns(3)
    p1.metric("Stream", command["stream_tag"])
    p2.metric("Parameter", command["parameter"].replace("_", " ").title())
    p3.metric("Requested value", f"{command['value']:g} {command['unit']}")

    st.caption("Review the proposed change before applying it.")

    confirm_col, cancel_col = st.columns(2)
    confirm = confirm_col.button(
        "Confirm and Apply to HYSYS",
        type="primary",
        use_container_width=True,
        key="confirm_hysys_text_change",
    )
    cancel = cancel_col.button(
        "Cancel",
        use_container_width=True,
        key="cancel_hysys_text_change",
    )

    if cancel:
        st.session_state.text_command_pending = None
        st.session_state.text_command_message = ("info", "Command cancelled.")
        st.rerun()

    if confirm:
        try:
            from hysys_connector import HysysConnector

            with st.spinner("Applying change and verifying read-back..."):
                connector = HysysConnector(case_path)
                try:
                    connector.connect()
                    connector.open_case()

                    old_value = _read_current_value(
                        connector,
                        command["stream_tag"],
                        command["parameter"],
                        command["unit"],
                    )

                    result = connector.set_stream_parameter(
                        stream_tag=command["stream_tag"],
                        parameter=command["parameter"],
                        value=command["value"],
                        unit=command["unit"],
                        run_solver=True,
                    )

                    result["old_value_before_change"] = old_value
                finally:
                    connector.disconnect()

            st.session_state.text_command_pending = None
            st.session_state.text_command_message = None

            if result.get("verified"):
                st.success("HYSYS value changed and read-back verified.")
            else:
                st.warning(
                    "The write was sent, but the read-back does not match "
                    "the requested value. Check the HYSYS case and solver status."
                )

            st.json(result)
            st.info("The HYSYS case has not been saved.")
        except Exception as exc:
            st.error(f"HYSYS modification failed: {exc}")
