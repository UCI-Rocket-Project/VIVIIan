from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import matplotlib
matplotlib.use("Agg")
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "GUI2.1"))

import export_data as normal
import export_deavg_vtf6 as deavg
from loadcellconnector import _ForceMovingAverage


class DeaveragedExportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path("recordings").resolve()
        self.parts = {}
        reader = pq.ParquetFile
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(Path, "glob", autospec=True,
                                      side_effect=lambda folder, pattern: iter(
                                          p for p in self.parts if p.parent == folder and p.match(pattern))))
        self.enterContext(patch.object(pq, "ParquetFile",
                                      side_effect=lambda path: reader(pa.BufferReader(self.parts[path]))))
        self.board = np.arange(1482) * 27.
        self.time = self.board / 1000
        self.storage = 1000 + self.time
        self.force = np.where((self.time >= 16) & (self.time < 19), -10000., -100.)
        average = _ForceMovingAverage(5.)
        averaged = np.array([average.update(int(b), int(v)) for b, v in zip(self.board, self.force)])
        tables = {
            "loadcell": pa.table({"storageTimestamp": self.storage, "timestamp": self.board + 50000,
                                  "Thrust": averaged}),
            "gse": pa.table({"storageTimestamp": self.storage, "timestamp": self.board + 90000,
                             "Tank Vent": 2 + np.sin(self.time),
                             "externalAdcValidBitmask": [255.] * self.time.size}),
            "nidaq": pa.table({"storageTimestamp": self.storage, "ChamberAlt": 3 + np.cos(self.time)}),
        }
        for dataset, table in tables.items():
            for index, start in enumerate(range(0, table.num_rows, 185)):
                sink = pa.BufferOutputStream()
                pq.write_table(table.slice(start, 185), sink, row_group_size=37)
                path = self.root / normal.DATASET_FOLDERS[dataset] / f"part-{index+1}.parquet"
                self.parts[path] = sink.getvalue()

    def run_export(self, module, *arguments):
        with patch.object(module, "export_csv") as writer, \
                patch.object(module, "plot_signals") as plotter, patch("matplotlib.pyplot.show"):
            module.main(["--session", str(self.root), "--test", "", "--channels", "all", *arguments])
        return writer.call_args.args, plotter.call_args

    def test_only_thrust_changes_and_csv_matches_the_plotted_values(self):
        args = ["--time-reference", "start", "--start", "14", "--stop", "24"]
        (before, origin, old_csv), _ = self.run_export(normal, *args)
        with patch.object(deavg, "reconstruct", wraps=deavg.reconstruct) as solver:
            (after, new_origin, new_csv), plot = self.run_export(deavg, *args)
        self.assertEqual(origin, new_origin)
        self.assertEqual([s.key for s in before], [s.key for s in after])
        self.assertIs(after, plot.args[0])
        self.assertIn("thrust: de-averaged estimate", plot.args[3])
        self.assertNotEqual(old_csv, new_csv)
        for recorded, estimated in zip(before, after):
            np.testing.assert_array_equal(recorded.x, estimated.x)
            if recorded.dataset != "loadcell":
                np.testing.assert_array_equal(recorded.y, estimated.y)
        recorded, estimated = before[-1], after[-1]
        expected = np.where((estimated.x >= 16) & (estimated.x < 19), -10000., -100.) * -.05333 + .599
        keep = np.isfinite(estimated.y)
        old_error = np.sqrt(np.mean((recorded.y[keep] - expected[keep])**2))
        new_error = np.sqrt(np.mean((estimated.y[keep] - expected[keep])**2))
        self.assertLess(new_error, old_error / 3)
        # The inverse uses native 27 ms board samples and data before the visible start.
        np.testing.assert_array_equal(np.diff(solver.call_args.args[0]), 27.)
        self.assertLess(solver.call_args.args[0][0], 50000 + (14 - 5) * 1000)

    def test_short_end_window_has_full_context_and_raw_option_keeps_sample_times(self):
        with patch.object(deavg, "reconstruct", wraps=deavg.reconstruct) as solver:
            (signals, origin, _), _ = self.run_export(
                deavg, "--datasets", "loadcell", "--start", "-4", "--stop", "0", "--raw")
        thrust, = signals
        expected_times = self.storage[self.storage >= self.storage[-1] - 4]
        np.testing.assert_allclose(thrust.x, expected_times - origin)
        self.assertTrue(np.isfinite(thrust.y).all())
        self.assertGreater(solver.call_args.args[0].size, thrust.x.size)

    def test_renamed_thrust_is_still_reconstructed_with_its_configured_scale(self):
        arguments = ["--datasets", "loadcell", "--start", "-4", "--stop", "0"]
        with patch.object(deavg, "SCALES", {"loadcell.Thrust": (-.1, 2.)}):
            (control, _, _), _ = self.run_export(deavg, *arguments)
        with patch.object(deavg, "FIELD_RENAMES", {"loadcell": {"Thrust": "Engine thrust"}}), \
                patch.object(deavg, "SCALES", {"loadcell.Engine thrust": (-.1, 2.)}), \
                patch.object(deavg, "reconstruct", wraps=deavg.reconstruct) as solver:
            (signals, _, _), _ = self.run_export(deavg, *arguments)
        thrust, = signals
        self.assertEqual(thrust.key, "loadcell.Engine thrust")
        np.testing.assert_array_equal(thrust.x, control[0].x)
        np.testing.assert_array_equal(thrust.y, control[0].y)
        self.assertTrue(np.any(solver.call_args.args[1] > 100))

    def test_non_loadcell_selection_never_runs_the_inverse(self):
        args = ["--datasets", "gse", "nidaq", "--start", "-4", "--stop", "0"]
        (expected, _, _), _ = self.run_export(normal, *args)
        with patch.object(deavg, "reconstruct") as solver:
            (actual, _, _), plot = self.run_export(deavg, *args)
        solver.assert_not_called()
        self.assertNotIn("de-averaged", plot.args[3])
        for before, after in zip(expected, actual):
            np.testing.assert_array_equal(before.x, after.x)
            np.testing.assert_array_equal(before.y, after.y)


if __name__ == "__main__":
    unittest.main()
