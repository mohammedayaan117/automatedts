# Multi-Bed ICU Ward Telemetry & Triage Simulator

A zero-dependency Computer Networks project that simulates multiple bedside
monitors streaming patient vitals to a multi-threaded nursing console over
TCP (`AF_INET`, `SOCK_STREAM`). It is an educational simulator, **not a
medical device** and not for clinical use.

## Architecture

- `nurse_station_server.py` binds the TCP listener to `0.0.0.0:5000`, starts
  one `threading.Thread` for each connected bedside monitor, and serves the
  dashboard on `127.0.0.1:8080` (falling back to 8090 or 8888 if needed). It
  prints the laptop's detected LAN IPv4 address at startup.
- `dashboard.html` is the offline-capable, single-file browser dashboard. Its
  Nurse Station, Hospital Admin, and CNS & Builder Inspector workspaces poll
  the built-in HTTP API once per second; the API includes a cumulative packet
  capture count for network inspection.
- `generate_icu_dataset.py` creates a reproducible 500-row synthetic dataset
  for four beds, with one sample per bed every two seconds.
- `patient_bedside_client.py` starts four independent bedside threads, each
  sending fluctuating vitals once per second with periodic five-second
  hypoxia or tachycardia events. It does not depend on the generated CSV.
- `bedside_simulator_app.py` serves an interactive one-bed monitor at
  `http://localhost:8000` and streams its slider values to a specified Nurse
  Station IP once per second.
- The server uses a console lock to keep messages readable and an audit lock to
  serialize CSV writes across client threads.
- Critical packet alerts start a non-blocking alternating Windows
  `winsound.Beep` siren; the browser dashboard flashes its critical banner and
  uses a Web Audio alternating-tone siren after audio is activated.
- `ward_audit_log.csv` is created with a header if missing or empty. It records
  normal readings, noncritical warnings, critical alerts, sequence warnings,
  and connection/network events. The server appends events while running.

## TCP packet format

TCP is a byte stream and does not preserve application message boundaries.
This project therefore uses **newline-delimited JSON**: each JSON object is
UTF-8 encoded and ends with `\n`. Both sides call `recv(1024)` and buffer bytes
until that delimiter is received.

Example bedside packet (the `timestamp` is Unix time in seconds):

```json
{"bed_id":"BED-01","patient_name":"Patient_01","seq_num":1,"hr":78,"spo2":98,"timestamp":1795500000.25,"observed_at":"2026-11-24T15:00:00"}
```

The server responds with a newline-delimited JSON acknowledgment:

```json
{"status":"ACK","alert_triggered":false,"seq_num":1,"sequence_ok":true,"next_expected_seq_num":2}
```

Each bed's `seq_num` starts at 1 and increments with every packet from that
bed's dedicated thread. `timestamp` is Unix time for server-side latency
measurement; `observed_at` is an ISO-formatted local timestamp. The server
reports gaps, duplicates, or out-of-order packets through `sequence_ok`, the
console, and the audit log.

## Generate the optional dataset

Run these commands from the project directory. Generate the CSV if you want
to inspect or evaluate the offline dataset:

```powershell
python generate_icu_dataset.py
```

**Terminal 1 — nursing console:**

```powershell
python nurse_station_server.py
```

Open the live dashboard at the URL printed by the server (normally
`http://localhost:8080`). Select **ACTIVATE ALARM AUDIO** once to allow the
browser to play the Web Audio siren. The emergency patient details panel lists
each critical bed's current HR, SpO2, and alert reason. **MUTE ALARM** silences
the browser siren until resumed or the critical state clears. Noncritical
warning readings play a short chime on entry to a warning range: heart rate
below 60 bpm or above 100 through 120 bpm, or SpO2 from 90% through 94%.
A persistent warning does not sound on every poll.

**On the friend's laptop — interactive single-bed simulator:**

```powershell
python bedside_simulator_app.py 192.168.x.x
```

Replace the example with the Nurse Station LAN IPv4 address printed on Laptop
1. If no address argument is provided, the app prompts for one. Open
`http://localhost:8000` on Laptop 2 and use the sliders or presets. The
simulator sends newline-delimited JSON over TCP to port 5000 and waits for the
server acknowledgment. Both laptops must be on the same trusted Wi-Fi/hotspot;
allow Python through the host firewall for incoming TCP port 5000 if prompted.
The built-in dashboard remains local to Laptop 1.

**Terminal 2 — start all four live bedside monitors:**

```powershell
python patient_bedside_client.py
```

## Run in multiple terminals

Use Python 3; no packages need to be installed. Open a terminal in this
directory.

The four-bed client is optional when using the interactive bedside app. The
four bedside threads retry connections while the server is unavailable.
Vitals evolve every second within normal bounds; one randomly selected bed
experiences a five-packet hypoxia or tachycardia event every 12–18 seconds,
followed by recovery. Use `Ctrl+C` to stop the monitors or the nursing console.
See [README_DATASET.md](./README_DATASET.md) for the separate synthetic CSV
schema and its embedded scenarios.

## Run the checks

The focused tests use only Python's standard library and do not start a
permanent server or write test data into the project audit file:

```powershell
python -m unittest -v
```

The HTTP dashboard and bedside control panel remain on their respective local
loopback interfaces. The TCP listener binds to all interfaces for networking
demonstrations; only use it on a trusted network because it has no
authentication. The legacy four-bed client defaults to `127.0.0.1`. No
third-party packages, audio files, or CDN are required.
