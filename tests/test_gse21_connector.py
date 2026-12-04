from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "GUI2.1"))

import gse21connector as connector
from gse21_fake_server import _pack_telemetry, _SimState


class GseTcpTimeoutTests(unittest.TestCase):
    def test_startup_and_partial_packet_survive_short_receive_timeouts(self):
        wire = _pack_telemetry(1, _SimState())
        sock = MagicMock()
        sock.recv.side_effect = [socket.timeout(), wire[:60], socket.timeout(), wire[60:], b""]
        with patch.object(connector.time, "monotonic", return_value=10):
            packets = connector.read_gse2v1_packets(sock)
            self.assertEqual(next(packets), connector.decode_gse2v1_data(wire))
            with self.assertRaisesRegex(ConnectionError, "closed by board"):
                next(packets)

    def test_silent_board_still_reconnects_with_diagnostics(self):
        sock = MagicMock()
        sock.recv.side_effect = socket.timeout()
        with patch.object(connector.time, "monotonic", side_effect=[10, 10.4, 15]):
            with self.assertRaisesRegex(TimeoutError, "no TCP data from board for 5s .*0 bytes received, 0 packets"):
                next(connector.read_gse2v1_packets(sock))
        self.assertEqual(sock.recv.call_count, 2)

    def test_received_bytes_restart_idle_timer_and_report_incomplete_packet(self):
        sock = MagicMock()
        sock.recv.side_effect = [b"\xef\xbe", socket.timeout(), socket.timeout()]
        with patch.object(connector.time, "monotonic", side_effect=[10, 14, 15, 19]):
            with self.assertRaisesRegex(TimeoutError, "2 bytes received, 0 packets decoded; 2 bytes buffered"):
                next(connector.read_gse2v1_packets(sock))
        self.assertEqual(sock.recv.call_count, 3)

    def test_timeout_reports_previously_decoded_packets(self):
        wire = _pack_telemetry(1, _SimState())
        sock = MagicMock()
        sock.recv.side_effect = [wire, socket.timeout()]
        with patch.object(connector.time, "monotonic", side_effect=[10, 10, 15]):
            packets = connector.read_gse2v1_packets(sock)
            next(packets)
            with self.assertRaisesRegex(TimeoutError, "131 bytes received, 1 packets decoded"):
                next(packets)

    def test_connection_reset_is_not_retried_inside_packet_reader(self):
        sock = MagicMock()
        sock.recv.side_effect = ConnectionResetError("reset by board")
        with self.assertRaises(ConnectionResetError):
            next(connector.read_gse2v1_packets(sock))
        sock.recv.assert_called_once()

    def test_real_tcp_packet_recovers_after_multiple_poll_timeouts(self):
        wire = _pack_telemetry(1, _SimState())
        with socket.socket() as board:
            board.bind(("127.0.0.1", 0))
            board.listen(1)
            with socket.create_connection(board.getsockname()) as reader:
                sender, _ = board.accept()
                with sender:
                    reader.settimeout(0.02)
                    sender.sendall(wire[:60])

                    def finish_packet():
                        threading.Event().wait(0.1)
                        sender.sendall(wire[60:])
                        sender.shutdown(socket.SHUT_WR)

                    worker = threading.Thread(target=finish_packet)
                    worker.start()
                    try:
                        packets = connector.read_gse2v1_packets(reader, idle_timeout_s=1)
                        self.assertEqual(next(packets), connector.decode_gse2v1_data(wire))
                        with self.assertRaises(ConnectionError):
                            next(packets)
                    finally:
                        worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
