import binascii
import socket
import struct
import threading
import time
from collections.abc import Callable, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.flight as flight

from generic_connector import CommandServer


# --- Constants for GSE2V1 Connector ---
#GSE2V1_IP = "127.0.0.1"
GSE2V1_IP = "10.0.0.217"
GSE2V1_PORT = 10001
GSE2V1_RECONNECT_S = 0.5

# --- Constants for GSE2V1 Backend ---
GSE2V1_FLIGHT_BIND = "grpc://127.0.0.1:8815"
GSE2V1_ROWS_PER_FRAME = 1

# --- Constants for GSE2V1 Frontend ---
GSE2V1_ECHO_FLIGHT = "grpc://127.0.0.1:8820"
GSE2V1_CMD_FLIGHT_BIND = "grpc://0.0.0.0:8827"


# --- PACKET DEFINITIONS ---
GSE2V1_HEADER_ALIGN_BYTES = b"\xef\xbe\xad\xde"

# The wire packet is serialized without C++ struct padding.
GSE2V1_DATA_FORMAT = "<I I 18? 14f 3f B 8f I"
GSE2V1_DATA_SIZE = struct.calcsize(GSE2V1_DATA_FORMAT)

GSE2V1_COMMAND_FORMAT = "<I 15? I"
GSE2V1_COMMAND_MAGIC = 0xDEADD00D
GSE2V1_COMMAND_SIZE = struct.calcsize(GSE2V1_COMMAND_FORMAT)


_TCP_SESSION_ERRORS = (
    ConnectionError,
    BrokenPipeError,
    ConnectionResetError,
    OSError,
    TimeoutError,
    socket.timeout,
)

GSE_MVAS_LNG_OPEN_OFFSET = 1
GSE_MVAS_LOX_OPEN_OFFSET = 2


GSE2V1_COMMAND_FIELD_NAME_MAP = {
    "igniter0Fire": "igniter0Fire",
    "igniter1Fire": "igniter1Fire",
    "alarm": "alarm",
    "solenoidState0": "solenoidState0",
    "solenoidState1": "solenoidState1",
    "solenoidState2": "solenoidState2",
    "solenoidState3": "solenoidState3",
    "solenoidState4": "solenoidState4",
    "solenoidState5": "solenoidState5",
    "solenoidState6": "solenoidState6",
    "solenoidState7": "solenoidState7",
    "solenoidState8": "solenoidState8",
    "solenoidState9": "solenoidState9",
    "solenoidState10": "solenoidState10",
    "solenoidState11": "solenoidState11",
    "mvasOpen": "mvasOpen",
}

GSE2V1_COMMAND_FIELDS = tuple(GSE2V1_COMMAND_FIELD_NAME_MAP.keys())
GSE2V1_COMMAND_FIELD_NAMES = tuple(GSE2V1_COMMAND_FIELD_NAME_MAP.values())
GSE2V1_NUM_COMMAND_SIGNALS = len(GSE2V1_COMMAND_FIELD_NAMES)


GSE2V1_STATE_FIELD_NAME_MAP = {
    "igniterArmed": "igniterArmed",
    "igniter0Continuity": "igniter0Continuity",
    "igniter1Continuity": "igniter1Continuity",
    "solenoidCurrent0": "solenoidCurrent0",
    "solenoidCurrent1": "solenoidCurrent1",
    "solenoidCurrent2": "solenoidCurrent2",
    "solenoidCurrent3": "solenoidCurrent3",
    "solenoidCurrent4": "solenoidCurrent4",
    "solenoidCurrent5": "solenoidCurrent5",
    "solenoidCurrent6": "solenoidCurrent6",
    "solenoidCurrent7": "solenoidCurrent7",
    "solenoidCurrent8": "solenoidCurrent8",
    "solenoidCurrent9": "solenoidCurrent9",
    "solenoidCurrent10": "solenoidCurrent10",
    "solenoidCurrent11": "solenoidCurrent11",
}

GSE2V1_STATE_FIELDS = tuple(GSE2V1_STATE_FIELD_NAME_MAP.keys())
GSE2V1_STATE_FIELD_NAMES = tuple(GSE2V1_STATE_FIELD_NAME_MAP.values())


