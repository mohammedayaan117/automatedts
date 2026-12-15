"""Generate a reproducible synthetic 500-record ICU ward telemetry dataset."""

import csv
import datetime
import math
import random


OUTPUT_FILE = "icu_ward_telemetry_dataset.csv"
ROWS_PER_BED = 125
SAMPLE_INTERVAL_SECONDS = 2
START_TIME = datetime.datetime(2025, 1, 1, 0, 0, 0)
BED_PROFILES = (
    {
        "bed_id": "BED-01",
        "patient_id": "PT-101",
        "age": 47,
        "gender": "M",
        "diagnosis": "Post-Op Recovery",
        "oxygen_flow_lpm": 2.0,
    },
    {
        "bed_id": "BED-02",
        "patient_id": "PT-102",
        "age": 68,
        "gender": "F",
        "diagnosis": "Acute Pneumonia",
        "oxygen_flow_lpm": 2.0,
    },
    {
        "bed_id": "BED-03",
        "patient_id": "PT-103",
        "age": 55,
        "gender": "M",
        "diagnosis": "COPD Exacerbation",
        "oxygen_flow_lpm": 2.0,
    },
    {
        "bed_id": "BED-04",
        "patient_id": "PT-104",
        "age": 73,
        "gender": "F",
        "diagnosis": "Sepsis Observation",
        "oxygen_flow_lpm": 2.0,
    },
)
FIELDNAMES = (
    "record_id",
    "timestamp",
    "bed_id",
    "patient_id",
    "age",
    "gender",
    "diagnosis",
    "heart_rate_bpm",
    "spo2_percent",
    "systolic_bp_mmhg",
    "diastolic_bp_mmhg",
    "map_mmhg",
    "respiratory_rate_bpm",
    "body_temp_celsius",
    "oxygen_flow_lpm",
    "clinical_status",
    "alert_reason",
)


def bounded(value, minimum, maximum):
    return max(minimum, min(maximum, value))


def stable_vitals(profile):
    heart_rate = random.randint(75, 86)
    spo2 = round(random.uniform(96.0, 99.5), 1)
    systolic = random.randint(116, 130)
    diastolic = random.randint(72, 82)
    respiratory_rate = random.randint(15, 19)
    temperature = round(random.uniform(36.5, 37.5), 1)
    oxygen_flow = profile["oxygen_flow_lpm"]
    return (heart_rate, spo2, systolic, diastolic, respiratory_rate,
            temperature, oxygen_flow)


def bed_02_vitals(sample_number, profile):
    if sample_number < 40 or sample_number > 75:
        return stable_vitals(profile)

    if sample_number <= 52:
        progress = (sample_number - 40) / 12.0
        heart_rate = round(86 + 48 * progress)
        spo2 = round(96.5 - 12.0 * progress, 1)
        systolic = round(122 - 34 * progress)
        diastolic = round(78 - 23 * progress)
        respiratory_rate = round(18 + 13 * progress)
        temperature = round(37.1 + 0.9 * progress, 1)
        oxygen_flow = 0.0
    elif sample_number <= 60:
        heart_rate = random.randint(132, 140)
        spo2 = round(random.uniform(84.5, 86.0), 1)
        systolic = random.randint(84, 92)
        diastolic = random.randint(52, 59)
        respiratory_rate = random.randint(29, 34)
        temperature = round(random.uniform(37.8, 38.8), 1)
        oxygen_flow = 0.0
    else:
        progress = (sample_number - 60) / 15.0
        heart_rate = round(134 - 40 * progress)
        spo2 = round(85.5 + 10.0 * progress, 1)
        systolic = round(87 + 34 * progress)
        diastolic = round(55 + 23 * progress)
        respiratory_rate = round(32 - 14 * progress)
        temperature = round(38.2 - 0.8 * progress, 1)
        oxygen_flow = 6.0

    return (
        heart_rate,
        bounded(spo2, 82.0, 99.5),
        bounded(systolic, 82, 135),
        bounded(diastolic, 50, 85),
        bounded(respiratory_rate, 14, 34),
        bounded(temperature, 36.5, 38.8),
        oxygen_flow,
    )


