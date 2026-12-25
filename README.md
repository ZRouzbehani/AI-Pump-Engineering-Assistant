# AI-Powered Pump Engineering Assistant

An engineering application integrating Aspen HYSYS V14, Python, DeepSeek AI, and Streamlit.

## Features
- Aspen HYSYS process data extraction using Python COM automation
- AI-assisted engineering data entry using DeepSeek API
- Interactive Streamlit dashboard
- Pump differential head calculation
- Suction and discharge piping pressure loss calculations
- Hydraulic power calculation
- NPSH available evaluation
- Excel, PDF, and JSON reporting

## Technologies
- Python
- Aspen HYSYS V14
- DeepSeek API
- Streamlit
- Pandas
- Windows COM Automation

## Installation

Install dependencies:

```bash
pip install -r requirements.txt
```

Create a `.env` file:

```text
DEEPSEEK_API_KEY=your_api_key_here
```

Run the application:

```bash
streamlit run streamlit_app.py
```

## Requirements
- Windows
- Python
- Aspen HYSYS V14 for live HYSYS integration
- DeepSeek API key

## Notes
This application provides preliminary pump hydraulic calculations. It does not replace detailed pump selection or vendor verification.

The HYSYS simulation case and API credentials are not included.

## Author
Zeinab (NIKI) Rouzbehani

Process Engineer | Process Simulation & Design | Engineering Automation 
