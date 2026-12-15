"""Interactive one-bed telemetry control panel and TCP bedside simulator."""

import http.server
import json
import os
import socket
import sys
import threading
import time


HTTP_HOST = "0.0.0.0"
HTTP_PORTS = (8000, 8001, 8002)
TCP_PORT = 5000
SEND_INTERVAL_SECONDS = 1.0
MAX_REQUEST_BYTES = 1024
UI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bedside_ui.html")

state_lock = threading.Lock()
bedside_state = {
    "hr": 78,
    "spo2": 98,
    "status": "Connecting to Nurse Station...",
    "last_sent": "",
    "error": "",
    "alert_triggered": False,
}


class BedsidePanelHandler(http.server.BaseHTTPRequestHandler):
    """Serve the local control panel and its small JSON state API."""

    def send_body(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            if self.path == "/":
                with open(UI_FILE, "rb") as ui_file:
                    body = ui_file.read()
                content_type = "text/html; charset=utf-8"
                status = 200
            elif self.path == "/api/state":
                with state_lock:
                    payload = dict(bedside_state)
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                content_type = "application/json; charset=utf-8"
                status = 200
            else:
                body = b'{"error":"Not Found"}'
                content_type = "application/json; charset=utf-8"
                status = 404
        except Exception as error:
            print("[HTTP ERROR] GET {0}: {1}".format(self.path, error), flush=True)
            body = b"Internal Server Error"
            content_type = "text/plain; charset=utf-8"
            status = 500

        try:
            self.send_body(status, content_type, body)
        except OSError as error:
            print("[HTTP WRITE ERROR] GET {0}: {1}".format(self.path, error), flush=True)

    def do_POST(self):
        if self.path != "/api/vitals":
            body = b'{"error":"Not Found"}'
            try:
                self.send_body(404, "application/json; charset=utf-8", body)
            except OSError as error:
                print("[HTTP WRITE ERROR] POST {0}: {1}".format(
                    self.path, error
                ), flush=True)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length <= 0 or content_length > MAX_REQUEST_BYTES:
                raise ValueError("Request body must be between 1 and 1024 bytes")
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Vitals payload must be a JSON object")
            hr = payload.get("hr")
            spo2 = payload.get("spo2")
            if isinstance(hr, bool) or not isinstance(hr, int) or not 40 <= hr <= 180:
                raise ValueError("hr must be an integer from 40 to 180")
            if isinstance(spo2, bool) or not isinstance(spo2, int) or not 70 <= spo2 <= 100:
                raise ValueError("spo2 must be an integer from 70 to 100")
            with state_lock:
                bedside_state["hr"] = hr
                bedside_state["spo2"] = spo2
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            body = json.dumps({"error": str(error)}).encode("utf-8")
            status = 400
            content_type = "application/json; charset=utf-8"
        except Exception as error:
            print("[HTTP ERROR] POST {0}: {1}".format(self.path, error), flush=True)
            body = b"Internal Server Error"
            status = 500
            content_type = "text/plain; charset=utf-8"
        else:
            body = json.dumps({
                "status": "updated", "hr": hr, "spo2": spo2,
            }, separators=(",", ":")).encode("utf-8")
            status = 200
            content_type = "application/json; charset=utf-8"

        try:
            self.send_body(status, content_type, body)
        except OSError as error:
            print("[HTTP WRITE ERROR] POST {0}: {1}".format(self.path, error), flush=True)


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_panel_server():
    """Bind the bedside UI on all IPv4 interfaces, trying documented fallback ports."""
    for port in HTTP_PORTS:
        local_addresses = {"127.0.0.1"}
        try:
            local_addresses.update(
                result[4][0]
                for result in socket.getaddrinfo(
                    socket.gethostname(), port, socket.AF_INET, socket.SOCK_STREAM
                )
                if result[4][0] != "0.0.0.0"
            )
        except OSError:
            pass

        listener_found = False
        if port:
            for address in local_addresses:
                probe_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                probe_socket.settimeout(0.25)
                try:
                    if probe_socket.connect_ex((address, port)) == 0:
                        listener_found = True
                        break
                finally:
                    probe_socket.close()
        if listener_found:
            print("[HTTP PORT UNAVAILABLE] {0}: a listener is already accepting "
                  "connections".format(port), flush=True)
            continue

        probe_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe_socket.bind((HTTP_HOST, port))
        except OSError as error:
            print("[HTTP PORT UNAVAILABLE] {0}: {1}".format(port, error), flush=True)
            probe_socket.close()
            continue
        probe_socket.close()

        try:
            return ReusableThreadingHTTPServer((HTTP_HOST, port), BedsidePanelHandler)
        except OSError as error:
            print("[HTTP PORT UNAVAILABLE] {0}: {1}".format(port, error), flush=True)
    raise OSError("Unable to bind the bedside panel on ports 8000, 8001, or 8002")


def receive_ack(client_socket):
    """Read one newline-delimited response from the nurse station."""
    response_buffer = b""
    while b"\n" not in response_buffer:
        chunk = client_socket.recv(1024)
        if not chunk:
            raise ConnectionError("Nurse Station closed the connection")
        response_buffer += chunk
    response, _ = response_buffer.split(b"\n", 1)
    return json.loads(response.decode("utf-8"))


def set_send_status(status, error=""):
    with state_lock:
        bedside_state["status"] = status
        bedside_state["error"] = error


def stream_vitals(server_ip, stop_event):
    """Send the latest slider values once per second, reconnecting as needed."""
    client_socket = None
    seq_num = 0
    try:
        while not stop_event.is_set():
            cycle_started = time.monotonic()
            with state_lock:
                hr = bedside_state["hr"]
                spo2 = bedside_state["spo2"]
            seq_num += 1
            packet = {
                "bed_id": "BED-01",
                "patient_name": "Mock Patient",
                "seq_num": seq_num,
                "hr": hr,
                "spo2": spo2,
                "timestamp": time.time(),
                "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
            }

            try:
                if client_socket is None:
                    client_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    client_socket.settimeout(2.0)
                    client_socket.connect((server_ip, TCP_PORT))
                    print(
                        "[CONNECTED] Streaming BED-01 to {0}:{1}".format(
                            server_ip, TCP_PORT
                        ),
                        flush=True,
                    )
                encoded_packet = json.dumps(
                    packet, separators=(",", ":")
                ).encode("utf-8")
                client_socket.sendall(encoded_packet + b"\n")
                response = receive_ack(client_socket)
                if not isinstance(response, dict):
                    raise ConnectionError("Nurse Station returned an invalid response")
                if response.get("status") != "ACK":
                    raise ConnectionError(
                        response.get("error", "Nurse Station rejected the packet")
                    )

                sent_at = time.strftime("%H:%M:%S", time.localtime())
                with state_lock:
                    bedside_state["status"] = "Sent to Nurse Station"
                    bedside_state["last_sent"] = sent_at
                    bedside_state["error"] = ""
                    bedside_state["alert_triggered"] = bool(
                        response.get("alert_triggered", False)
                    )
            except (OSError, ValueError, json.JSONDecodeError) as error:
                if client_socket is not None:
                    client_socket.close()
                    client_socket = None
                message = str(error)
                set_send_status("Connection issue", message)
                print("[TCP RETRY] Could not reach Nurse Station at {0}:{1}. "
                      "Check that the server is running and firewall allows "
                      "TCP port 5000 ({2}); retrying in {3:g}s.".format(
                    server_ip, TCP_PORT, message, SEND_INTERVAL_SECONDS
                ), flush=True)

            elapsed = time.monotonic() - cycle_started
            stop_event.wait(max(0.0, SEND_INTERVAL_SECONDS - elapsed))
    finally:
        if client_socket is not None:
            client_socket.close()


def main():
    if len(sys.argv) > 1:
        server_ip = sys.argv[1]
    else:
        server_ip = input("Nurse Station Server IP address: ").strip()
    if not server_ip:
        raise ValueError("A Nurse Station Server IP address is required")

    stop_event = threading.Event()
    sender_thread = threading.Thread(
        target=stream_vitals,
        args=(server_ip, stop_event),
        name="bedside-telemetry-sender",
        daemon=True,
    )
    panel_server = create_panel_server()
    sender_thread.start()
    panel_port = panel_server.server_address[1]
    print("Mock bedside control panel: http://localhost:{0}/".format(panel_port))
    print("Sending BED-01 telemetry to {0}:{1}; press Ctrl+C to stop.".format(
        server_ip, TCP_PORT
    ))
    try:
        panel_server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping bedside simulator...", flush=True)
    finally:
        stop_event.set()
        panel_server.shutdown()
        panel_server.server_close()
        sender_thread.join(timeout=3.0)


if __name__ == "__main__":
    main()
