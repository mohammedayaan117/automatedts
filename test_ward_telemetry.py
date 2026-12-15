"""Focused standard-library tests for the ICU ward telemetry simulator."""

import csv
import http.client
import http.server
import json
import pathlib
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

import bedside_simulator_app
import nurse_station_server
import patient_bedside_client


class WardTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.audit_path = str(pathlib.Path(self.temp_dir.name) / "audit.csv")
        self.audit_patch = patch.object(
            nurse_station_server, "AUDIT_FILE", self.audit_path
        )
        self.audit_patch.start()
        self.console_patch = patch.object(nurse_station_server, "print_console")
        self.console_patch.start()
        self.audio_patch = patch.object(nurse_station_server, "play_jingle_bells")
        self.audio_patch.start()
        with nurse_station_server.sequence_lock:
            nurse_station_server.last_seq_by_bed.clear()
        with nurse_station_server.state_lock:
            nurse_station_server.latest_beds.clear()
            nurse_station_server.recent_events.clear()
            nurse_station_server.recent_packets.clear()
            nurse_station_server.total_packets_captured = 0
        nurse_station_server.initialize_audit_file()

    def tearDown(self):
        self.audio_patch.stop()
        self.console_patch.stop()
        self.audit_patch.stop()
        self.temp_dir.cleanup()

    def start_handler(self):
        server_socket, client_socket = socket.socketpair()
        client_socket.settimeout(2)
        handler = threading.Thread(
            target=nurse_station_server.handle_bedside_client,
            args=(server_socket, ("local-test", 1)),
        )
        handler.start()
        return client_socket, handler

    @staticmethod
    def receive_json_line(client_socket):
        response_buffer = b""
        while b"\n" not in response_buffer:
            response_buffer += client_socket.recv(1024)
        response, _ = response_buffer.split(b"\n", 1)
        return json.loads(response.decode("utf-8"))

    @staticmethod
    def encode_packet(seq_num, hr=80, spo2=98, bed_id="BED-TEST"):
        packet = {
            "bed_id": bed_id,
            "patient_name": "Test_Patient",
            "seq_num": seq_num,
            "hr": hr,
            "spo2": spo2,
            "timestamp": 1_800_000_000,
        }
        return (json.dumps(packet) + "\n").encode("utf-8")

    def close_handler(self, client_socket, handler):
        client_socket.close()
        handler.join(timeout=2)
        self.assertFalse(handler.is_alive(), "client handler did not stop")

    def read_audit_events(self):
        with open(self.audit_path, newline="", encoding="utf-8") as audit_file:
            return list(csv.DictReader(audit_file))

    def test_critical_threshold_boundary_remains_noncritical_and_logs_warning(self):
        client_socket, handler = self.start_handler()
        try:
            client_socket.sendall(self.encode_packet(1, hr=120, spo2=90))
            response = self.receive_json_line(client_socket)
            self.assertEqual(response["status"], "ACK")
            self.assertTrue(response["sequence_ok"])
            self.assertFalse(response["alert_triggered"])
        finally:
            self.close_handler(client_socket, handler)

        audit_event_types = [row["event_type"] for row in self.read_audit_events()]
        self.assertIn("WARNING", audit_event_types)
        self.assertNotIn("CRITICAL_ALERT", audit_event_types)
        snapshot = nurse_station_server.dashboard_snapshot()
        bed = next(
            item for item in snapshot["beds"] if item["bed_id"] == "BED-TEST"
        )
        self.assertEqual(bed["hr"], 120)
        self.assertEqual(bed["spo2"], 90)
        self.assertEqual(bed["seq_num"], 1)
        self.assertFalse(bed["alert_triggered"])
        self.assertEqual(bed["clinical_status"], "WARNING")
        self.assertEqual(bed["connection_status"], "DISCONNECTED")
        self.assertEqual(len(snapshot["packets"]), 1)
        self.assertEqual(snapshot["packets"][0]["tcp_port"], 5000)
        self.assertEqual(snapshot["total_packets_captured"], 1)
        self.assertEqual(snapshot["events"][0]["event_type"], "CLIENT_DISCONNECTED")

    def test_both_critical_thresholds_trigger_and_are_audited(self):
        client_socket, handler = self.start_handler()
        try:
            client_socket.sendall(self.encode_packet(1, hr=121, spo2=89))
            response = self.receive_json_line(client_socket)
            self.assertEqual(response["status"], "ACK")
            self.assertTrue(response["alert_triggered"])
        finally:
            self.close_handler(client_socket, handler)
        nurse_station_server.play_jingle_bells.assert_called_once()
        alerts = [
            row for row in self.read_audit_events()
            if row["event_type"] == "CRITICAL_ALERT"
        ]
        self.assertEqual(len(alerts), 1)
        self.assertIn("Hypoxia", alerts[0]["details"])
        self.assertIn("Tachycardia", alerts[0]["details"])

    def test_fragmented_packet_and_sequence_gap_across_reconnect(self):
        first_socket, first_handler = self.start_handler()
        try:
            packet = self.encode_packet(1)
            first_socket.sendall(packet[:12])
            first_socket.sendall(packet[12:])
            first_ack = self.receive_json_line(first_socket)
            self.assertTrue(first_ack["sequence_ok"])

            first_socket.sendall(self.encode_packet(3))
            gap_ack = self.receive_json_line(first_socket)
            self.assertFalse(gap_ack["sequence_ok"])
            self.assertEqual(gap_ack["next_expected_seq_num"], 4)
        finally:
            self.close_handler(first_socket, first_handler)

        second_socket, second_handler = self.start_handler()
        try:
            second_socket.sendall(self.encode_packet(4))
            reconnect_ack = self.receive_json_line(second_socket)
            self.assertTrue(reconnect_ack["sequence_ok"])
            self.assertEqual(reconnect_ack["next_expected_seq_num"], 5)
        finally:
            self.close_handler(second_socket, second_handler)

        events = [row["event_type"] for row in self.read_audit_events()]
        self.assertIn("SEQUENCE_WARNING", events)

    def test_malformed_packet_gets_nack_without_stopping_connection(self):
        client_socket, handler = self.start_handler()
        try:
            client_socket.sendall(b"not-json\n")
            rejected = self.receive_json_line(client_socket)
            self.assertEqual(rejected["status"], "NACK")

            client_socket.sendall(self.encode_packet(1))
            accepted = self.receive_json_line(client_socket)
            self.assertEqual(accepted["status"], "ACK")
            self.assertTrue(accepted["sequence_ok"])
        finally:
            self.close_handler(client_socket, handler)

        events = [row["event_type"] for row in self.read_audit_events()]
        self.assertIn("INVALID_PACKET", events)
        self.assertIn("NORMAL", events)

    def test_simulated_bedside_packet_is_accepted_over_tcp(self):
        state = patient_bedside_client.create_bed_state("BED-01")
        packet = patient_bedside_client.create_packet(state)
        client_socket, handler = self.start_handler()
        try:
            client_socket, response = patient_bedside_client.send_packet(
                packet,
                client_socket,
                "BED-01",
                threading.Event(),
            )
            self.assertEqual(response["status"], "ACK")
            self.assertEqual(response["seq_num"], 1)
            self.assertTrue(response["sequence_ok"])
        finally:
            self.close_handler(client_socket, handler)

        snapshot = nurse_station_server.dashboard_snapshot()
        bed = next(item for item in snapshot["beds"] if item["bed_id"] == "BED-01")
        self.assertEqual(bed["hr"], packet["hr"])
        self.assertEqual(bed["spo2"], packet["spo2"])


