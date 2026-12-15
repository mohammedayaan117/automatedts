"""Multi-threaded TCP nursing console and built-in HTTP telemetry dashboard."""

import http.server
import json
import os
import socket
import threading
import time
import winsound


HOST = "0.0.0.0"
PORT = 5000
HTTP_HOST = "127.0.0.1"
HTTP_PORTS = (8080, 8090, 8888)
AUDIT_FILE = "ward_audit_log.csv"
DASHBOARD_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "dashboard.html"
)
MAX_PACKET_BYTES = 65536
MAX_RECENT_EVENTS = 50
MAX_RECENT_PACKETS = 60
console_lock = threading.Lock()
audit_lock = threading.Lock()
sequence_lock = threading.Lock()
state_lock = threading.Lock()
alarm_lock = threading.Lock()
alarm_stop_event = threading.Event()
is_playing_alarm = False
last_seq_by_bed = {}
latest_beds = {}
recent_events = []
recent_packets = []
total_packets_captured = 0


def utc_timestamp():
    now = time.time()
    seconds = int(now)
    milliseconds = int((now - seconds) * 1000)
    return "{0}.{1:03d}Z".format(
        time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)),
        milliseconds,
    )


def print_console(message):
    """Keep terminal output from different client threads from interleaving."""
    with console_lock:
        print(message, flush=True)


def _play_fire_alarm():
    global is_playing_alarm
    playback_failed = False
    try:
        while not alarm_stop_event.is_set():
            winsound.Beep(1200, 200)
            if alarm_stop_event.is_set():
                break
            winsound.Beep(800, 200)
    except RuntimeError as error:
        playback_failed = True
        print_console("[AUDIO ERROR] Unable to play fire alarm: {0}".format(error))
    finally:
        with alarm_lock:
            is_playing_alarm = False
        if not playback_failed and has_active_critical_bed():
            play_jingle_bells()


def play_jingle_bells():
    """Start a non-blocking alternating fire alarm for active critical beds."""
    global is_playing_alarm
    with alarm_lock:
        if is_playing_alarm:
            alarm_stop_event.clear()
            return
        alarm_stop_event.clear()
        is_playing_alarm = True

    alarm_thread = threading.Thread(
        target=_play_fire_alarm,
        name="fire-alarm",
        daemon=True,
    )
    try:
        alarm_thread.start()
    except RuntimeError as error:
        with alarm_lock:
            is_playing_alarm = False
        print_console("[AUDIO ERROR] Unable to start fire alarm: {0}".format(error))


def has_active_critical_bed():
    """Return whether a connected monitor currently has critical vitals."""
    with state_lock:
        return any(
            bed["connection_status"] == "CONNECTED" and bed["alert_triggered"]
            for bed in latest_beds.values()
        )


def sync_fire_alarm():
    """Keep the siren active while any connected bed remains critical."""
    if has_active_critical_bed():
        play_jingle_bells()
    else:
        alarm_stop_event.set()


def csv_cell(value):
    """Escape one CSV value without importing another module."""
    text = "" if value is None else str(value)
    if any(character in text for character in (",", '"', "\r", "\n")):
        return '"' + text.replace('"', '""') + '"'
    return text


def log_event(event_type, bed_id="", patient_name="", seq_num="", details="",
              latency_ms="", alert_triggered=False):
    """Append an audit row and publish the event to the browser dashboard."""
    event_time = utc_timestamp()
    fields = [
        event_time, event_type, bed_id, patient_name, seq_num, details, latency_ms
    ]
    with audit_lock:
        with open(AUDIT_FILE, "a", newline="", encoding="utf-8") as audit_file:
            audit_file.write(",".join(csv_cell(value) for value in fields) + "\n")

    event = {
        "timestamp": event_time,
        "event_type": event_type,
        "bed_id": bed_id,
        "patient_name": patient_name,
        "seq_num": seq_num,
        "details": details,
        "latency_ms": latency_ms,
        "alert_triggered": alert_triggered,
    }
    with state_lock:
        recent_events.insert(0, event)
        del recent_events[MAX_RECENT_EVENTS:]


def initialize_audit_file():
    """Create the audit CSV and its header if it is missing or empty."""
    header = (
        "event_time_utc,event_type,bed_id,patient_name,seq_num,details,"
        "latency_ms\n"
    )
    with audit_lock:
        with open(AUDIT_FILE, "a+", newline="", encoding="utf-8") as audit_file:
            audit_file.seek(0)
            if not audit_file.read(1):
                audit_file.write(header)


def record_packet(raw_packet, client_address):
    """Keep a bounded copy of received packet text for the web inspector."""
    global total_packets_captured
    packet_entry = {
        "timestamp": utc_timestamp(),
        "source_address": client_address[0],
        "source_port": client_address[1],
        "tcp_port": PORT,
        "raw": raw_packet[:1000],
    }
    with state_lock:
        total_packets_captured += 1
        recent_packets.insert(0, packet_entry)
        del recent_packets[MAX_RECENT_PACKETS:]