def bed_04_vitals(sample_number, profile):
    if sample_number < 65 or sample_number > 90:
        return stable_vitals(profile)

    if sample_number <= 76:
        return (
            random.randint(132, 145),
            round(random.uniform(92.0, 96.0), 1),
            random.randint(82, 89),
            random.randint(50, 60),
            random.randint(26, 34),
            round(random.uniform(37.5, 38.8), 1),
            profile["oxygen_flow_lpm"],
        )

    progress = (sample_number - 76) / 14.0
    return (
        round(138 - 48 * progress),
        round(93.0 + 4.0 * progress, 1),
        round(86 + 35 * progress),
        round(56 + 22 * progress),
        round(31 - 13 * progress),
        round(38.2 - 0.8 * progress, 1),
        profile["oxygen_flow_lpm"],
    )


def classify_vitals(heart_rate, spo2, systolic, diastolic, map_value,
                    respiratory_rate, temperature):
    if spo2 < 90.0 and heart_rate > 120:
        return "CRITICAL_ALERT", "Combined Cardiorespiratory Distress"
    if spo2 < 90.0:
        return "CRITICAL_ALERT", "Acute Hypoxia (SpO2 < 90%)"
    if heart_rate > 120:
        return "CRITICAL_ALERT", "Severe Tachycardia (HR > 120 bpm)"

    warning = (
        spo2 < 95.0
        or heart_rate > 95
        or systolic < 90
        or diastolic < 60
        or map_value < 65.0
        or respiratory_rate >= 24
        or temperature >= 38.0
    )
    if warning:
        return "WARNING", "None"
    return "NORMAL", "None"


def create_record(record_id, timestamp, profile, sample_number):
    bed_id = profile["bed_id"]
    if bed_id == "BED-02":
        vitals = bed_02_vitals(sample_number, profile)
    elif bed_id == "BED-04":
        vitals = bed_04_vitals(sample_number, profile)
    else:
        vitals = stable_vitals(profile)

    (heart_rate, spo2, systolic, diastolic, respiratory_rate,
     temperature, oxygen_flow) = vitals
    map_value = round(diastolic + (systolic - diastolic) / 3.0, 1)
    if not math.isfinite(map_value):
        raise ValueError("Generated MAP must be a finite number")
    clinical_status, alert_reason = classify_vitals(
        heart_rate,
        spo2,
        systolic,
        diastolic,
        map_value,
        respiratory_rate,
        temperature,
    )

    return {
        "record_id": record_id,
        "timestamp": timestamp.strftime("%Y-%m-%d %H:%M:%S"),
        "bed_id": bed_id,
        "patient_id": profile["patient_id"],
        "age": profile["age"],
        "gender": profile["gender"],
        "diagnosis": profile["diagnosis"],
        "heart_rate_bpm": heart_rate,
        "spo2_percent": spo2,
        "systolic_bp_mmhg": systolic,
        "diastolic_bp_mmhg": diastolic,
        "map_mmhg": map_value,
        "respiratory_rate_bpm": respiratory_rate,
        "body_temp_celsius": temperature,
        "oxygen_flow_lpm": oxygen_flow,
        "clinical_status": clinical_status,
        "alert_reason": alert_reason,
    }


def generate_dataset(output_path=OUTPUT_FILE):
    random.seed(42)
    with open(output_path, "w", newline="", encoding="utf-8") as dataset_file:
        writer = csv.DictWriter(dataset_file, fieldnames=FIELDNAMES)
        writer.writeheader()
        record_id = 1
        for sample_index in range(ROWS_PER_BED):
            timestamp = START_TIME + datetime.timedelta(
                seconds=sample_index * SAMPLE_INTERVAL_SECONDS
            )
            sample_number = sample_index + 1
            for profile in BED_PROFILES:
                writer.writerow(
                    create_record(record_id, timestamp, profile, sample_number)
                )
                record_id += 1


def main():
    generate_dataset()
    print("Generated {0} rows in {1}".format(
        ROWS_PER_BED * len(BED_PROFILES), OUTPUT_FILE
    ))


if __name__ == "__main__":
    main()