class DashboardHttpTests(unittest.TestCase):
    def setUp(self):
        self.server = nurse_station_server.ReusableThreadingHTTPServer(
            ("127.0.0.1", 0), nurse_station_server.DashboardHandler
        )
        self.server_thread = threading.Thread(target=self.server.serve_forever)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2)
        self.assertFalse(self.server_thread.is_alive())

    def get(self, path):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_address[1], timeout=2
        )
        connection.request("GET", path)
        response = connection.getresponse()
        body = response.read()
        headers = response.headers
        status = response.status
        connection.close()
        return status, headers, body

    def test_dashboard_and_api_send_complete_http_responses(self):
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertIn(b"ACTIVATE ALARM AUDIO", body)
        for expected_id in (
            b"view-nurse", b"view-hospital", b"view-cns",
            b"critical-count", b"ward-table-body", b"sequence-table-body",
        ):
            self.assertIn(expected_id, body)

        status, headers, body = self.get("/api/vitals")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(int(headers["Content-Length"]), len(body))
        payload = json.loads(body)
        self.assertIsInstance(payload, dict)
        self.assertIn("total_packets_captured", payload)

    def test_dashboard_file_error_returns_a_valid_500_response(self):
        missing_path = str(pathlib.Path.cwd() / "missing-dashboard-for-test.html")
        with patch.object(nurse_station_server, "DASHBOARD_FILE", missing_path):
            status, headers, body = self.get("/")
        self.assertEqual(status, 500)
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertIn(b"Internal Server Error", body)

        with patch.object(
            nurse_station_server,
            "dashboard_snapshot",
            side_effect=RuntimeError("test failure"),
        ):
            status, headers, body = self.get("/api/vitals")
        self.assertEqual(status, 500)
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertEqual(body, b"Internal Server Error")

    def test_http_server_falls_back_when_primary_port_is_unavailable(self):
        occupied_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupied_socket.bind((nurse_station_server.HTTP_HOST, 0))
        occupied_socket.listen()
        occupied_port = occupied_socket.getsockname()[1]
        server = None
        try:
            with patch.object(
                nurse_station_server, "HTTP_PORTS", (occupied_port, 0)
            ):
                server = nurse_station_server.create_dashboard_server()
            self.assertNotEqual(server.server_address[1], occupied_port)
            self.assertGreater(server.server_address[1], 0)
        finally:
            if server is not None:
                server.server_close()
            occupied_socket.close()