def numeric_field(value):
    """Return a finite numeric value from optional dataset fields, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def warning_vitals(hr, spo2):
    """Match the dashboard's noncritical warning ranges."""
    return hr < 60 or 100 < hr <= 120 or 90 <= spo2 <= 94


def update_bed_state(packet, bed_id, patient_name, seq_num, hr, spo2,
                     alert_triggered, alert_reason, latency_ms):
    """Publish the latest validated vitals for one bed under the state lock."""
    if alert_triggered:
        clinical_status = "CRITICAL_ALERT"
    elif packet.get("clinical_status") == "WARNING" or warning_vitals(hr, spo2):
        clinical_status = "WARNING"
    else:
        clinical_status = "NORMAL"

    bed_state = {
        "bed_id": bed_id,
        "patient_name": patient_name,
        "patient_id": packet.get("patient_id", ""),
        "record_id": packet.get("record_id", ""),
        "hr": hr,
        "spo2": spo2,
        "systolic_bp_mmhg": numeric_field(packet.get("systolic_bp_mmhg")),
        "diastolic_bp_mmhg": numeric_field(packet.get("diastolic_bp_mmhg")),
        "map_mmhg": numeric_field(packet.get("map_mmhg")),
        "seq_num": seq_num,
        "alert_triggered": alert_triggered,
        "alert_status": "CRITICAL_ALERT" if alert_triggered else clinical_status,
        "alert_reason": alert_reason or packet.get("alert_reason", "None"),
        "clinical_status": clinical_status,
        "connection_status": "CONNECTED",
        "last_seen": utc_timestamp(),
        "latency_ms": round(latency_ms, 2),
        "dataset_timestamp": packet.get("dataset_timestamp", ""),
    }
    with state_lock:
        latest_beds[bed_id] = bed_state


def mark_bed_disconnected(bed_id):
    """Mark a previously reported bed offline while retaining its last vitals."""
    if not bed_id:
        return
    with state_lock:
        bed_state = latest_beds.get(bed_id)
        if bed_state is not None:
            bed_state["connection_status"] = "DISCONNECTED"
            bed_state["disconnected_at"] = utc_timestamp()
    sync_fire_alarm()


def dashboard_snapshot():
    """Copy shared dashboard state so HTTP serialization never holds its lock."""
    with state_lock:
        return {
            "server_time": utc_timestamp(),
            "beds": [dict(bed) for bed in latest_beds.values()],
            "events": [dict(event) for event in recent_events],
            "packets": [dict(packet) for packet in recent_packets],
            "total_packets_captured": total_packets_captured,
        }


