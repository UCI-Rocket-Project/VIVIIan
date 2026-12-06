"""Plot recorded load cell thrust and a regularized estimate before averaging.

Run directly after editing SETTINGS, or for example:
    python apps/GUI2.1/plot_loadcell.py --session VTF6 --test fill
    python apps/GUI2.1/plot_loadcell.py --start -120 --stop 0 --regularization 0.01
    python apps/GUI2.1/plot_loadcell.py --output apps/GUI2.1/data_export/loadcell.png

loadcellconnector.py records a sample mean over (board_time - 5 s, board_time].
This script uses that timestamp-dependent averaging operator, not a fixed-length
FFT boxcar. It solves ||A x - recorded||^2 + regularization * ||diff(x)||^2.
Smaller regularization sharpens the estimate but amplifies noise and ringing.
The original waveform is not uniquely recoverable when history or packets are
missing. Reconnects without a timestamp discontinuity cannot be detected reliably.
No acquisition processes run. Requires NumPy, PyArrow and Matplotlib only.
"""

from __future__ import annotations

from pathlib import Path

# ================================= SETTINGS ==================================
DATA_ROOT = Path(__file__).resolve().parent / "data"
SESSION = "VTF6"
TEST_NAME = "fill"
TIME_REFERENCE = "end"  # "start" or "end", using storageTimestamp.
START_TIME = -600.0
STOP_TIME = 0.0
AVERAGE_WINDOW_S = 5.0  # Must match the connector's --average-window-s at recording.
REGULARIZATION = 0.02
CONTEXT_SECONDS = 30.0  # Extra data before AND after the visible window for inversion.
GAP_SECONDS = 0.25      # Split reconstruction at missing data / board clock resets.
SCALE = (-0.05333, 0.599)  # frontendv2.LOADCELL_SCALES: lbs = recorded * scale + offset.
Y_LIMITS = (0, 1000)    # Use None to autoscale, or pass --auto-y.
MAX_ITERATIONS = 600
TOLERANCE = 1e-6
OUTPUT_FILE = None      # None opens an interactive Matplotlib window.
CSV_FILE = None         # Optional path; includes recorded, estimated and re-averaged lbs.
# =============================== END SETTINGS ================================

import argparse
import csv
from dataclasses import dataclass
import math
import sys
import warnings

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq


@dataclass
class Reconstruction:
    estimated: np.ndarray
    reaveraged: np.ndarray
    iterations: int
    converged: bool


class MovingAverage:
    """O(n) forward and transpose operators matching the connector's cutoff rule."""

    def __init__(self, board_ms, window_s):
        board_ms = np.asarray(board_ms, dtype=float)
        if board_ms.ndim != 1 or not board_ms.size or not np.isfinite(board_ms).all():
            raise ValueError("Board timestamps must be a nonempty finite vector.")
        if np.any(np.diff(board_ms) < 0):
            raise ValueError("Split board clock resets before constructing an average.")
        if not math.isfinite(window_s) or window_s < 0:
            raise ValueError("Average window must be finite and nonnegative.")
        self.n = board_ms.size
        if window_s == 0:
            self.left = np.arange(self.n)
        else:
            # Strictly exclude samples at the left boundary, exactly as the deque does.
            self.left = np.searchsorted(board_ms, board_ms - window_s * 1000, side="right")
        self.count = np.arange(1, self.n + 1) - self.left
        # Earlier packets may predate the recording/crop. Do not assume a fresh deque.
        self.full_history = board_ms - board_ms[0] >= window_s * 1000

    def forward(self, values):
        cumulative = np.r_[0., np.cumsum(values)]
        return (cumulative[1:] - cumulative[self.left]) / self.count

    def transpose(self, values):
        weights = np.asarray(values) / self.count
        delta = np.bincount(self.left, weights=weights, minlength=self.n + 1)
        delta[1:] -= weights
        return np.cumsum(delta[:-1])

    def normal_diagonal(self):
        weights = self.full_history.astype(float) / self.count**2
        delta = np.bincount(self.left, weights=weights, minlength=self.n + 1)
        delta[1:] -= weights
        return np.maximum(np.cumsum(delta[:-1]), 0.)


def difference_normal(values):
    """D.T @ D @ values for the first-difference smoothness penalty."""
    differences = np.diff(values)
    result = np.zeros_like(values)
    result[:-1] -= differences
    result[1:] += differences
    return result


