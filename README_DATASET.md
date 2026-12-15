# Synthetic ICU Ward Dataset

`icu_ward_telemetry_dataset.csv` contains 500 synthetic records. It is
generated locally by `generate_icu_dataset.py` using only Python's standard
library (`csv`, `random`, `datetime`, and `math`). The fixed random seed makes
regeneration reproducible. These fictional records are for academic evaluation
only; they are not real patient data and must not be used for clinical care.

## Generate

From the project directory, run:

```powershell
python generate_icu_dataset.py
```

The output file is written to the current directory. The CSV has 125 samples
per bed. Each bed is sampled at two-second intervals; all four beds share each
sample timestamp, so four consecutive rows have the same timestamp. `record_id`
is the globally sequential CSV row ID from 1 through 500.

| Column | Meaning |
| --- | --- |
| `record_id` | Sequential row ID, 1–500 |
| `timestamp` | Synthetic observation time, `YYYY-MM-DD HH:MM:SS` |
| `bed_id` | ICU bed identifier, `BED-01` through `BED-04` |
| `patient_id` | Synthetic patient identifier, `PT-101` through `PT-104` |
| `age` | Synthetic adult age, 34–76 years |
| `gender` | Synthetic demographic value, `M` or `F` |
| `diagnosis` | Simulated admission/recovery context |
| `heart_rate_bpm` | Heart rate in beats per minute |
| `spo2_percent` | Oxygen saturation percentage, rounded to one decimal |
| `systolic_bp_mmhg` | Systolic blood pressure in mmHg |
| `diastolic_bp_mmhg` | Diastolic blood pressure in mmHg |
| `map_mmhg` | Mean arterial pressure: `DBP + (SBP - DBP) / 3`, rounded to one decimal |
| `respiratory_rate_bpm` | Respiratory rate in breaths per minute |
| `body_temp_celsius` | Body temperature in Celsius, rounded to one decimal |
| `oxygen_flow_lpm` | Simulated supplemental oxygen flow in liters per minute |
| `clinical_status` | `NORMAL`, `WARNING`, or `CRITICAL_ALERT` |
| `alert_reason` | Critical trigger reason, or `None` when no critical threshold is crossed |

## Embedded scenarios

- **BED-01 and BED-03:** Stable recovery throughout the dataset. Vitals stay
  within normal ranges.
- **BED-02:** The bed-specific samples 1–39 are stable. Its samples 40–60
  represent an oxygen-line interruption (`oxygen_flow_lpm` is `0.0`); SpO2
  declines to `84.5%`, heart rate rises above `120 bpm`, and blood pressure
  falls. Oxygen   oxygen is restored at `6.0 L/min` at sample 61 and values recover through sample 75,
  returning to stable values afterward. Because rows are interleaved by
  timestamp, these samples' global `record_id` values are not 40–75.
- **BED-04:** Sudden tachycardia and hypotension occur during bed-specific
  samples 65–76 (HR 132–145 bpm and systolic BP 82–89 mmHg), followed by
  recovery through sample 90.

## Status and alert thresholds

- **Critical hypoxia:** SpO2 `< 90.0%`.
- **Critical tachycardia:** heart rate `> 120 bpm`.
- **Combined critical distress:** both critical thresholds are crossed in the
  same row. The alert reason is `Combined Cardiorespiratory Distress`.
- **Warning:** no critical threshold is crossed, but SpO2 is below 95%,
  heart rate is above 95 bpm, systolic BP is below 90 mmHg, diastolic BP is
  below 60 mmHg, MAP is below 65 mmHg, respiratory rate is at least 24 bpm, or
  temperature is at least 38.0 C. These warnings use `alert_reason` `None`
  because the schema's alert reasons describe critical SpO2/HR thresholds.
- **Normal:** none of the warning or critical criteria apply.

The CSV is an offline synthetic dataset generated for inspection and evaluation.
The live `patient_bedside_client.py` simulator does not read or replay this file;
it independently generates fluctuating vitals for four beds every second and
sends them to the TCP nursing console. See `README.md` for live simulator
instructions.