class DashboardHandler(http.server.BaseHTTPRequestHandler):
    """Serve the single-file UI and the current shared telemetry snapshot."""

    def do_GET(self):
        status = 200
        content_type = "text/html; charset=utf-8"
        try:
            if self.path == "/":
                with open(DASHBOARD_FILE, "rb") as dashboard_file:
                    body = dashboard_file.read()
            elif self.path == "/api/vitals":
                content_type = "application/json; charset=utf-8"
                body = json.dumps(
                    dashboard_snapshot(),
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            else:
                status = 404
                content_type = "text/plain; charset=utf-8"
                body = b"Not Found"
        except Exception as error:
            status = 500
            content_type = "text/plain; charset=utf-8"
            body = b"Internal Server Error"
            print_console(
                "[HTTP ERROR] GET {0}: {1}".format(self.path, error)
            )

        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except OSError as error:
            print_console("[HTTP WRITE ERROR] {0}".format(error))

    def log_message(self, format_string, *args):
        print_console("[HTTP] " + format_string % args)


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_dashboard_server():
    """Bind the first available configured HTTP port."""
    for http_port in HTTP_PORTS:
        try:
            return ReusableThreadingHTTPServer(
                (HTTP_HOST, http_port), DashboardHandler
            )
        except OSError as error:
            print_console(
                "[HTTP PORT UNAVAILABLE] {0}: {1}".format(http_port, error)
            )
    raise OSError("Unable to bind the dashboard on ports 8080, 8090, or 8888")


def detect_local_ip():
    """Find the IPv4 address selected for traffic leaving this laptop."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        address = probe.getsockname()[0]
        if not address.startswith("127."):
            return address
    except OSError:
        pass
    finally:
        probe.close()

    try:
        for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = result[4][0]
            if not address.startswith("127."):
                return address
    except OSError:
        pass
    return None


def send_response(client_socket, response):
    """Write one newline-delimited JSON response to the TCP stream."""
    encoded = json.dumps(response, separators=(",", ":")).encode("utf-8")
    client_socket.sendall(encoded + b"\n")


def handle_bedside_client(client_socket, client_address):
    """Receive and process packets from one bedside monitor connection."""
    expected_bed_id = ""
    packet_buffer = b""

    print_console(
        "\033[36m[CONNECTED]\033[0m Bedside node at {0}:{1}".format(
            client_address[0], client_address[1]
        )
    )
    log_event("CLIENT_CONNECTED", details="{0}:{1}".format(
        client_address[0], client_address[1]
    ))

    try:
        while True:
            # recv() reads stream bytes, not guaranteed whole application packets.
            chunk = client_socket.recv(1024)
            if not chunk:
                break
            packet_buffer += chunk

            if len(packet_buffer) > MAX_PACKET_BYTES and b"\n" not in packet_buffer:
                print_console("[PROTOCOL ERROR] Oversized unterminated packet.")
                log_event("PROTOCOL_ERROR", details="Oversized packet")
                break

            while b"\n" in packet_buffer:
                raw_packet, packet_buffer = packet_buffer.split(b"\n", 1)
                if not raw_packet:
                    continue
                if len(raw_packet) > MAX_PACKET_BYTES:
                    print_console("[PROTOCOL ERROR] Oversized packet.")
                    log_event("PROTOCOL_ERROR", details="Oversized packet")
                    try:
                        send_response(client_socket, {
                            "status": "NACK",
                            "alert_triggered": False,
                            "error": "Packet exceeds maximum size",
                        })
                    except OSError:
                        return
                    continue

                raw_text = raw_packet.decode("utf-8", errors="replace")
                record_packet(raw_text, client_address)
                bed_id = ""
                patient_name = ""
                seq_num = ""
                try:
                    packet = json.loads(raw_packet.decode("utf-8"))
                    if not isinstance(packet, dict):
                        raise ValueError("JSON packet must be an object")

                    bed_id = packet.get("bed_id")
                    patient_name = packet.get("patient_name")
                    seq_num = packet.get("seq_num")
                    hr = packet.get("hr")
                    spo2 = packet.get("spo2")
                    timestamp = packet.get("timestamp")

                    if not isinstance(bed_id, str) or not bed_id:
                        raise ValueError("bed_id must be a non-empty string")
                    if not isinstance(patient_name, str) or not patient_name:
                        raise ValueError("patient_name must be a non-empty string")
                    if isinstance(seq_num, bool) or not isinstance(seq_num, int):
                        raise ValueError("seq_num must be an integer")
                    for field_name, value in (("hr", hr), ("spo2", spo2)):
                        if isinstance(value, bool) or not isinstance(
                                value, (int, float)):
                            raise ValueError("{0} must be numeric".format(field_name))
                        if value != value or value in (float("inf"), float("-inf")):
                            raise ValueError("{0} must be finite".format(field_name))
                    if isinstance(timestamp, bool) or not isinstance(
                            timestamp, (int, float)):
                        raise ValueError("timestamp must be a Unix timestamp")
                    if timestamp != timestamp or timestamp in (
                            float("inf"), float("-inf")):
                        raise ValueError("timestamp must be finite")
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
                    error_text = str(error)
                    print_console("\033[1;33m[INVALID PACKET]\033[0m " + error_text)
                    log_event("INVALID_PACKET", bed_id, patient_name, seq_num,
                              error_text)
                    try:
                        send_response(client_socket, {
                            "status": "NACK",
                            "alert_triggered": False,
                            "error": error_text,
                        })
                    except OSError:
                        return
                    continue

                expected_bed_id = bed_id
                with sequence_lock:
                    expected_before = last_seq_by_bed.get(bed_id, 0) + 1
                    sequence_ok = seq_num == expected_before
                    missed_packets = max(0, seq_num - expected_before)
                    if seq_num >= expected_before:
                        last_seq_by_bed[bed_id] = seq_num
                    next_expected_seq_num = last_seq_by_bed.get(bed_id, 0) + 1

                latency_ms = max(0.0, (time.time() - timestamp) * 1000.0)
                breaches = []
                if spo2 < 90:
                    breaches.append("Hypoxia (SpO2 {0}%)".format(spo2))
                if hr > 120:
                    breaches.append("Tachycardia (HR {0} bpm)".format(hr))
                alert_triggered = bool(breaches)
                alert_reason = ", ".join(breaches)
                warning_triggered = (
                    not alert_triggered and (
                        packet.get("clinical_status") == "WARNING"
                        or warning_vitals(hr, spo2)
                    )
                )

                update_bed_state(
                    packet,
                    bed_id,
                    patient_name,
                    seq_num,
                    hr,
                    spo2,
                    alert_triggered,
                    alert_reason,
                    latency_ms,
                )
                sync_fire_alarm()

                if not sequence_ok:
                    if missed_packets:
                        sequence_detail = "sequence gap; {0} packet(s) missing".format(
                            missed_packets
                        )
                    else:
                        sequence_detail = "duplicate or out-of-order sequence"
                    print_console(
                        "\033[1;33m[SEQUENCE WARNING]\033[0m {0} seq={1}; "
                        "expected={2} ({3})".format(
                            bed_id, seq_num, expected_before, sequence_detail
                        )
                    )
                    log_event("SEQUENCE_WARNING", bed_id, patient_name, seq_num,
                              sequence_detail)

                if alert_triggered:
                    message = (
                        "\033[1;31m[CRITICAL ALERT] {0} | Patient: {1} | "
                        "seq={2} | {3} | Latency: {4:.2f} ms\033[0m"
                    ).format(
                        bed_id, patient_name, seq_num, alert_reason, latency_ms
                    )
                    print_console(message)
                    log_event(
                        "CRITICAL_ALERT",
                        bed_id,
                        patient_name,
                        seq_num,
                        alert_reason,
                        "{0:.2f}".format(latency_ms),
                        alert_triggered=True,
                    )
                elif warning_triggered:
                    warning_details = "HR={0}, SpO2={1}".format(hr, spo2)
                    print_console(
                        "\033[1;33m[WARNING]\033[0m {0} | Patient: {1} | "
                        "seq={2} | {3}".format(
                            bed_id, patient_name, seq_num, warning_details
                        )
                    )
                    log_event(
                        "WARNING", bed_id, patient_name, seq_num,
                        warning_details, "{0:.2f}".format(latency_ms)
                    )
                else:
                    print_console(
                        "\033[32m[NORMAL]\033[0m {0} | Patient: {1} | "
                        "seq={2} (sequence OK) | HR={3} bpm | SpO2={4}% | "
                        "Latency={5:.2f} ms\033[0m".format(
                            bed_id, patient_name, seq_num, hr, spo2, latency_ms
                        )
                    )
                    log_event(
                        "NORMAL", bed_id, patient_name, seq_num,
                        "HR={0}, SpO2={1}".format(hr, spo2),
                        "{0:.2f}".format(latency_ms)
                    )

                try:
                    send_response(client_socket, {
                        "status": "ACK",
                        "alert_triggered": alert_triggered,
                        "seq_num": seq_num,
                        "sequence_ok": sequence_ok,
                        "next_expected_seq_num": next_expected_seq_num,
                    })
                except OSError:
                    return

    except (ConnectionResetError, OSError) as error:
        print_console("[NETWORK ERROR] {0}".format(error))
        log_event("NETWORK_ERROR", details=str(error))
    finally:
        client_socket.close()
        mark_bed_disconnected(expected_bed_id)
        print_console("[DISCONNECTED] Bedside node {0}:{1}".format(
            client_address[0], client_address[1]
        ))
        log_event("CLIENT_DISCONNECTED", details="{0}:{1}".format(
            client_address[0], client_address[1]
        ))


def main():
    initialize_audit_file()
    tcp_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp_server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    http_server = None

    try:
        # socket() creates an IPv4 TCP endpoint; bind() reserves its local address.
        tcp_server.bind((HOST, PORT))
        # listen() queues connections; accept() below returns each bedside client.
        tcp_server.listen()

        http_server = create_dashboard_server()
        actual_http_port = http_server.server_address[1]
        http_thread = threading.Thread(
            target=http_server.serve_forever,
            name="icu-dashboard-http",
            daemon=True,
        )
        http_thread.start()

        print_console(
            "\033[1mNursing console listening on {0}:{1}\033[0m".format(HOST, PORT)
        )
        print_console(
            "\033[1mLive dashboard: http://{0}:{1}/\033[0m".format(
                HTTP_HOST, actual_http_port
            )
        )
        local_ip = detect_local_ip()
        if local_ip:
            print_console(
                "\033[1mShare this LAN address with the bedside laptop: "
                "{0}:{1}\033[0m".format(local_ip, PORT)
            )
        else:
            print_console(
                "[NETWORK] Could not detect the LAN IPv4 address; "
                "check the active Wi-Fi adapter."
            )

        while True:
            client_socket, client_address = tcp_server.accept()
            client_thread = threading.Thread(
                target=handle_bedside_client,
                args=(client_socket, client_address),
                name="bedside-{0}".format(client_address[1]),
                daemon=True,
            )
            client_thread.start()
    except KeyboardInterrupt:
        print_console("\nStopping nursing console and dashboard...")
    finally:
        tcp_server.close()
        if http_server is not None:
            http_server.shutdown()
            http_server.server_close()


if __name__ == "__main__":
    main()