GSE2V1_FIELD_NAME_MAP = {
    "magicHeader": "magicHeader",
    "timestamp": "timestamp",
    "igniterArmed": "igniterArmed",
    "igniter0Continuity": "igniter0Continuity",
    "igniter1Continuity": "igniter1Continuity",
    "igniterInternalState0": "igniterInternalState0",
    "igniterInternalState1": "igniterInternalState1",
    "alarmInternalState": "alarmInternalState",
    "solenoidInternalState0": "solenoidInternalState0",
    "solenoidInternalState1": "solenoidInternalState1",
    "solenoidInternalState2": "solenoidInternalState2",
    "solenoidInternalState3": "solenoidInternalState3",
    "solenoidInternalState4": "solenoidInternalState4",
    "solenoidInternalState5": "solenoidInternalState5",
    "solenoidInternalState6": "solenoidInternalState6",
    "solenoidInternalState7": "solenoidInternalState7",
    "solenoidInternalState8": "solenoidInternalState8",
    "solenoidInternalState9": "solenoidInternalState9",
    "solenoidInternalState10": "solenoidInternalState10",
    "solenoidInternalState11": "solenoidInternalState11",
    "supplyVoltage0": "supplyVoltage0",
    "supplyVoltage1": "supplyVoltage1",
    "solenoidCurrent0": "solenoidCurrent0",
    "solenoidCurrent1": "solenoidCurrent1",
    "solenoidCurrent2": "solenoidCurrent2",
    "solenoidCurrent3": "solenoidCurrent3",
    "solenoidCurrent4": "solenoidCurrent4",
    "solenoidCurrent5": "solenoidCurrent5",
    "solenoidCurrent6": "solenoidCurrent6",
    "solenoidCurrent7": "solenoidCurrent7",
    "solenoidCurrent8": "solenoidCurrent8",
    "solenoidCurrent9": "solenoidCurrent9",
    "solenoidCurrent10": "solenoidCurrent10",
    "solenoidCurrent11": "solenoidCurrent11",
    "temperature0": "LOX_TC_0",
    "temperature1": "COPV_TC_1",
    "temperature2": "temperature2",
    "externalAdcValidBitmask": "externalAdcValidBitmask",
    "pressure0": "Tank Vent",
    "pressure1": "LNG Tank",
    "pressure2": "COPV",
    "pressure3": "LOX Tank",
    "loadCellForce2": "loadCellForce2",
    "loadCellForce3": "Thrust",
    "loadCellForce4": "loadCellForce4",
    "loadCellForce5": "loadCellForce5",
    "crc": "crc",
}

GSE2V1_FIELDS = tuple(GSE2V1_FIELD_NAME_MAP.keys())
GSE2V1_FIELD_NAMES = tuple(GSE2V1_FIELD_NAME_MAP.values())
GSE2V1_NUM_SIGNALS = len(GSE2V1_FIELD_NAMES)
GSE2V1_FIELD_INDEX = {field: i for i, field in enumerate(GSE2V1_FIELDS)}

# Bit 0 is pressure0; bit 7 is loadCellForce5.
GSE2V1_EXTERNAL_ADC_FIELDS_RAW = {
    "pressure0", "pressure1", "pressure2", "pressure3",
    "loadCellForce2", "loadCellForce3", "loadCellForce4", "loadCellForce5",
}
GSE2V1_EXTERNAL_ADC_FIELDS = dict.fromkeys([
    value for key, value in GSE2V1_FIELD_NAME_MAP.items() if key in GSE2V1_EXTERNAL_ADC_FIELDS_RAW
])
GSE2V1_EXTERNAL_ADC_BITS = {
    field: 1 << channel for channel, field in enumerate(GSE2V1_EXTERNAL_ADC_FIELDS)
}


