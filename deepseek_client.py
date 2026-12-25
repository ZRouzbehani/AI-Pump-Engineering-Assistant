# -*- coding: utf-8 -*-
"""DeepSeek natural-language interface for the Streamlit Pump Process Agent.

The model extracts pump-calculation inputs only. It never writes to HYSYS.
Keep this file beside streamlit_app.py and .env.
"""
import json
import math
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

MODEL_NAME = "deepseek-chat"
BASE_URL = "https://api.deepseek.com"

SYSTEM_PROMPT = r"""
You are an English-only conversational centrifugal-pump process engineering
data-entry assistant embedded in a Streamlit application.

The user describes a pump system in ordinary English, like chatting with an
engineer. Do NOT require a template, JSON, parameter names, or a fixed order.
Understand engineering language, abbreviations, approximate expressions and
common unit expressions. Respond to the user in English only.

YOUR TASK:
Extract only information explicitly stated or unambiguously implied by the
user and map it to the pump-calculation fields below. You are filling the
Streamlit form, NOT controlling Aspen HYSYS.

AVAILABLE FIELDS (all values must be numeric unless noted):
process:
  density_kg_m3
  dynamic_viscosity_Pa_s
  volume_flow_m3_h
  temperature_C
  vapor_pressure_kPa_abs
vessels:
  suction_source_tag
  suction_source_pressure_kPa_abs
  suction_source_elevation_m
  discharge_destination_tag
  discharge_destination_pressure_kPa_abs
  discharge_destination_elevation_m
piping:
  suction_length_m
  suction_inner_diameter_mm
  suction_material
  suction_fittings_mode
  suction_equivalent_length_ratio
  suction_fittings_K_total
  suction_unknown_fittings_ratio
  discharge_length_m
  discharge_inner_diameter_mm
  discharge_material
  discharge_fittings_mode
  discharge_equivalent_length_ratio
  discharge_fittings_K_total
  discharge_unknown_fittings_ratio

Allowed materials:
carbon_steel, stainless_steel, cast_iron, ductile_iron, PVC, HDPE, copper
Allowed fittings modes:
estimate, detailed, none

ENGINEERING / UNIT RULES:
- Understand ordinary English descriptions, e.g. "the receiving tank is 12 m
  above the pump", "the suction line is about 4 cm across", "ten cubes an hour".
- Convert units to the exact units in the field names.
- Lengths and elevations -> m; diameters -> mm; flow -> m3/h;
  density -> kg/m3; dynamic viscosity -> Pa.s; temperature -> degC;
  absolute pressures -> kPa absolute.
- 1 bar = 100 kPa; 1 MPa = 1000 kPa; 1 psi = 6.894757 kPa.
- 1 m3/s = 3600 m3/h; 1 L/s = 3.6 m3/h; 1 L/min = 0.06 m3/h.
- 1 cP = 0.001 Pa.s; 1 mPa.s = 0.001 Pa.s.
- 1 cm = 10 mm; 1 inch = 25.4 mm.
- Do not assume gauge pressure is absolute. If pressure is described as barg,
  gauge, or relative, do not populate an absolute-pressure field. Ask whether
  the user can provide absolute pressure or provide atmospheric pressure for
  conversion. If the user explicitly gives barg and a clear atmospheric
  pressure, convert and record as absolute.
- "Tank is 2 m below pump" means elevation = -2 m relative to pump centerline.
  "Liquid level is 2 m above pump centerline" means +2 m.
- A pressure at the suction nozzle is not automatically the suction source
  vessel pressure. Map pressure to the vessel only when the wording supports it.
- Do not infer vapor pressure from temperature unless a fluid identity and
  reliable property data are provided. Do not invent density, viscosity,
  vapor pressure, pipe sizes, material, fittings, or tank data.
- HYSYS-read data already present in CURRENT FORM DATA should not be replaced
  unless the user explicitly corrects or overrides it.
- Only include fields the latest user message newly supplies or explicitly
  changes. Never return null to erase a field.
- If a field is ambiguous, leave it out and ask a concise clarification.
- If the user asks to calculate a pump but gives no pump data, explain what
  information is missing through questions; do not fabricate values.
- Do not attempt to read or modify HYSYS. Do not generate actions such as
  modify_stream or read_stream.

CONVERSATION:
The application may provide previous messages and current form values.
Use them to understand references such as "that line", "same water", "make
the discharge pipe 80 mm", and to avoid asking for data already supplied.
Current form values are authoritative unless the user explicitly changes them.

OUTPUT:
Return ONLY valid JSON with exactly these keys:
{
  "action": "apply" | "clarification_required" | "no_change",
  "patch": {
    "process": {},
    "vessels": {},
    "piping": {}
  },
  "assistant_message": "Short English response",
  "questions": ["..."],
  "changed_fields": ["field.path"]
}

The patch must contain only fields from the allowlist above, grouped as shown.
For vessels use keys suction_source_tag, suction_source_pressure_kPa_abs,
suction_source_elevation_m, discharge_destination_tag,
discharge_destination_pressure_kPa_abs, discharge_destination_elevation_m.
For piping use the exact field names listed above.
For material and fittings mode use only allowed values.
Use action="apply" when at least one valid field is extracted.
Use action="clarification_required" when no safe field can be extracted and a
question is needed.
Use action="no_change" when the user has not provided pump input data.
Questions must be specific and brief. Do not ask for every missing field at
once; ask only the most useful clarification(s).
Never claim a value was applied to the UI or HYSYS. The Python application
will apply validated patch values after user confirmation.
"""