def reconstruct(board_ms, recorded, window_s=AVERAGE_WINDOW_S,
                regularization=REGULARIZATION, max_iterations=MAX_ITERATIONS,
                tolerance=TOLERANCE):
    """Invert one continuous segment; exclude unknown startup history from the fit."""
    recorded = np.asarray(recorded, dtype=float)
    average = MovingAverage(board_ms, window_s)
    if recorded.shape != (average.n,) or not np.isfinite(recorded).all():
        raise ValueError("Each finite board timestamp must have a finite force value.")
    if not math.isfinite(regularization) or regularization <= 0:
        raise ValueError("Regularization must be positive and finite.")
    if max_iterations < 1 or not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("Solver iterations and tolerance must be positive.")
    if window_s == 0:
        return Reconstruction(recorded.copy(), recorded.copy(), 0, True)
    mask = average.full_history
    if np.count_nonzero(mask) < 2:
        missing = np.full(recorded.shape, np.nan)
        return Reconstruction(missing, missing.copy(), 0, False)

    # Centering makes the residual tolerance independent of a large static preload.
    baseline = float(np.mean(recorded[mask]))
    target = recorded - baseline
    rhs = average.transpose(np.where(mask, target, 0.))

    def normal(values):
        return (average.transpose(np.where(mask, average.forward(values), 0.))
                + regularization * difference_normal(values))

    diagonal = average.normal_diagonal()
    difference_diagonal = np.full(average.n, 2.)
    difference_diagonal[[0, -1]] = 1.
    diagonal += regularization * difference_diagonal
    diagonal = np.maximum(diagonal, np.finfo(float).eps)

    # Preconditioned conjugate gradients; prefix sums avoid a dense convolution matrix.
    # The initial guess also uses only supported outputs, so unknown startup
    # measurements cannot influence an early-stopped iterative solution.
    values = np.interp(np.arange(average.n), np.flatnonzero(mask), target[mask])
    residual = rhs - normal(values)
    z = residual / diagonal
    direction = z.copy()
    rz = float(residual @ z)
    threshold = tolerance * max(float(np.linalg.norm(rhs)), 1e-12)
    converged = float(np.linalg.norm(residual)) <= threshold
    iterations = 0
    while not converged and iterations < max_iterations:
        nd = normal(direction)
        denominator = float(direction @ nd)
        if denominator <= 0 or not math.isfinite(denominator):
            break
        alpha = rz / denominator
        values += alpha * direction
        residual -= alpha * nd
        iterations += 1
        converged = float(np.linalg.norm(residual)) <= threshold
        if converged:
            break
        z = residual / diagonal
        next_rz = float(residual @ z)
        direction = z + (next_rz / rz) * direction
        rz = next_rz

    values += baseline
    reaveraged = average.forward(values)
    # Never present the unknown initial history as recovered measurements.
    values[~mask] = np.nan
    reaveraged[~mask] = np.nan
    return Reconstruction(values, reaveraged, iterations, converged)


def segment_slices(storage, board_ms, values, gap_seconds):
    """Keep acquisition order, splitting invalid rows, clock resets and packet gaps."""
    valid = np.isfinite(storage) & np.isfinite(board_ms) & np.isfinite(values)
    start = None
    for i in range(len(storage)):
        discontinuity = i > 0 and (
            storage[i] < storage[i - 1] or storage[i] - storage[i - 1] > gap_seconds
            or board_ms[i] < board_ms[i - 1]
            or board_ms[i] - board_ms[i - 1] > gap_seconds * 1000)
        if start is not None and (not valid[i] or discontinuity):
            yield slice(start, i)
            start = None
        if valid[i] and start is None:
            start = i
    if start is not None:
        yield slice(start, len(storage))