def gse2v1_field_valid(latest: dict[str, float], field: str) -> bool:
    """External ADC readings require a finite value and their channel validity bit."""
    bit = GSE2V1_EXTERNAL_ADC_BITS.get(field)
    if bit is None:
        return True
    try:
        mask = float(latest["externalAdcValidBitmask"])
        value = float(latest[field])
        return bool(
            np.isfinite(mask) and mask.is_integer() and 0 <= mask <= 255
            and (int(mask) & bit) and np.isfinite(value)
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return False

GSE2V1_COMMAND_ECHO_FIELDS = (
    "igniterInternalState0",
    "igniterInternalState1",
    "alarmInternalState",
    "solenoidInternalState0",
    "solenoidInternalState1",
    "solenoidInternalState2",
    "solenoidInternalState3",
    "solenoidInternalState4",
    "solenoidInternalState5",
    "solenoidInternalState6",
    "solenoidInternalState7",
    "solenoidInternalState8",
    "solenoidInternalState9",
    "solenoidInternalState10",
    "solenoidInternalState11",
)

GSE2V1_COMMAND_ECHO_FIELD_INDICES = tuple(
    GSE2V1_FIELD_INDEX[field] for field in GSE2V1_COMMAND_ECHO_FIELDS
)

GSE2V1_ECHO_FIELD_NAMES = ("connected", *GSE2V1_COMMAND_FIELD_NAMES[:-1])
GSE2V1_NUM_ECHO_SIGNALS = len(GSE2V1_ECHO_FIELD_NAMES)


if len(GSE2V1_COMMAND_ECHO_FIELD_INDICES) != GSE2V1_NUM_COMMAND_SIGNALS - 1:
    raise ValueError("GSE2V1 command echo field count must match command field count")


def decode_gse2v1_data(raw_bytes: bytes) -> tuple | None:
    try:
        return struct.unpack(GSE2V1_DATA_FORMAT, raw_bytes)
    except struct.error as e:
        print(f"Error decoding GSE2V1 data: {e}")
        return None


def _single_row_batch(row: Sequence[float] | np.ndarray, schema: pa.Schema) -> pa.RecordBatch:
    arrays = [pa.array([value], type=pa.float64()) for value in row]
    return pa.RecordBatch.from_arrays(arrays, schema=schema)


class _ReconnectFlightWriter:
    def __init__(
        self,
        *,
        name: str,
        address: str,
        path: str,
        schema: pa.Schema,
        reconnect_s: float = 1.0,
    ) -> None:
        self._name = name
        self._address = address
        self._descriptor = flight.FlightDescriptor.for_path(path)
        self._schema = schema
        self._reconnect_s = reconnect_s
        self._next_connect_at = 0.0
        self._client = None
        self._writer = None

    def close(self) -> None:
        writer = self._writer
        client = self._client
        self._writer = None
        self._client = None

        if writer is None:
            return

        try:
            writer.close()  # send end-of-stream before releasing the channel
        except Exception:
            pass

        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _mark_disconnected(self) -> None:
        self.close()
        self._next_connect_at = time.time() + self._reconnect_s

    def _connect_if_needed(self) -> bool:
        if self._writer is not None:
            return True

        now = time.time()
        if now < self._next_connect_at:
            return False

        try:
            self._client = flight.connect(self._address)
            self._writer, _ = self._client.do_put(self._descriptor, self._schema)
            print(f"{self._name}: connected to {self._address}")
            return True

        except Exception as e:
            print(f"{self._name}: connect failed ({e}); retrying in {self._reconnect_s:.1f}s")
            self._mark_disconnected()
            return False

    def write_batch(self, batch: pa.RecordBatch) -> bool:
        if not self._connect_if_needed():
            return False

        assert self._writer is not None
        try:
            self._writer.write_batch(batch)
            return True

        except Exception as e:
            print(f"{self._name}: write failed ({e}); retrying in {self._reconnect_s:.1f}s")
            self._mark_disconnected()
            return False

    def write_row(self, row: Sequence[float] | np.ndarray) -> bool:
        batch = _single_row_batch(row, self._schema)
        return self.write_batch(batch)


class _TcpSocketProxy:
    """Thread-safe holder for the current board TCP socket used by commands."""

    def __init__(self) -> None:
        self._socket: socket.socket | None = None
        self._lock = threading.Lock()

    def set_socket(self, sock: socket.socket) -> None:
        with self._lock:
            self._socket = sock

    def clear_socket(self, sock: socket.socket | None = None) -> None:
        with self._lock:
            if sock is None or self._socket is sock:
                self._socket = None

    def sendall(self, data: bytes) -> None:
        with self._lock:
            sock = self._socket

        if sock is None:
            raise ConnectionError("GSE2V1 TCP command socket is not connected")

        try:
            sock.sendall(data)
        except _TCP_SESSION_ERRORS:
            self.clear_socket(sock)
            raise


def read_gse2v1_packets(sock: socket.socket):
    """
    Read raw TCP bytes, align to magic header, and yield decoded packets.

    If the TCP socket dies, this raises an exception.
    The outer reconnect loop owns reconnecting.
    """

    running_buffer = b""

    while True:
        chunk = sock.recv(256)

        if not chunk:
            raise ConnectionError("GSE2V1 TCP socket closed by board")

        running_buffer += chunk

        while len(running_buffer) >= GSE2V1_DATA_SIZE:
            magic_idx = running_buffer.find(GSE2V1_HEADER_ALIGN_BYTES)

            if magic_idx == -1:
                running_buffer = running_buffer[-3:]
                break

            if len(running_buffer) - magic_idx < GSE2V1_DATA_SIZE:
                running_buffer = running_buffer[magic_idx:]
                break

            packet_bytes = running_buffer[magic_idx : magic_idx + GSE2V1_DATA_SIZE]
            running_buffer = running_buffer[magic_idx + GSE2V1_DATA_SIZE :]

            decoded = decode_gse2v1_data(packet_bytes)
            if decoded is not None:
                yield decoded


def make_telemetry_writer() -> _ReconnectFlightWriter:
    telemetry_schema = pa.schema([(name, pa.float64()) for name in GSE2V1_FIELD_NAMES])

    return _ReconnectFlightWriter(
        name="GSE2V1 telemetry Flight writer",
        address=GSE2V1_FLIGHT_BIND,
        path="gse2v1_telemetry",
        schema=telemetry_schema,
    )


def make_echo_writer() -> _ReconnectFlightWriter:
    echo_schema = pa.schema([(name, pa.float64()) for name in GSE2V1_ECHO_FIELD_NAMES])

    return _ReconnectFlightWriter(
        name="GSE2V1 echo Flight writer",
        address=GSE2V1_ECHO_FLIGHT,
        path="gse2v1_echo_state",
        schema=echo_schema,
    )


def make_echo_row(telemetry_row: Sequence[float] | np.ndarray, connected: bool) -> list[float]:
    echo_row = [1.0 if connected else 0.0]

    echo_row.extend(
        float(telemetry_row[index])
        for index in GSE2V1_COMMAND_ECHO_FIELD_INDICES
    )

    return echo_row


def run_gse2v1_telemetry_session(sock: socket.socket) -> None:
    """
    Runs one TCP session.

    When the socket dies, this function exits by raising.
    main() catches that, closes the socket, waits briefly, and reconnects.
    """

    telemetry_writer = make_telemetry_writer()
    echo_writer = make_echo_writer()

    last_echo_row = [0.0] * GSE2V1_NUM_ECHO_SIGNALS
    _prev_state_key: tuple | None = None

    try:
        for decoded_packet in read_gse2v1_packets(sock):
            telemetry_row = np.asarray(decoded_packet, dtype=np.float64)

            state_key = tuple(bool(telemetry_row[i] > 0.5) for i in GSE2V1_COMMAND_ECHO_FIELD_INDICES)
            if state_key != _prev_state_key:
                state_str = ", ".join(
                    f"{name}={v}" for name, v in zip(GSE2V1_COMMAND_ECHO_FIELDS, state_key)
                )
                print(f"[GSE2V1 STATE] {state_str}")
                _prev_state_key = state_key

            telemetry_writer.write_row(telemetry_row)

            last_echo_row = make_echo_row(telemetry_row, connected=True)
            echo_writer.write_row(last_echo_row)

    finally:
        echo_writer.write_row([0.0] * GSE2V1_NUM_ECHO_SIGNALS)

        telemetry_writer.close()
        echo_writer.close()


def gse2v1_cmd_pack(
    igniter0_fire: bool,
    igniter1_fire: bool,
    alarm: bool,
    solenoid_states: list[bool],
) -> bytes:
    payload = struct.pack(
        "<I 15?",
        GSE2V1_COMMAND_MAGIC,
        igniter0_fire,
        igniter1_fire,
        alarm,
        *solenoid_states,
    )

    crc = binascii.crc32(payload) & 0xFFFFFFFF
    return payload + struct.pack("<I", crc)


def gse2v1_cmd_pack_from_row(row: np.ndarray) -> bytes:
    n = GSE2V1_NUM_COMMAND_SIGNALS - 1

    if row.shape[0] < n:
        raise ValueError(f"Expected at least {n} command fields, got row length {row.shape[0]}")

    bools = [bool(row[j]) for j in range(n)]

    return gse2v1_cmd_pack(
        bools[0],
        bools[1],
        bools[2],
        bools[3:],
    )


def gse2v1_make_command_server(
    location: str,
    tcp_connection: socket.socket | _TcpSocketProxy,
    command_server: type[CommandServer] = CommandServer,
    special_func: Callable[[np.ndarray, socket.socket | _TcpSocketProxy], None] | None = None,
) -> CommandServer:
    def _converter(data: np.ndarray) -> bytes | None:
        if data.size == 0:
            return None

        row = data[-1]
        cmd_str = ", ".join(
            f"{name}={bool(row[i] > 0.5)}" for i, name in enumerate(GSE2V1_COMMAND_FIELD_NAMES)
        )
        print(f"[GSE2V1 CMD] {cmd_str}")
        return gse2v1_cmd_pack_from_row(row)
    if special_func is None:
        special_func = make_gse2v1_special_func(_converter)
    return command_server(location, tcp_connection, _converter, special_func=special_func)


def make_gse2v1_special_func(converter: Callable[[np.ndarray], bytes | None]):
    current_state = np.zeros(GSE2V1_NUM_COMMAND_SIGNALS)
    opening = np.zeros(2)
    lock = threading.Lock()
    cancelled = threading.Event()
    session = None

    def send(connection):
        row = current_state.copy()
        row[7:9] = opening
        if row[9]:  # Close takes precedence over pending and active openings.
            row[7:9] = 0.0
        connection.sendall(converter(row[None, :]))

    def open_sequence(connection, stop, started_at, value):
        for offset, channel in sorted(((GSE_MVAS_LNG_OPEN_OFFSET, 1), (GSE_MVAS_LOX_OPEN_OFFSET, 0))):
            if stop.wait(max(0.0, started_at + offset - time.monotonic())):
                return
            with lock:
                if stop.is_set():
                    return
                opening[channel] = value
                try:
                    send(connection)  # Pack the latest commands at each offset.
                except _TCP_SESSION_ERRORS as e:
                    stop.set()
                    opening.fill(0.0)
                    print(f"[GSE2V1 CMD] delayed send failed: {e}")
                    return

    def gse2v1_special_func(data: np.ndarray, sock: socket.socket | _TcpSocketProxy) -> None:
        nonlocal cancelled, session
        if not data.size:
            return
        row = data[-1]
        if len(row) != GSE2V1_NUM_COMMAND_SIGNALS:
            raise ValueError(f"Expected {GSE2V1_NUM_COMMAND_SIGNALS} command fields, got {len(row)}")
        with lock:
            connection = sock._socket if isinstance(sock, _TcpSocketProxy) else sock
            if connection is None:
                raise ConnectionError("GSE2V1 TCP command socket is not connected")
            if connection is not session:
                cancelled.set()
                cancelled = threading.Event()
                opening.fill(0.0)
                current_state.fill(0.0)
                session = connection
            changed = bool(row[-1]) != bool(current_state[-1]) and not bool(row[9])
            manual_changes = row[7:9] != current_state[7:9]
            opening[manual_changes] = row[7:9][manual_changes]
            current_state[:] = row
            if row[9]:
                cancelled.set()
                cancelled = threading.Event()
                opening.fill(0.0)
            if changed:
                threading.Thread(target=open_sequence, args=(connection, cancelled, time.monotonic(), float(row[-1])), daemon=True).start()
            send(connection)

    return gse2v1_special_func


def _close_socket(sock: socket.socket | None) -> None:
    if sock is None:
        return

    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass

    try:
        sock.close()
    except OSError:
        pass


def _shutdown_command_server(command_server: CommandServer, command_thread: threading.Thread) -> None:
    try:
        command_server.shutdown(deadline=time.time() + 1.0)
    except Exception:
        pass
    command_thread.join(timeout=1.0)


def main() -> None:
    command_socket = _TcpSocketProxy()

    command_server = gse2v1_make_command_server(
        GSE2V1_CMD_FLIGHT_BIND,
        command_socket,
    )

    command_thread = threading.Thread(
        target=command_server.serve,
        daemon=True,
    )

    command_thread.start()

    try:
        while True:
            sock: socket.socket | None = None

            try:
                print(f"GSE2V1 connector: connecting to {GSE2V1_IP}:{GSE2V1_PORT}")

                sock = socket.create_connection(
                    (GSE2V1_IP, GSE2V1_PORT),
                    timeout=5.0,
                )

                sock.settimeout(0.4)
                command_socket.set_socket(sock)

                print("GSE2V1 connector: TCP connected")

                run_gse2v1_telemetry_session(sock)

            except KeyboardInterrupt:
                raise

            except _TCP_SESSION_ERRORS as e:
                print(f"GSE2V1 connector: TCP session ended: {e}")

            except Exception as e:
                print(f"GSE2V1 connector: unexpected session error: {e}")

            finally:
                command_socket.clear_socket(sock)
                _close_socket(sock)

            print(f"GSE2V1 connector: reconnecting in {GSE2V1_RECONNECT_S:.1f}s")
            time.sleep(GSE2V1_RECONNECT_S)

    except KeyboardInterrupt:
        print("\nGSE2V1 connector: shutting down")

    finally:
        command_socket.clear_socket()
        _shutdown_command_server(command_server, command_thread)


if __name__ == "__main__":
    print("GSE2V1 connector — telemetry to backend, commands from frontend to TCP")
    main()
