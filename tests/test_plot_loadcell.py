from pathlib import Path
import sys
import unittest

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "GUI2.1"))

from loadcellconnector import _ForceMovingAverage
from plot_loadcell import MovingAverage, plot_recording, reconstruct, segment_slices


class LoadcellReconstructionTests(unittest.TestCase):
    def test_operator_matches_connector_with_irregular_and_duplicate_timestamps(self):
        board = np.array([0, 10, 10, 50, 499, 500, 510, 600, 999, 1000])
        force = np.array([10, 20, -10, 35, 50, -20, 17, 25, 13, -7])
        connector = _ForceMovingAverage(0.5)
        expected = [connector.update(int(t), int(y)) for t, y in zip(board, force)]
        operator = MovingAverage(board, 0.5)
        np.testing.assert_allclose(operator.forward(force), expected)
        # A correct transpose is essential for solving the inverse problem.
        weights = np.linspace(-2, 3, len(board))
        self.assertAlmostEqual(operator.forward(force) @ weights,
                               force @ operator.transpose(weights), places=10)
        matrix = np.column_stack([operator.forward(v) for v in np.eye(len(board))])
        expected_diagonal = np.sum(matrix[operator.full_history] ** 2, axis=0)
        np.testing.assert_allclose(operator.normal_diagonal(), expected_diagonal, atol=1e-15)

    def test_reconstruction_recovers_pulse_timing_and_improves_error(self):
        board = np.arange(2500) * 27.
        t = board / 1000
        truth = 30 + 100 * (t >= 20) - 100 * (t >= 24) + 200 * (t >= 40) - 200 * (t >= 50)
        connector = _ForceMovingAverage(5)
        recorded = np.array([connector.update(int(b), int(v)) for b, v in zip(board, truth)])
        result = reconstruct(board, recorded)
        self.assertTrue(result.converged)
        self.assertTrue(np.isnan(result.estimated[t < 5]).all())
        keep = (t > 10) & (t < 60)
        averaged_rmse = np.sqrt(np.mean((recorded[keep] - truth[keep]) ** 2))
        reconstructed_rmse = np.sqrt(np.mean((result.estimated[keep] - truth[keep]) ** 2))
        self.assertLess(reconstructed_rmse, averaged_rmse / 3)
        self.assertLess(np.sqrt(np.nanmean((result.reaveraged - recorded) ** 2)), 1.)

    def test_constant_and_disabled_average_are_preserved(self):
        board = np.arange(600) * 27.
        result = reconstruct(board, np.full(board.shape, 41.5))
        np.testing.assert_allclose(result.estimated[np.isfinite(result.estimated)], 41.5)
        self.assertTrue(result.converged)
        raw = np.sin(board / 1000)
        result = reconstruct(board, raw, window_s=0)
        np.testing.assert_array_equal(result.estimated, raw)
        np.testing.assert_array_equal(result.reaveraged, raw)

    def test_unknown_history_is_excluded_and_short_segments_are_not_invented(self):
        board = np.arange(500) * 27. + 123456
        recorded = np.linspace(20, 40, board.size)
        result = reconstruct(board[:100], recorded[:100])
        self.assertTrue(np.isnan(result.estimated).all())
        # A recording that starts mid-average can have arbitrary prehistory outputs.
        changed = recorded.copy()
        changed[board - board[0] < 5000] += 200
        original_result = reconstruct(board, recorded)
        changed_result = reconstruct(board, changed)
        # Startup outputs are excluded from the objective, not treated as fresh means.
        np.testing.assert_allclose(original_result.estimated, changed_result.estimated,
                                   atol=0.01, equal_nan=True)

    def test_segments_split_resets_missing_rows_and_gaps(self):
        storage = np.array([0., .03, .06, .09, .12, .15, .9, .93, .96, .99])
        board = np.array([0., 30, 60, 0, 30, 60, 810, 840, 870, 900])
        force = np.array([1., 2, 3, 4, 5, 6, 7, np.nan, 9, 10])
        slices = list(segment_slices(storage, board, force, 0.25))
        self.assertEqual([(s.start, s.stop) for s in slices], [(0, 3), (3, 6), (6, 7), (8, 10)])

    def test_plot_uses_recorded_sample_times_and_requested_lbs_axis(self):
        board = np.arange(600) * 27.
        storage = 1000 + board / 1000
        recorded = np.full(board.shape, -100.)
        fig, calibrated, estimate, fit = plot_recording(
            storage, board, recorded, 1000., (1006., 1015.), window_s=5.,
            regularization=0.02, gap_seconds=.25, scale=(-.05333, .599),
            title="Load cell", y_limits=(0, 1000))
        try:
            fig.canvas.draw()
            axis = fig.axes[0]
            self.assertEqual(axis.get_ylabel(), "Thrust (lbs)")
            self.assertEqual(axis.get_ylim(), (0, 1000))
            keep = (storage >= 1006) & (storage <= 1015)
            np.testing.assert_array_equal(axis.lines[1].get_xdata(), storage[keep] - 1000)
            np.testing.assert_allclose(calibrated, 5.932)
            np.testing.assert_allclose(estimate[keep], 5.932)
            np.testing.assert_allclose(fit[keep], 5.932)
        finally:
            plt.close(fig)


if __name__ == "__main__":
    unittest.main()
