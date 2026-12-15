"""Tests for dataset generation and CSV-backed bedside replay."""

import csv
import datetime
import math
import pathlib
import tempfile
import unittest

import generate_icu_dataset


class IcuDatasetTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.dataset_path = str(
            pathlib.Path(self.temp_dir.name) / "icu_ward_telemetry_dataset.csv"
        )
        generate_icu_dataset.generate_dataset(self.dataset_path)
        with open(self.dataset_path, newline="", encoding="utf-8") as dataset_file:
            self.rows = list(csv.DictReader(dataset_file))

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_schema_row_ids_and_two_second_per_bed_sampling(self):
        self.assertEqual(len(self.rows), 500)
        self.assertEqual(
            list(self.rows[0].keys()), list(generate_icu_dataset.FIELDNAMES)
        )
        self.assertEqual(
            [int(row["record_id"]) for row in self.rows],
            list(range(1, 501)),
        )

        for bed_id in generate_icu_dataset.BED_PROFILES:
            bed_rows = [
                row for row in self.rows if row["bed_id"] == bed_id["bed_id"]
            ]
            self.assertEqual(len(bed_rows), 125)
            timestamps = [
                datetime.datetime.strptime(
                    row["timestamp"], "%Y-%m-%d %H:%M:%S"
                )
                for row in bed_rows
            ]
            self.assertTrue(all(
                (later - earlier).total_seconds() == 2
                for earlier, later in zip(timestamps, timestamps[1:])
            ))

    def test_clinical_ranges_and_derived_map_for_every_record(self):
        for row in self.rows:
            heart_rate = int(row["heart_rate_bpm"])
            spo2 = float(row["spo2_percent"])
            systolic = int(row["systolic_bp_mmhg"])
            diastolic = int(row["diastolic_bp_mmhg"])
            map_value = float(row["map_mmhg"])
            respiratory_rate = int(row["respiratory_rate_bpm"])
            temperature = float(row["body_temp_celsius"])
            oxygen_flow = float(row["oxygen_flow_lpm"])

            self.assertTrue(65 <= heart_rate <= 145)
            self.assertTrue(82.0 <= spo2 <= 99.5)
            self.assertTrue(82 <= systolic <= 135)
            self.assertTrue(50 <= diastolic <= 85)
            self.assertTrue(14 <= respiratory_rate <= 34)
            self.assertTrue(36.5 <= temperature <= 38.8)
            self.assertIn(oxygen_flow, (0.0, 2.0, 6.0))
            self.assertTrue(math.isclose(
                map_value,
                round(diastolic + (systolic - diastolic) / 3.0, 1),
            ))

    def test_bed_02_oxygen_drop_hypoxia_and_recovery(self):
        bed_rows = [row for row in self.rows if row["bed_id"] == "BED-02"]
        self.assertTrue(all(
            row["clinical_status"] == "NORMAL" for row in bed_rows[:39]
        ))

        event_rows = bed_rows[39:60]
        self.assertTrue(all(row["oxygen_flow_lpm"] == "0.0" for row in event_rows))
        self.assertEqual(float(bed_rows[51]["spo2_percent"]), 84.5)
        self.assertGreater(int(bed_rows[51]["heart_rate_bpm"]), 120)
        self.assertTrue(any(
            row["alert_reason"] == "Combined Cardiorespiratory Distress"
            for row in event_rows
        ))
        self.assertEqual(bed_rows[60]["oxygen_flow_lpm"], "6.0")
        self.assertEqual(bed_rows[75]["clinical_status"], "NORMAL")

    def test_bed_04_tachycardia_and_hypotension(self):
        bed_rows = [row for row in self.rows if row["bed_id"] == "BED-04"]
        event_rows = bed_rows[64:76]
        self.assertTrue(all(
            int(row["heart_rate_bpm"]) > 130
            and int(row["systolic_bp_mmhg"]) < 90
            and row["clinical_status"] == "CRITICAL_ALERT"
            and row["alert_reason"] == "Severe Tachycardia (HR > 120 bpm)"
            for row in event_rows
        ))
        self.assertEqual(bed_rows[89]["clinical_status"], "NORMAL")

if __name__ == "__main__":
    unittest.main()
