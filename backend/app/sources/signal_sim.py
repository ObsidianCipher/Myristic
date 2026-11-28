import numpy as np


class SimSignalSource:
    """Two synthetic channels with known frequency content, so the FFT is easy to eyeball.

    signal_a: 5 Hz (strong) + 50 Hz (weaker) + noise
    signal_b: 30 Hz carrier, amplitude-modulated at 0.5 Hz + noise
    """

    name = "sim"

    def __init__(self, sample_rate: int = 1000):
        self.channels = {"signal_a": sample_rate, "signal_b": sample_rate}
        self._idx = {c: 0 for c in self.channels}
        self._rng = np.random.default_rng()

    def read(self, channel: str, n: int) -> np.ndarray:
        rate = self.channels[channel]
        i = np.arange(self._idx[channel], self._idx[channel] + n)
        self._idx[channel] += n
        t = i / rate
        noise = self._rng.normal(0.0, 0.03, n)
        if channel == "signal_a":
            x = 0.6 * np.sin(2 * np.pi * 5 * t) + 0.25 * np.sin(2 * np.pi * 50 * t) + noise
        else:
            x = (0.5 + 0.4 * np.sin(2 * np.pi * 0.5 * t)) * np.sin(2 * np.pi * 30 * t) + noise
        return np.clip(x, -1.0, 1.0).astype(np.float32)