def read_recording(test_dir, reference, start, stop, context):
    """Inspect footers, then load only overlapping files plus inversion context."""
    directory = test_dir / "loadcell_raw_telemetry_data"
    paths = sorted(directory.glob("*.parquet"))
    if not paths:
        raise FileNotFoundError(f"No load cell Parquet files in {directory}")
    if all(path.stem.startswith("part-") and path.stem[5:].isdigit() for path in paths):
        paths.sort(key=lambda path: int(path.stem[5:]))
    files = []
    required = ["storageTimestamp", "timestamp", "Thrust"]
    for path in paths:
        try:
            with pq.ParquetFile(path) as parquet:
                if not set(required) <= set(parquet.schema_arrow.names):
                    warnings.warn(f"Skipping {path}: expected columns {required}")
                    continue
                index = parquet.schema_arrow.get_field_index("storageTimestamp")
                bounds = []
                for i in range(parquet.metadata.num_row_groups):
                    stats = parquet.metadata.row_group(i).column(index).statistics
                    if stats is None or not stats.has_min_max:
                        bounds = []
                        break
                    bounds.append((float(stats.min), float(stats.max)))
                if bounds:
                    low, high = min(v[0] for v in bounds), max(v[1] for v in bounds)
                else:
                    times = parquet.read(columns=["storageTimestamp"])["storageTimestamp"].to_numpy()
                    finite = times[np.isfinite(times)]
                    if not finite.size:
                        continue
                    low, high = float(finite.min()), float(finite.max())
                if math.isfinite(low) and math.isfinite(high):
                    files.append((path, low, high))
        except (pa.ArrowInvalid, OSError, EOFError) as exc:
            warnings.warn(f"Skipping unreadable {path}: {exc}")
    if not files:
        raise ValueError("No readable timestamped load cell recordings.")
    first, last = min(f[1] for f in files), max(f[2] for f in files)
    anchor = first if reference == "start" else last
    low = first if start is None else anchor + start
    high = last if stop is None else anchor + stop
    low, high = max(first, low), min(last, high)
    if high <= low:
        raise ValueError("The requested window must overlap the recording and have positive duration.")
    columns = {name: [] for name in required}
    loaded = 0
    for path, file_low, file_high in files:
        if file_high < low - context or file_low > high + context:
            continue
        try:
            with pq.ParquetFile(path) as parquet:
                table = parquet.read(columns=required)
            times = np.asarray(table["storageTimestamp"].to_numpy(), dtype=float)
            # Invalid rows must remain separators rather than silently joining segments.
            keep = (~np.isfinite(times)) | ((times >= low - context) & (times <= high + context))
            for name in required:
                columns[name].append(np.asarray(table[name].to_numpy(), dtype=float)[keep])
            loaded += 1
        except (pa.ArrowInvalid, OSError, EOFError) as exc:
            warnings.warn(f"Skipping unreadable {path}: {exc}")
    if not columns["Thrust"]:
        raise ValueError("No readable samples in the requested time window.")
    print(f"Load cell: read {loaded}/{len(files)} files; visible window {low-first:.3f}"
          f" to {high-first:.3f} seconds from test start.")
    return (*(np.concatenate(columns[name]) for name in required), first, (low, high))


