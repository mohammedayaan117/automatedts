"""Stream simulated, fluctuating vitals from four ICU bedside monitors."""

import datetime
import json
import random
import socket
import threading
import time


HOST = "127.0.0.1"
PORT = 5000
SEND_INTERVAL_SECONDS = 1.0
RETRY_INTERVAL_SECONDS = 2.0
EVENT_INTERVAL_MIN_SECONDS = 12.0
EVENT_INTERVAL_MAX_SECONDS = 18.0
EMERGENCY_DURATION_PACKETS = 5

BED_IDS = ("BED-01", "BED-02", "BED-03", "BED-04")
NORMAL_HR_RANGE = (68, 92)
NORMAL_SPO2_RANGE = (95, 99)
HYPOXIA_SPO2_RANGE = (84, 89)
TACHYCARDIA_HR_RANGE = (124, 142)
HR_STEP_CHOICES = (-2, -1, 0, 1, 2)
SPO2_STEP_CHOICES = (-1, 0, 1)
EMERGENCY_STEP_CHOICES = (-2, -1, 1, 2)

console_lock = threading.Lock()


def print_status(message):
    """Keep output from all four bedside threads readable."""
    with console_lock:
        print(message, flush=True)


def clamp(value, lower, upper):
    return max(lower, min(upper, value))


def create_bed_state(bed_id):
    """Create one patient's baseline vitals and per-bed packet/event state."""
    return {
        "bed_id": bed_id,
        "patient_name": "Patient_" + bed_id[-2:],
        "hr": random.randint(*NORMAL_HR_RANGE),
        "spo2": random.randint(*NORMAL_SPO2_RANGE),
        "seq_num": 0,
        "emergency_type": None,
        "emergency_ticks_remaining": 0,
        "recovery_type": None,
    }


def _step_normal_vitals(state):
    """Apply one bounded random-walk step to resting heart rate and SpO2."""
    state["hr"] = clamp(
        state["hr"] + random.choice(HR_STEP_CHOICES),
        NORMAL_HR_RANGE[0],
        NORMAL_HR_RANGE[1],
    )
    state["spo2"] = clamp(
        state["spo2"] + random.choice(SPO2_STEP_CHOICES),
        NORMAL_SPO2_RANGE[0],
        NORMAL_SPO2_RANGE[1],
    )


def advance_bed_state(state):
    """Advance a bed by one simulated second, including event recovery."""
    emergency_type = state["emergency_type"]
    if emergency_type == "hypoxia":
        state["hr"] = clamp(
            state["hr"] + random.choice(HR_STEP_CHOICES),
            NORMAL_HR_RANGE[0],
            NORMAL_HR_RANGE[1],
        )
        if state["emergency_ticks_remaining"] == EMERGENCY_DURATION_PACKETS:
            state["spo2"] = random.randint(*HYPOXIA_SPO2_RANGE)
        else:
            state["spo2"] = clamp(
                state["spo2"] + random.choice(EMERGENCY_STEP_CHOICES),
                HYPOXIA_SPO2_RANGE[0],
                HYPOXIA_SPO2_RANGE[1],
            )
        state["emergency_ticks_remaining"] -= 1
    elif emergency_type == "tachycardia":
        state["spo2"] = clamp(
            state["spo2"] + random.choice(SPO2_STEP_CHOICES),
            NORMAL_SPO2_RANGE[0],
            NORMAL_SPO2_RANGE[1],
        )
        if state["emergency_ticks_remaining"] == EMERGENCY_DURATION_PACKETS:
            state["hr"] = random.randint(*TACHYCARDIA_HR_RANGE)
        else:
            state["hr"] = clamp(
                state["hr"] + random.choice(EMERGENCY_STEP_CHOICES),
                TACHYCARDIA_HR_RANGE[0],
                TACHYCARDIA_HR_RANGE[1],
            )
        state["emergency_ticks_remaining"] -= 1
    elif state["recovery_type"] == "hypoxia":
        state["hr"] = clamp(
            state["hr"] + random.choice(HR_STEP_CHOICES),
            NORMAL_HR_RANGE[0],
            NORMAL_HR_RANGE[1],
        )
        state["spo2"] = min(
            NORMAL_SPO2_RANGE[1],
            state["spo2"] + random.choice((2, 3, 4)),
        )
        if state["spo2"] >= NORMAL_SPO2_RANGE[0]:
            state["recovery_type"] = None
    elif state["recovery_type"] == "tachycardia":
        state["spo2"] = clamp(
            state["spo2"] + random.choice(SPO2_STEP_CHOICES),
            NORMAL_SPO2_RANGE[0],
            NORMAL_SPO2_RANGE[1],
        )
        state["hr"] = max(
            NORMAL_HR_RANGE[1],
            state["hr"] - random.choice((6, 8, 10)),
        )
        if state["hr"] <= NORMAL_HR_RANGE[1]:
            state["hr"] = NORMAL_HR_RANGE[1]
            state["recovery_type"] = None
    else:
        _step_normal_vitals(state)

    if emergency_type is not None and state["emergency_ticks_remaining"] == 0:
        state["recovery_type"] = emergency_type
        state["emergency_type"] = None


