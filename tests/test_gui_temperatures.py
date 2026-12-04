from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "GUI2.1"))

import backend
import data_storage
import frontendv2
from generic_connector import StorageServer
from gse21connector import GSE2V1_FIELD_NAMES, decode_gse2v1_data
from gui_elements import SensorGraph


TEMPERATURES = ("temperature0", "temperature1", "temperature2")


class EndRecording(BaseException):
    """Stop the continuous recording worker after its supplied frames are saved."""


class TemperatureTests(unittest.TestCase):
    def test_fractional_temperatures_reach_parquet_through_backend(self):
        # Independent firmware layout, including negative and fractional temperatures.
        packet = struct.pack(
            "<II18?14f3fB8fI", 0xDEADBEEF, 42, *([False] * 18),
            *([0.0] * 14), 300.25, -10.5, 295.75, 0, *([0.0] * 8), 0,
        )
        row = decode_gse2v1_data(packet)
        schema = pa.schema([(name, pa.float64()) for name in GSE2V1_FIELD_NAMES])
        batch = pa.RecordBatch.from_arrays([pa.array([v], type=pa.float64()) for v in row],
                                           schema=schema)
        stream = MagicMock()
        with StorageServer("grpc://127.0.0.1:0", stream_writer=stream,
                           rows_per_frame=1, num_signals=len(GSE2V1_FIELD_NAMES)) as receiver:
            receiver.do_put(None, None, [SimpleNamespace(data=batch)], None)
        frame = stream.write.call_args.args[0]
        self.assertEqual(frame.shape, (1, len(backend.GSE2V1_STORAGE_FIELD_NAMES)))
        stream.read.side_effect = [frame, EndRecording()]
        saved = []
        parquet_writer = pq.ParquetWriter

        def capture_writer(path, schema):
            sink = pa.BufferOutputStream()
            saved.append((path, sink))
            return parquet_writer(sink, schema)

        state = SimpleNamespace(latest={"test_name": "TC_Test"}, shutdown=MagicMock())
        with patch.object(Path, "mkdir"), \
                patch.object(data_storage, "backend_run_test_name_flight_server") as names, \
                patch.object(data_storage.pq, "ParquetWriter", side_effect=capture_writer):
            names.return_value = state
            with self.assertRaises(EndRecording):
                backend.gse2v1_raw_telemetry_storage_write(stream=stream, test_name_state=state)
        path, sink = saved[0]
        self.assertEqual(path.parent.name, "gse2v1_raw_telemetry_data")
        self.assertEqual(path.parent.parent.name, "TC_Test")
        table = pq.read_table(pa.BufferReader(sink.getvalue()))
        self.assertEqual(table.select(TEMPERATURES).to_pydict(), {
            "temperature0": [300.25], "temperature1": [-10.5], "temperature2": [295.75],
        })
        self.assertTrue(np.isfinite(table["storageTimestamp"].to_numpy()).all())

    @patch("gui_elements.implot")
    def test_frontend_has_independent_temperature_scales_traces_and_readouts(self, plot):
        for field in TEMPERATURES:
            self.assertEqual(frontendv2.GSE_SCALES[field], (1.0, 0.0))
        servers = tuple(SimpleNamespace(name=name, latest=None) for name in ("nidaq", "gse", "loadcell"))
        gse = servers[1]
        gse.latest = dict.fromkeys(GSE2V1_FIELD_NAMES, 0.0)
        gse.latest.update(zip(TEMPERATURES, (10.25, -5.5, 30.75)))
        scales = dict(frontendv2.GSE_SCALES)
        scales.update(zip(TEMPERATURES, ((2, 1), (3, -2), (0.5, 10))))
        with patch.object(frontendv2, "GSE_SCALES", scales):
            graph = frontendv2.make_sensor_graph(servers)
        ui = MagicMock()
        ui.button.return_value = False
        ui.get_content_region_avail.return_value = (1200, 800)
        plot.begin_plot.return_value = True
        with patch("gui_elements.time.monotonic", return_value=10):
            graph.draw(ui)
        gse.latest = dict(gse.latest)
        gse.latest.update(zip(TEMPERATURES, (11.25, -4.5, 32.75)))
        with patch("gui_elements.time.monotonic", return_value=11):
            graph.draw(ui)
        lines = {call.args[0]: call.args[1:] for call in plot.plot_line.call_args_list}
        for field, expected in zip(TEMPERATURES, ([21.5, 23.5], [-18.5, -15.5], [25.375, 26.375])):
            label = SensorGraph._label("GSE", field)
            np.testing.assert_array_equal(lines[label][0], [-1, 0])
            np.testing.assert_array_equal(lines[label][1], expected)
            ui.text_unformatted.assert_any_call(f"{label}: {expected[-1]:.2f}")


if __name__ == "__main__":
    unittest.main()
