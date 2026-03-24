"""
analyze_h5_GUI.py - Interactive HDF5 temperature analyzer.

Features:
- Open a SubTerra .h5 result file
- Plot temperature summaries
- Export last-year mean temperature as hourly CSV
"""

import csv
import sys

import h5py
import matplotlib.pyplot as plt
import numpy as np

try:
    from PyQt5.QtWidgets import (
        QApplication,
        QFileDialog,
        QLabel,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )
except ImportError as exc:
    raise ImportError(
        "PyQt5 is required for analyze-gui. Install with 'pip install PyQt5'."
    ) from exc


T_ABS_OFFSET = -273.15  # Convert K to degC


class TempAnalyzer(QWidget):
    def __init__(self, initial_h5_path=None):
        super().__init__()
        self.setWindowTitle("H5 Temperature Analyzer")
        self.resize(520, 220)

        self.file_path = None
        self.data = None
        self.mean_temp = None
        self.mean_temp_last = None
        self.time = None
        self.time_last = None
        self.time_hours_fine = None
        self.temp_interp = None

        layout = QVBoxLayout()

        self.label_file = QLabel("No file selected")
        layout.addWidget(self.label_file)

        btn_open = QPushButton("Select H5 File")
        btn_open.clicked.connect(self.load_file_dialog)
        layout.addWidget(btn_open)

        btn_plot = QPushButton("Show Plots")
        btn_plot.clicked.connect(self.show_plots)
        layout.addWidget(btn_plot)

        btn_csv = QPushButton("Save Last-Year Mean as CSV")
        btn_csv.clicked.connect(self.save_csv)
        layout.addWidget(btn_csv)

        self.setLayout(layout)

        if initial_h5_path:
            self.load_file(initial_h5_path)

    def load_file_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open H5 File", "", "HDF5 Files (*.h5 *.hdf5)"
        )
        if path:
            self.load_file(path)

    def load_file(self, path):
        self.file_path = path
        self.label_file.setText(f"Selected file: {path}")

        with h5py.File(path, "r") as f:
            self.data = np.asarray(f["per_ews/Temp_EWS_values"][:], dtype=float) + T_ABS_OFFSET
            self.time = np.asarray(f["timeseries/days"][:], dtype=float)

        if self.data.ndim != 2:
            raise ValueError("Dataset 'per_ews/Temp_EWS_values' must be 2D.")
        if self.time.ndim != 1:
            raise ValueError("Dataset 'timeseries/days' must be 1D.")
        if self.data.shape[0] != self.time.shape[0]:
            raise ValueError(
                "Time axis length and temperature timestep count do not match "
                f"({self.time.shape[0]} vs {self.data.shape[0]})."
            )

        # If shorter than a year, use the full available range.
        n_last = min(365, self.data.shape[0])
        last_year_data = self.data[-n_last:, :]
        self.mean_temp_last = np.mean(last_year_data, axis=1)
        self.mean_temp = np.mean(self.data, axis=1)
        self.time_last = self.time[-n_last:]

        # Interpolate last-year profile to hourly resolution.
        time_days_rel = self.time_last - self.time_last[0]
        time_hours = time_days_rel * 24.0
        total_hours = max(1, int(round(time_hours[-1])))
        self.time_hours_fine = np.arange(total_hours + 1)
        self.temp_interp = np.interp(self.time_hours_fine, time_hours, self.mean_temp_last)

        print(f"Loaded: {path}")
        print(f"Data shape: {self.data.shape}")

    def show_plots(self):
        if self.data is None:
            print("No file loaded.")
            return

        plt.figure()
        plt.plot(self.time_last, self.mean_temp_last)
        plt.xlabel("Days")
        plt.ylabel("Mean Temperature [degC]")
        plt.title("Mean Temperature of Last Operating Year")
        plt.grid(True)

        plt.figure()
        plt.plot(self.time_hours_fine, self.temp_interp)
        plt.xlabel("Hours")
        plt.ylabel("Mean Temperature [degC]")
        plt.title("Last Operating Year (Hourly Interpolation)")
        plt.grid(True)

        plt.figure()
        plt.plot(self.time, self.mean_temp)
        plt.xlabel("Days")
        plt.ylabel("Mean Temperature [degC]")
        plt.title("Mean Temperature Over Full Simulation")
        plt.grid(True)

        plt.figure()
        plt.plot(self.time, self.data[:, 0])
        plt.xlabel("Days")
        plt.ylabel("Temperature [degC]")
        plt.title("Temperature at Borehole 0")
        plt.grid(True)

        plt.figure()
        plt.imshow(self.data.T, aspect="auto")
        plt.colorbar(label="Temperature [degC]")
        plt.xlabel("Timestep Index")
        plt.ylabel("Borehole Index")
        plt.title("Temperature Evolution (All Boreholes)")

        plt.show()

    def save_csv(self):
        if self.temp_interp is None:
            print("No file loaded.")
            return

        path, _ = QFileDialog.getSaveFileName(
            self, "Save CSV", "", "CSV Files (*.csv)"
        )
        if not path:
            return

        with open(path, "w", newline="") as f:
            writer = csv.writer(f)
            # Kept for backward compatibility with previous downstream workflow.
            writer.writerow(["ntime", "electricity"])
            for t, val in zip(self.time_hours_fine, self.temp_interp):
                writer.writerow([int(t), float(val)])

        print(f"CSV saved: {path}")


def launch(initial_h5_path=None):
    app = QApplication(sys.argv)
    window = TempAnalyzer(initial_h5_path=initial_h5_path)
    window.show()
    return app.exec()


def main():
    initial_path = sys.argv[1] if len(sys.argv) > 1 else None
    sys.exit(launch(initial_h5_path=initial_path))


if __name__ == "__main__":
    main()