def schedule_emergency(bed_states, state_lock):
    """Start a five-packet event on a bed that is not already busy."""
    with state_lock:
        available_beds = [
            bed for bed in bed_states.values()
            if bed["emergency_type"] is None and bed["recovery_type"] is None
        ]
        if not available_beds:
            return None

        bed = random.choice(available_beds)
        event_type = random.choice(("hypoxia", "tachycardia"))
        bed["emergency_type"] = event_type
        bed["emergency_ticks_remaining"] = EMERGENCY_DURATION_PACKETS
        return bed["bed_id"], event_type


def run_event_scheduler(bed_states, state_lock, stop_event):
    """Trigger a random bed emergency every 12–18 seconds."""
    next_event_at = time.monotonic() + random.uniform(
        EVENT_INTERVAL_MIN_SECONDS, EVENT_INTERVAL_MAX_SECONDS
    )
    while not stop_event.is_set():
        now = time.monotonic()
        if now >= next_event_at:
            event = schedule_emergency(bed_states, state_lock)
            if event is None:
                next_event_at = now + 1.0
            else:
                print_status(
                    "[SIM EVENT] {0} {1} for {2} packets".format(
                        event[0], event[1].upper(), EMERGENCY_DURATION_PACKETS
                    )
                )
                next_event_at = now + random.uniform(
                    EVENT_INTERVAL_MIN_SECONDS, EVENT_INTERVAL_MAX_SECONDS
                )
        wait_seconds = min(0.25, max(0.0, next_event_at - time.monotonic()))
        stop_event.wait(wait_seconds)