def get_deepseek_client() -> OpenAI:
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        raise ValueError("DEEPSEEK_API_KEY not found in .env file.")
    return OpenAI(api_key=api_key, base_url=BASE_URL)


def _clean_history(history: Any) -> list[dict]:
    if not isinstance(history, list):
        return []
    cleaned = []
    for item in history[-12:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        text = item.get("content")
        if role in {"user", "assistant"} and isinstance(text, str):
            cleaned.append({"role": role, "content": text[:4000]})
    return cleaned


def send_pump_message(user_message: str, current_data: dict | None = None,
                      conversation_history: list | None = None) -> dict:
    if not isinstance(user_message, str) or not user_message.strip():
        raise ValueError("Enter a message first.")

    context = {
        "current_form_data": current_data or {},
        "important": "These are current form values. Preserve them unless the user explicitly changes them."
    }
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(_clean_history(conversation_history))
    messages.append({
        "role": "user",
        "content": (
            "CURRENT FORM DATA (JSON):\n"
            + json.dumps(context, ensure_ascii=False, default=str)
            + "\n\nLATEST USER MESSAGE:\n"
            + user_message.strip()
        )
    })

    response = get_deepseek_client().chat.completions.create(
        model=MODEL_NAME,
        messages=messages,
        temperature=0,
        response_format={"type": "json_object"}
    )
    raw = response.choices[0].message.content
    try:
        result = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"DeepSeek returned invalid JSON: {exc}") from exc
    return validate_pump_response(result)


PROCESS_FIELDS = {
    "density_kg_m3": (0, None),
    "dynamic_viscosity_Pa_s": (0, None),
    "volume_flow_m3_h": (0, None),
    "temperature_C": (None, None),
    "vapor_pressure_kPa_abs": (0, None),
}
VESSEL_FIELDS = {
    "suction_source_tag": "text",
    "suction_source_pressure_kPa_abs": (0, None),
    "suction_source_elevation_m": (None, None),
    "discharge_destination_tag": "text",
    "discharge_destination_pressure_kPa_abs": (0, None),
    "discharge_destination_elevation_m": (None, None),
}
PIPING_FIELDS = {
    "suction_length_m": (0, None),
    "suction_inner_diameter_mm": (0, None),
    "suction_material": "material",
    "suction_fittings_mode": "mode",
    "suction_equivalent_length_ratio": (0, None),
    "suction_fittings_K_total": (0, None),
    "suction_unknown_fittings_ratio": (0, None),
    "discharge_length_m": (0, None),
    "discharge_inner_diameter_mm": (0, None),
    "discharge_material": "material",
    "discharge_fittings_mode": "mode",
    "discharge_equivalent_length_ratio": (0, None),
    "discharge_fittings_K_total": (0, None),
    "discharge_unknown_fittings_ratio": (0, None),
}
MATERIALS = {"carbon_steel", "stainless_steel", "cast_iron",
             "ductile_iron", "PVC", "HDPE", "copper"}
