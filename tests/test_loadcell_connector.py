from __future__ import annotations

from pathlib import Path
import socket
import struct
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

import pyarrow.flight as flight

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "GUI2.1"))

import loadcellconnector as connector


class LoadCellConnectorTests(unittest.TestCase):
    def test_fragmented_and_combined_packets_preserve_signed_force(self):
        # Independent of the connector's format: GUI2.0 uses uint32 + int32.
        wire = struct.pack("<LlLl", 42, -123, 0xFFFFFFFF, 2147483647)
        sock = MagicMock()
        sock.recv.side_effect = [wire[:1], wire[1:6], wire[6:], b""]
        packets = connector.read_loadcell_packets(sock)
        self.assertEqual(next(packets), (42, -123))
        self.assertEqual(next(packets), (0xFFFFFFFF, 2147483647))
        with self.assertRaises(ConnectionError):
            next(packets)

    def test_partial_packet_at_disconnect_is_not_forwarded(self):
        sock = MagicMock()
        sock.recv.side_effect = [b"\x01\x02\x03", b""]
        with patch.object(connector, "make_telemetry_writer") as factory:
            with self.assertRaises(ConnectionError):
                connector.run_loadcell_telemetry_session(sock)
        factory.return_value.write_row.assert_not_called()
        factory.return_value.close.assert_called_once()

    def test_flight_failure_reconnects_and_closes_failed_client(self):
        writer = connector.make_telemetry_writer()
        failed_client = MagicMock()
        failed_client.do_put.side_effect = flight.FlightUnavailableError("offline")
        good_client = MagicMock()
        sink = MagicMock()
        good_client.do_put.return_value = (sink, None)
        with patch.object(connector.flight, "connect", side_effect=[failed_client, good_client]) as connect:
            with patch.object(connector.time, "monotonic", return_value=10.0):
                self.assertFalse(writer.write_row((1, -2)))
                self.assertFalse(writer.write_row((2, -3)))
                self.assertEqual(connect.call_count, 1)
            failed_client.close.assert_called_once()
            with patch.object(connector.time, "monotonic", return_value=12.0):
                self.assertTrue(writer.write_row((3, -4)))
            self.assertEqual(sink.write_batch.call_args.args[0].to_pydict(),
                             {"timestamp": [3.0], "Thrust": [-4.0]})
        writer.close()
        sink.close.assert_called_once()
        good_client.close.assert_called_once()

    def test_tcp_to_real_flight_receiver(self):
        batches = []
        received = threading.Event()

        class Receiver(flight.FlightServerBase):
            def do_put(self, context, descriptor, reader, writer):
                for chunk in reader:
                    batches.append(chunk.data.to_pydict())
                received.set()

        with Receiver("grpc://127.0.0.1:0") as receiver:
            # Use a real TCP stream and a real Arrow Flight receiver.
            with socket.socket() as board:
                board.bind(("127.0.0.1", 0))
                board.listen(1)
                with socket.create_connection(board.getsockname()) as reader:
                    sender, _ = board.accept()
                    with sender:
                        sender.sendall(struct.pack("<LlLl", 1234, -25, 1235, 1024))
                        sender.shutdown(socket.SHUT_WR)
                        with self.assertRaises(ConnectionError):
                            connector.run_loadcell_telemetry_session(
                                reader, f"grpc://127.0.0.1:{receiver.port}",
                            )
            self.assertTrue(received.wait(5), "Flight receiver did not finish")
        self.assertEqual(batches, [
            {"timestamp": [1234.0], "Thrust": [-25.0]},
            {"timestamp": [1235.0], "Thrust": [1024.0]},
        ])


if __name__ == "__main__":
    unittest.main()