class InteractiveBedsideTests(unittest.TestCase):
    def setUp(self):
        with bedside_simulator_app.state_lock:
            bedside_simulator_app.bedside_state.update({
                "hr": 78,
                "spo2": 98,
                "status": "Connecting to Nurse Station...",
                "last_sent": "",
                "error": "",
                "alert_triggered": False,
            })
        self.server = bedside_simulator_app.ReusableThreadingHTTPServer(
            (bedside_simulator_app.HTTP_HOST, 0),
            bedside_simulator_app.BedsidePanelHandler,
        )
        self.server_thread = threading.Thread(target=self.server.serve_forever)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2)
        self.assertFalse(self.server_thread.is_alive())

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection(
            "localhost", self.server.server_address[1], timeout=2
        )
        headers = {}
        if body is not None:
            body = json.dumps(body)
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        self.last_response_headers = response.headers
        result = response.status, response.read()
        connection.close()
        return result

    def test_control_panel_serves_ui_and_accepts_valid_slider_values(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(
            int(self.last_response_headers["Content-Length"]), len(body)
        )
        self.assertEqual(self.last_response_headers["Cache-Control"], "no-store")
        self.assertEqual(
            self.last_response_headers["Content-Type"], "text/html; charset=utf-8"
        )
        self.assertIn(b"Trigger Hypoxia (SpO2 85%)", body)
        self.assertIn(b"Trigger Tachycardia (HR 138)", body)
        self.assertIn(b"ACTIVATE BEDSIDE ALARM AUDIO", body)

        status, body = self.request(
            "POST", "/api/vitals", {"hr": 138, "spo2": 85}
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            int(self.last_response_headers["Content-Length"]), len(body)
        )
        self.assertEqual(self.last_response_headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(body), {
            "status": "updated", "hr": 138, "spo2": 85,
        })
        with bedside_simulator_app.state_lock:
            self.assertEqual(bedside_simulator_app.bedside_state["hr"], 138)
            self.assertEqual(bedside_simulator_app.bedside_state["spo2"], 85)

    def test_control_panel_rejects_values_outside_slider_ranges(self):
        status, body = self.request(
            "POST", "/api/vitals", {"hr": 181, "spo2": 98}
        )
        self.assertEqual(status, 400)
        self.assertEqual(
            int(self.last_response_headers["Content-Length"]), len(body)
        )
        self.assertEqual(self.last_response_headers["Cache-Control"], "no-store")
        self.assertIn("hr must be an integer", json.loads(body)["error"])

    def test_missing_ui_returns_complete_http_500_response(self):
        with patch.object(
            bedside_simulator_app, "UI_FILE", "missing-bedside-ui-for-test.html"
        ):
            status, body = self.request("GET", "/")
        self.assertEqual(status, 500)
        self.assertEqual(body, b"Internal Server Error")
        self.assertEqual(
            int(self.last_response_headers["Content-Length"]), len(body)
        )
        self.assertEqual(self.last_response_headers["Cache-Control"], "no-store")
        self.assertEqual(
            self.last_response_headers["Content-Type"], "text/plain; charset=utf-8"
        )

    def test_http_server_falls_back_when_primary_port_is_busy(self):
        occupied_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupied_socket.bind(("127.0.0.1", 0))
        occupied_socket.listen()
        occupied_port = occupied_socket.getsockname()[1]
        server = None
        try:
            with patch.object(
                bedside_simulator_app, "HTTP_PORTS", (occupied_port, 0)
            ):
                server = bedside_simulator_app.create_panel_server()
            self.assertEqual(server.server_address[0], "0.0.0.0")
            self.assertNotEqual(server.server_address[1], occupied_port)
            self.assertTrue(server.allow_reuse_address)
        finally:
            if server is not None:
                server.server_close()
            occupied_socket.close()

    def test_sender_transmits_current_values_as_acknowledged_tcp_json(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        stop_event = threading.Event()
        received_packets = []

        def receive_one_packet():
            connection, _ = listener.accept()
            connection.settimeout(2)
            buffer = b""
            while b"\n" not in buffer:
                buffer += connection.recv(1024)
            packet, _ = buffer.split(b"\n", 1)
            received_packets.append(json.loads(packet.decode("utf-8")))
            connection.sendall(b'{"status":"ACK","alert_triggered":true}\n')
            stop_event.set()
            connection.close()

        receiver = threading.Thread(target=receive_one_packet)
        receiver.start()
        with bedside_simulator_app.state_lock:
            bedside_simulator_app.bedside_state["hr"] = 138
            bedside_simulator_app.bedside_state["spo2"] = 85
        sender = threading.Thread(
            target=bedside_simulator_app.stream_vitals,
            args=("127.0.0.1", stop_event),
        )
        try:
            with patch.object(
                bedside_simulator_app, "TCP_PORT", listener.getsockname()[1]
            ):
                sender.start()
                sender.join(timeout=2)
            receiver.join(timeout=2)
        finally:
            stop_event.set()
            listener.close()

        self.assertFalse(sender.is_alive())
        self.assertFalse(receiver.is_alive())
        self.assertEqual(len(received_packets), 1)
        packet = received_packets[0]
        self.assertEqual(packet["bed_id"], "BED-01")
        self.assertEqual(packet["hr"], 138)
        self.assertEqual(packet["spo2"], 85)
        self.assertEqual(packet["seq_num"], 1)
        with bedside_simulator_app.state_lock:
            self.assertEqual(
                bedside_simulator_app.bedside_state["status"],
                "Sent to Nurse Station",
            )
            self.assertTrue(
                bedside_simulator_app.bedside_state["alert_triggered"]
            )


class BedsideSimulationTests(unittest.TestCase):
    def test_creates_four_beds_with_normal_resting_vitals(self):
        states = [
            patient_bedside_client.create_bed_state(bed_id)
            for bed_id in patient_bedside_client.BED_IDS
        ]
        self.assertEqual(
            [state["bed_id"] for state in states],
            ["BED-01", "BED-02", "BED-03", "BED-04"],
        )
        for state in states:
            self.assertTrue(68 <= state["hr"] <= 92)
            self.assertTrue(95 <= state["spo2"] <= 99)

    def test_normal_vitals_follow_configured_random_walk_steps(self):
        state = patient_bedside_client.create_bed_state("BED-01")
        state["hr"] = 80
        state["spo2"] = 97
        with patch.object(
            patient_bedside_client.random, "choice", side_effect=[2, -1]
        ):
            patient_bedside_client.advance_bed_state(state)
        self.assertEqual(state["hr"], 82)
        self.assertEqual(state["spo2"], 96)

    def test_each_emergency_has_five_critical_packets_then_recovers(self):
        scenarios = (
            ("hypoxia", "spo2", 84, 89),
            ("tachycardia", "hr", 124, 142),
        )
        for event_type, field, lower, upper in scenarios:
            with self.subTest(event_type=event_type):
                state = patient_bedside_client.create_bed_state("BED-01")
                state["emergency_type"] = event_type
                state["emergency_ticks_remaining"] = 5
                for _ in range(5):
                    patient_bedside_client.advance_bed_state(state)
                    self.assertTrue(lower <= state[field] <= upper)
                self.assertIsNone(state["emergency_type"])
                self.assertEqual(state["recovery_type"], event_type)

                for _ in range(12):
                    patient_bedside_client.advance_bed_state(state)
                    if state["recovery_type"] is None:
                        break
                self.assertIsNone(state["recovery_type"])
                self.assertTrue(68 <= state["hr"] <= 92)
                self.assertTrue(95 <= state["spo2"] <= 99)

    def test_scheduler_starts_a_five_packet_event_on_an_available_bed(self):
        states = {
            bed_id: patient_bedside_client.create_bed_state(bed_id)
            for bed_id in patient_bedside_client.BED_IDS
        }
        with patch.object(
            patient_bedside_client.random, "choice", side_effect=lambda values: values[0]
        ):
            selected = patient_bedside_client.schedule_emergency(
                states, threading.Lock()
            )
        self.assertEqual(selected, ("BED-01", "hypoxia"))
        self.assertEqual(
            states["BED-01"]["emergency_ticks_remaining"],
            patient_bedside_client.EMERGENCY_DURATION_PACKETS,
        )


if __name__ == "__main__":
    unittest.main()