def plot_recording(storage, board_ms, recorded, origin, window, *, window_s,
                   regularization, gap_seconds, scale, title, y_limits,
                   max_iterations=MAX_ITERATIONS):
    import matplotlib.pyplot as plt

    calibrated = recorded * scale[0] + scale[1]
    estimated = np.full(recorded.shape, np.nan)
    reaveraged = np.full(recorded.shape, np.nan)
    segments = list(segment_slices(storage, board_ms, recorded, gap_seconds))
    fig, axis = plt.subplots(figsize=(15, 7))
    labels = ("Recorded moving average", "Estimated before averaging", "Estimate re-averaged (fit check)")
    styles = ({"color": "tab:blue", "linewidth": 1.4},
              {"color": "tab:orange", "linewidth": 1., "marker": ".", "markersize": 2},
              {"color": "tab:green", "linewidth": 1., "linestyle": ":", "alpha": 0.7})
    fitted, errors, visible_counts = 0, [], 0
    for part in segments:
        result = reconstruct(board_ms[part], calibrated[part], window_s, regularization,
                             max_iterations=max_iterations)
        estimated[part], reaveraged[part] = result.estimated, result.reaveraged
        visible = (storage[part] >= window[0]) & (storage[part] <= window[1])
        if not visible.any():
            continue
        if not result.converged and result.iterations:
            warnings.warn(f"Reconstruction reached {result.iterations} iterations; "
                          "increase --iterations or --regularization for a more stable fit.")
        good = visible & np.isfinite(result.reaveraged)
        if good.any():
            errors.append(result.reaveraged[good] - calibrated[part][good])
        x = storage[part][visible] - origin
        series = (calibrated[part][visible], result.estimated[visible], result.reaveraged[visible])
        for label, style, values in zip(labels, styles, series):
            axis.plot(x, values, label=label if fitted == 0 else "_nolegend_", **style)
        fitted += 1
        visible_counts += np.count_nonzero(np.isfinite(result.estimated[visible]))
    if not fitted:
        plt.close(fig)
        raise ValueError("No finite samples in the visible window.")
    if not visible_counts:
        warnings.warn("No reconstructable samples: each segment needs more than one averaging window.")
    if errors:
        error = np.concatenate(errors)
        print(f"Re-averaging residual RMS: {np.sqrt(np.mean(error**2)):.5g} lbs; "
              f"{visible_counts:,} estimated visible samples.")
    axis.set(xlabel="Time from test start (s)", ylabel="Thrust (lbs)",
             xlim=(window[0] - origin, window[1] - origin), title=title)
    if y_limits is not None:
        axis.set_ylim(*y_limits)
    axis.minorticks_on()
    axis.grid(which="major", alpha=0.35)
    axis.grid(which="minor", alpha=0.12)
    axis.legend(loc="upper left")
    fig.text(0.5, 0.02, f"Approximate deconvolution | trailing window {window_s:g} s | "
             f"regularization {regularization:g} | missing initial history excluded",
             ha="center", fontsize=9)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    return fig, calibrated, estimated, reaveraged


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", type=Path, default=DATA_ROOT)
    parser.add_argument("--session", default=SESSION)
    parser.add_argument("--test", default=TEST_NAME)
    parser.add_argument("--time-reference", choices=("start", "end"), default=TIME_REFERENCE)
    parser.add_argument("--start", type=float, default=START_TIME)
    parser.add_argument("--stop", type=float, default=STOP_TIME)
    parser.add_argument("--average-window-s", type=float, default=AVERAGE_WINDOW_S)
    parser.add_argument("--regularization", type=float, default=REGULARIZATION)
    parser.add_argument("--context-seconds", type=float, default=CONTEXT_SECONDS)
    parser.add_argument("--gap-seconds", type=float, default=GAP_SECONDS)
    parser.add_argument("--iterations", type=int, default=MAX_ITERATIONS)
    parser.add_argument("--auto-y", action="store_true", help="Autoscale instead of the 0-1000 lbs axis.")
    parser.add_argument("--output", type=Path, default=OUTPUT_FILE)
    parser.add_argument("--csv", type=Path, default=CSV_FILE)
    args = parser.parse_args(argv)
    for name in ("average_window_s", "regularization", "context_seconds", "gap_seconds"):
        value = getattr(args, name)
        if not math.isfinite(value) or value < 0 or (name in ("regularization", "gap_seconds") and value == 0):
            parser.error(f"--{name.replace('_', '-')} must be finite and "
                         + ("positive" if name in ("regularization", "gap_seconds") else "nonnegative"))
    if args.iterations < 1 or any(v is not None and not math.isfinite(v) for v in (args.start, args.stop)):
        parser.error("Iterations must be positive and time endpoints must be finite.")
    if args.output is not None:
        import matplotlib
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    session = Path(args.session)
    if not session.is_absolute():
        session = args.data_root / session
    context = max(args.context_seconds, 2 * args.average_window_s)
    storage, board, recorded, origin, window = read_recording(
        session / args.test, args.time_reference, args.start, args.stop, context)
    fig, calibrated, estimated, reaveraged = plot_recording(
        storage, board, recorded, origin, window, window_s=args.average_window_s,
        regularization=args.regularization, gap_seconds=args.gap_seconds, scale=SCALE,
        title=f"{session.name} / {args.test} - Load cell thrust",
        y_limits=None if args.auto_y else Y_LIMITS, max_iterations=args.iterations)
    if args.csv is not None:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        visible = np.isfinite(storage) & (storage >= window[0]) & (storage <= window[1])
        with args.csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["time_s", "storageTimestamp", "boardTimestamp_ms",
                             "recorded_average_lbs", "estimated_unaveraged_lbs", "reaveraged_estimate_lbs"])
            for i in np.flatnonzero(visible):
                writer.writerow([storage[i] - origin, storage[i], board[i],
                                 *(float(v[i]) if np.isfinite(v[i]) else ""
                                   for v in (calibrated, estimated, reaveraged))])
        print(f"Wrote {args.csv}")
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(args.output, dpi=160)
        plt.close(fig)
        print(f"Wrote {args.output}")
    else:
        plt.show()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
