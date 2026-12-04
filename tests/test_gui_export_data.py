from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import warnings

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "GUI2.1"))

import export_data as export


class ExportInspectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path("recordings")
        self.parts = {}
        parquet_reader = pq.ParquetFile
        self.enterContext(patch.object(
            Path, "glob", autospec=True,
            side_effect=lambda directory, pattern: iter(
                path for path in self.parts if path.parent == directory and path.match(pattern)),
        ))
        self.enterContext(patch.object(
            export.pq, "ParquetFile",
            side_effect=lambda path: parquet_reader(pa.BufferReader(self.parts[path])),
        ))
        self.enterContext(patch.object(export, "FIELD_RENAMES", {}))
        self.output = self.enterContext(redirect_stdout(StringIO()))

    def write_part(self, path, table, statistics=True):
        sink = pa.BufferOutputStream()
        pq.write_table(table, sink, row_group_size=2, write_statistics=statistics)
        self.parts[path] = sink.getvalue()

    def recording(self, dataset="nidaq", count=30, shift=0, statistics=True):
        folder = self.root / export.DATASET_FOLDERS[dataset]
        for index in range(count):
            times = shift + index * 10 + np.array([0., 4., 10.])
            self.write_part(folder / f"part-{index + 1}.parquet",
                            pa.table({"storageTimestamp": times, "value": times * 2}),
                            statistics)
        return folder

    def inspect(self, dataset="nidaq", **kwargs):
        return export.inspect_dataset(self.root, dataset, **kwargs)

    def loaded(self, catalogs, start=-25, stop=0, rate=None):
        lo, hi, origin = export.resolve_window(catalogs, "end", start, stop)
        names = {catalog.dataset: ["value"] for catalog in catalogs}
        grids = export.make_signal_grids(catalogs, names, lo, hi, origin, rate)
        signals = [signal for catalog in catalogs
                   for signal in export.load_signals(catalog, ["value"], lo, hi, origin,
                                                     grids[catalog.dataset], None)]
        return (lo, hi, origin), signals

    def assert_same_export(self, full, recent, start=-25, stop=0):
        for rate in (None, 2):
            with self.subTest(rate=rate, start=start, stop=stop):
                full_window, full_signals = self.loaded(full, start, stop, rate)
                recent_window, recent_signals = self.loaded(recent, start, stop, rate)
                self.assertEqual(full_window, recent_window)
                self.assertEqual(len(full_signals), len(recent_signals))
                for expected, actual in zip(full_signals, recent_signals):
                    self.assertEqual(expected.key, actual.key)
                    np.testing.assert_array_equal(expected.x, actual.x)
                    np.testing.assert_array_equal(expected.y, actual.y)

    def test_end_scan_opens_only_edges_and_window_and_preserves_export(self):
        self.recording()
        full = self.inspect()
        with patch.object(export.pq, "ParquetFile", wraps=pq.ParquetFile) as reader:
            recent = self.inspect(reference="end", start=-25)
        opened = [Path(call.args[0]).name for call in reader.call_args_list]
        self.assertEqual(opened, ["part-1.parquet", "part-30.parquet", "part-29.parquet",
                                  "part-28.parquet", "part-27.parquet"])
        self.assert_same_export([full], [recent])
        self.assert_same_export([full], [recent], start=-25, stop=-10)

    def test_sources_with_different_end_times_share_original_window(self):
        self.recording("gse", shift=100)
        self.recording("nidaq")
        full = [self.inspect(dataset) for dataset in ("gse", "nidaq")]
        recent = [self.inspect(dataset, reference="end", start=-125)
                  for dataset in ("gse", "nidaq")]
        self.assert_same_export(full, recent, start=-125)

    def test_exact_boundary_and_window_longer_than_recording(self):
        self.recording()
        full = self.inspect()
        for start in (-20, -400):
            recent = self.inspect(reference="end", start=start)
            self.assert_same_export([full], [recent], start=start)

    def test_missing_statistics_and_unreadable_edges(self):
        folder = self.recording(statistics=False)
        self.parts[folder / "part-0.parquet"] = pa.py_buffer(b"PAR1")
        self.parts[folder / "part-31.parquet"] = pa.py_buffer(b"PAR1")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            recent = self.inspect(reference="end", start=-25)
            full = self.inspect()
        self.assertTrue(any("part-31.parquet" in str(item.message) for item in caught))
        self.assert_same_export([full], [recent])

    def test_list_channels_reads_only_latest_readable_schema(self):
        folder = self.recording()
        self.parts[folder / "part-31.parquet"] = pa.py_buffer(b"PAR1")
        with warnings.catch_warnings(record=True), \
                patch.object(export.pq, "ParquetFile", wraps=pq.ParquetFile) as reader:
            catalog = self.inspect(reference="end", start=-25, list_channels=True)
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(list(catalog.signals), ["value"])
        self.assertEqual([file.path.name for file in catalog.files], ["part-30.parquet"])

    def test_channel_discovery_does_not_fall_back_to_historical_files(self):
        folder = self.recording()
        self.write_part(folder / "part-11.parquet",
                        pa.table({"storageTimestamp": [100.], "historical": [1.]}))
        with patch.object(export.pq, "ParquetFile", wraps=pq.ParquetFile) as reader:
            catalog = self.inspect(reference="end", start=-25)
            with self.assertRaisesRegex(ValueError, "not found in inspected files"):
                export.select_channels(catalog, ["historical"])
        self.assertEqual(reader.call_count, 5)
        self.assertNotIn("historical", catalog.signals)

    def test_unordered_custom_filenames_keep_full_timestamp_scan(self):
        folder = self.recording(count=3)
        self.parts[folder / "z.parquet"] = self.parts.pop(folder / "part-1.parquet")
        self.parts[folder / "a.parquet"] = self.parts.pop(folder / "part-3.parquet")
        full = self.inspect()
        recent = self.inspect(reference="end", start=-15)
        self.assertEqual(len(recent.files), 3)
        self.assert_same_export([full], [recent], start=-15)


if __name__ == "__main__":
    unittest.main()
