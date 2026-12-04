"""Forward one load cell's TCP telemetry to an Arrow Flight receiver.

Adapted from 19b75a8 (CDA Testing Remap). Uses the single-load-cell
protocol already defined in GUI2.0: little-endian uint32 timestamp (ms)
followed by int32 force (lbf), with no magic header or CRC. Force passes
through unchanged.

Run with --help to configure the board and destination. The destination must
be a running Flight do_put receiver accepting LOADCELL_FIELD_NAMES (two
float64 columns). GUI2.1/backend.py receives this stream on port 8835,
records it, and forwards it to the frontend on port 8836.
As in the GSE connector, readings are dropped while Flight is unavailable;
this connector does not buffer or replay them.
"""
from __future__ import annotations

import argparse
import socket
import struct
import time
from collections.abc import Iterator, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.flight as flight


LOADCELL_IP = "10.0.0.219"
LOADCELL_PORT = 10069
LOADCELL_RECONNECT_S = 0.5
# Separate destination from the GSE receiver on 8815.
LOADCELL_FLIGHT_BIND = "grpc://127.0.0.1:8835"
LOADCELL_ROWS_PER_FRAME = 1
LOADCELL_DATA_FORMAT = "<Ii"
LOADCELL_DATA_SIZE = struct.calcsize(LOADCELL_DATA_FORMAT)
LOADCELL_FIELD_NAME_MAP = {
    "timestamp": "timestamp",
    "loadCellForce": "Thrust",
}
LOADCELL_FIELDS = tuple(LOADCELL_FIELD_NAME_MAP)
LOADCELL_FIELD_NAMES = tuple(LOADCELL_FIELD_NAME_MAP.values())
LOADCELL_NUM_SIGNALS = len(LOADCELL_FIELD_NAMES)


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

        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass

        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _mark_disconnected(self) -> None:
        self.close()
        self._next_connect_at = time.monotonic() + self._reconnect_s

    def _connect_if_needed(self) -> bool:
        if self._writer is not None:
            return True

        now = time.monotonic()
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


def decode_loadcell_data(raw_bytes: bytes) -> tuple[int, int]:
    """Decode the timestamp and the single signed force reading."""
    return struct.unpack(LOADCELL_DATA_FORMAT, raw_bytes)


def read_loadcell_packets(sock: socket.socket) -> Iterator[tuple[int, int]]:
    """Preserve packet boundaries across fragmented or coalesced TCP reads."""
    running_buffer = b""
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("Load cell TCP socket closed by board")
        running_buffer += chunk
        while len(running_buffer) >= LOADCELL_DATA_SIZE:
            packet = running_buffer[:LOADCELL_DATA_SIZE]
            running_buffer = running_buffer[LOADCELL_DATA_SIZE:]
            yield decode_loadcell_data(packet)


def make_telemetry_writer(
    address: str = LOADCELL_FLIGHT_BIND,
) -> _ReconnectFlightWriter:
    return _ReconnectFlightWriter(
        name="Load cell telemetry Flight writer",
        address=address,
        path="loadcell_telemetry",
        schema=pa.schema([(name, pa.float64()) for name in LOADCELL_FIELD_NAMES]),
    )


def run_loadcell_telemetry_session(
    sock: socket.socket,
    flight_address: str = LOADCELL_FLIGHT_BIND,
) -> None:
    telemetry_writer = make_telemetry_writer(flight_address)
    try:
        for packet in read_loadcell_packets(sock):
            telemetry_writer.write_row(packet)
    finally:
        telemetry_writer.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", default=LOADCELL_IP, help="Load cell board TCP host")
    parser.add_argument("--port", type=int, default=LOADCELL_PORT, help="Board TCP port")
    parser.add_argument(
        "--flight-address", default=LOADCELL_FLIGHT_BIND,
        help="Destination Flight do_put receiver (default: %(default)s)",
    )
    args = parser.parse_args()
    try:
        while True:
            try:
                print(f"Load cell: connecting to {args.ip}:{args.port}")
                with socket.create_connection((args.ip, args.port), timeout=5.0) as sock:
                    sock.settimeout(2.0)
                    print(f"Load cell: forwarding timestamp + Thrust to {args.flight_address}")
                    run_loadcell_telemetry_session(sock, args.flight_address)
            except (OSError, ConnectionError) as exc:
                print(f"Load cell: TCP session ended: {exc}")
            print(f"Load cell: reconnecting in {LOADCELL_RECONNECT_S:.1f}s")
            time.sleep(LOADCELL_RECONNECT_S)
    except KeyboardInterrupt:
        print("\nLoad cell connector: shutting down")


if __name__ == "__main__":
    main()
