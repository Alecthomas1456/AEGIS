"""Constant-velocity Kalman filter for the person dot — the steadiness layer.

Per the WiFi-tracking guidance (Patwari/Wilson + filterpy): the raw localizer
output is a noisy (x, z) at a few Hz. A CV Kalman filter smooths it into a
physical track — a person can't teleport, moves at human speed. The trick for a
seated person is LOW process noise so the filter holds position instead of
chasing measurement jitter; when they're actually moving we raise it so the dot
keeps up. numpy-only (no filterpy dependency), <1 ms per update.
"""
from __future__ import annotations

import numpy as np

# Adaptive process noise: tiny when still (rock-steady hold), larger when moving
# (responsive). Measurement noise = how much we distrust each raw fix.
_Q_STILL = 0.004
_Q_MOVING = 0.06
_R_MEAS = 0.6
_RESET_GAP_S = 4.0


class KalmanCV2D:
    """2-D constant-velocity tracker. State = [x, z, vx, vz]."""

    def __init__(self):
        self.x: np.ndarray | None = None
        self.P = np.eye(4)
        self.last: float | None = None

    def update(self, mx: float, mz: float, now: float, moving: bool) -> tuple[float, float]:
        if self.x is None or self.last is None or (now - self.last) > _RESET_GAP_S:
            self.x = np.array([mx, mz, 0.0, 0.0], dtype=float)
            self.P = np.eye(4)
            self.last = now
            return round(mx, 2), round(mz, 2)

        dt = max(0.05, min(1.5, now - self.last))
        self.last = now
        F = np.array([
            [1, 0, dt, 0],
            [0, 1, 0, dt],
            [0, 0, 1, 0],
            [0, 0, 0, 1],
        ], dtype=float)
        q = _Q_MOVING if moving else _Q_STILL
        Q = q * np.array([
            [dt**3 / 3, 0, dt**2 / 2, 0],
            [0, dt**3 / 3, 0, dt**2 / 2],
            [dt**2 / 2, 0, dt, 0],
            [0, dt**2 / 2, 0, dt],
        ], dtype=float)
        # Predict.
        self.x = F @ self.x
        self.P = F @ self.P @ F.T + Q
        # Update with the (x, z) measurement.
        H = np.array([[1, 0, 0, 0], [0, 1, 0, 0]], dtype=float)
        R = np.eye(2) * _R_MEAS
        y = np.array([mx, mz]) - H @ self.x
        S = H @ self.P @ H.T + R
        K = self.P @ H.T @ np.linalg.inv(S)
        self.x = self.x + K @ y
        self.P = (np.eye(4) - K @ H) @ self.P
        return round(float(self.x[0]), 2), round(float(self.x[1]), 2)