MODES = {"estimate", "detailed", "none"}


def _validate_group(group: Any, schema: dict, group_name: str) -> dict:
    if not isinstance(group, dict):
        raise ValueError(f"Patch group '{group_name}' must be an object.")
    clean = {}
    for key, value in group.items():
        if key not in schema:
            raise ValueError(f"Unsupported field in {group_name}: {key}")
        if value is None:
            continue
        kind = schema[key]
        if kind == "text":
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key} must be non-empty text.")
            clean[key] = value.strip()
        elif kind == "material":
            if value not in MATERIALS:
                raise ValueError(f"Unsupported pipe material for {key}.")
            clean[key] = value
        elif kind == "mode":
            if value not in MODES:
                raise ValueError(f"Unsupported fittings method for {key}.")
            clean[key] = value
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{key} must be numeric.")
            value = float(value)
            if not math.isfinite(value):
                raise ValueError(f"{key} must be finite.")
            minimum, maximum = kind
            if minimum is not None and value <= minimum:
                raise ValueError(f"{key} must be greater than {minimum}.")
            if maximum is not None and value > maximum:
                raise ValueError(f"{key} must not exceed {maximum}.")
            clean[key] = value
    return clean


def validate_pump_response(result: Any) -> dict:
    if not isinstance(result, dict):
        raise ValueError("DeepSeek response must be a JSON object.")
    action = result.get("action")
    if action not in {"apply", "clarification_required", "no_change"}:
        raise ValueError("Unknown pump-assistant action.")

    patch = result.get("patch") or {}
    if not isinstance(patch, dict):
        raise ValueError("Patch must be an object.")
    clean_patch = {
        "process": _validate_group(patch.get("process", {}), PROCESS_FIELDS, "process"),
        "vessels": _validate_group(patch.get("vessels", {}), VESSEL_FIELDS, "vessels"),
        "piping": _validate_group(patch.get("piping", {}), PIPING_FIELDS, "piping"),
    }
    questions = result.get("questions", [])
    if not isinstance(questions, list) or not all(isinstance(q, str) for q in questions):
        raise ValueError("Questions must be a list of strings.")
    message = result.get("assistant_message", "")
    if not isinstance(message, str):
        raise ValueError("assistant_message must be text.")
    changed = result.get("changed_fields", [])
    if not isinstance(changed, list) or not all(isinstance(x, str) for x in changed):
        changed = []

    has_patch = any(clean_patch[group] for group in clean_patch)
    if action == "apply" and not has_patch:
        action = "clarification_required" if questions else "no_change"

    return {
        "action": action,
        "patch": clean_patch,
        "assistant_message": message,
        "questions": questions,
        "changed_fields": changed,
    }


# Backward-compatible legacy function. The new Streamlit interface should call
# send_pump_message(), not this function, and should not modify HYSYS via text.
def send_message(user_message: str) -> dict:
    return send_pump_message(user_message)


def process_user_command(user_message: str) -> dict:
    return send_pump_message(user_message)


if __name__ == "__main__":
    print("Pump Engineering Assistant (English)")
    print("Describe pump/process/vessel/piping data in ordinary English.")
    history = []
    form_data = {}
    while True:
        user_input = input("\nYou: ").strip()
        if user_input.lower() in {"exit", "quit"}:
            break
        if not user_input:
            continue
        try:
            result = send_pump_message(user_input, form_data, history)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            history.extend([
                {"role": "user", "content": user_input},
                {"role": "assistant", "content": result.get("assistant_message", "")}
            ])
        except Exception as error:
            print(f"Error: {error}")