def create_packet(bed_state):
    """Advance one bed and build a packet accepted by the TCP server."""
    advance_bed_state(bed_state)
    bed_state["seq_num"] += 1
    return {
        "bed_id": bed_state["bed_id"],
        "patient_name": bed_state["patient_name"],
        "seq_num": bed_state["seq_num"],
        "hr": bed_state["hr"],
        "spo2": bed_state["spo2"],
        "timestamp": time.time(),
        "observed_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }


def connect_to_server(bed_id, stop_event):
    """Connect one bed's TCP stream, retrying while the server is unavailable."""
    while not stop_event.is_set():
        client_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client_socket.settimeout(2.0)
        try:
            # connect() opens this bed's independent TCP connection to the server.
            client_socket.connect((HOST, PORT))
            print_status(
                "[CONNECTED] {0} -> {1}:{2}".format(bed_id, HOST, PORT)
            )
            return client_socket
        except OSError as error:
            client_socket.close()
            print_status(
                "[CONNECT RETRY] {0}: {1}; retrying in {2:g}s".format(
                    bed_id, error, RETRY_INTERVAL_SECONDS
                )
            )
            stop_event.wait(RETRY_INTERVAL_SECONDS)
    return None


def receive_ack(client_socket):
    """Read one newline-delimited JSON ACK from the TCP byte stream."""
    response_buffer = b""
    while b"\n" not in response_buffer:
        response_chunk = client_socket.recv(1024)
        if not response_chunk:
            raise ConnectionError("Server closed the connection")
        response_buffer += response_chunk
    raw_response, _ = response_buffer.split(b"\n", 1)
    return json.loads(raw_response.decode("utf-8"))


def send_packet(packet, client_socket, bed_id, stop_event):
    """Send one packet and retry it after reconnecting if its ACK is lost."""
    encoded_packet = json.dumps(packet, separators=(",", ":")).encode("utf-8")
    while not stop_event.is_set():
        if client_socket is None:
            client_socket = connect_to_server(bed_id, stop_event)
            if client_socket is None:
                break
        try:
            # sendall() transmits the complete newline-delimited JSON packet.
            client_socket.sendall(encoded_packet + b"\n")
            response = receive_ack(client_socket)
            return client_socket, response
        except (OSError, json.JSONDecodeError) as error:
            client_socket.close()
            client_socket = None
            print_status(
                "[CONNECTION LOST] {0}: {1}; retrying packet seq={2}".format(
                    bed_id, error, packet["seq_num"]
                )
            )
            stop_event.wait(RETRY_INTERVAL_SECONDS)
    return client_socket, None


def stream_bed(bed_state, state_lock, stop_event):
    """Run one independent one-packet-per-second bedside monitor thread."""
    client_socket = None
    try:
        while not stop_event.is_set():
            cycle_started = time.monotonic()
            with state_lock:
                packet = create_packet(bed_state)

            client_socket, response = send_packet(
                packet, client_socket, bed_state["bed_id"], stop_event
            )
            if response is None:
                break
            if response.get("status") == "ACK":
                print_status(
                    "[ACK] {0} seq={1} HR={2} bpm SpO2={3}% alert={4}".format(
                        bed_state["bed_id"],
                        packet["seq_num"],
                        packet["hr"],
                        packet["spo2"],
                        response.get("alert_triggered", False),
                    )
                )
            else:
                print_status(
                    "[NACK] {0} seq={1}: {2}".format(
                        bed_state["bed_id"],
                        packet["seq_num"],
                        response.get("error", response),
                    )
                )

            elapsed = time.monotonic() - cycle_started
            stop_event.wait(max(0.0, SEND_INTERVAL_SECONDS - elapsed))
    finally:
        if client_socket is not None:
            client_socket.close()
        print_status("[DISCONNECTED] {0}".format(bed_state["bed_id"]))


def main():
    """Start the four monitor streams and the periodic event scheduler."""
    state_lock = threading.Lock()
    stop_event = threading.Event()
    bed_states = {
        bed_id: create_bed_state(bed_id)
        for bed_id in BED_IDS
    }
    worker_threads = [
        threading.Thread(
            target=stream_bed,
            args=(bed_states[bed_id], state_lock, stop_event),
            name="monitor-{0}".format(bed_id),
            daemon=True,
        )
        for bed_id in BED_IDS
    ]
    scheduler_thread = threading.Thread(
        target=run_event_scheduler,
        args=(bed_states, state_lock, stop_event),
        name="icu-event-scheduler",
        daemon=True,
    )

    print_status(
        "Starting four ICU bedside monitors at {0}:{1}; "
        "press Ctrl+C to stop.".format(HOST, PORT)
    )
    try:
        for worker in worker_threads:
            worker.start()
        scheduler_thread.start()
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print_status("\nStopping all bedside monitors...")
    finally:
        stop_event.set()
        for worker in worker_threads:
            worker.join(timeout=3.0)
        scheduler_thread.join(timeout=1.0)


if __name__ == "__main__":
    main()
