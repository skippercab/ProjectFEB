"""Integrated loudness (ITU-R BS.1770 style) of a group of stems mixed together."""

from pathlib import Path
from typing import List, NamedTuple, Optional

import numpy as np

from .audio_io import read_wav, wav_layout


class StemSlice(NamedTuple):
    path: Path
    start_seconds: float
    seconds: float
    gain: float = 1.0


class Loudness(NamedTuple):
    lufs: float
    peak_db: float


def _k_weight(size: int, rate: int) -> np.ndarray:
    """Squared magnitude of the BS.1770 K-weighting filters (48 kHz coefficients)."""
    z = np.exp(-2j * np.pi * np.fft.rfftfreq(size, 1 / rate) / 48000.0)
    shelf = (1.53512485958697 - 2.69169618940638 * z + 1.19839281085285 * z ** 2) / (
        1 - 1.69065929318241 * z + 0.73248077421585 * z ** 2)
    highpass = (1 - 2 * z + z ** 2) / (1 - 1.99004745483398 * z + 0.99007225036621 * z ** 2)
    return np.abs(shelf * highpass) ** 2


def measure(slices: List[StemSlice]) -> Optional[Loudness]:
    """Measure stems summed together; None when they are silent.

    Stems at a different sample rate from the first are measured on their own block grid, which is
    close enough for level matching because blocks are time-aligned.
    """
    if not slices:
        return None
    seconds = max(item.seconds for item in slices)
    block_seconds = 0.4
    per_read = 50
    layouts = [wav_layout(item.path) for item in slices]
    rate = layouts[0]['rate']
    size = int(rate * block_seconds)
    weight = _k_weight(size, rate)
    window = np.hanning(size)
    scale = 2.0 / (size * (window ** 2).sum())
    powers, peak = [], 0.0
    for first in range(0, int(np.ceil(seconds / block_seconds)), per_read):
        mix = np.zeros((size * per_read, 2), np.float32)
        for item, layout in zip(slices, layouts):
            offset = first * block_seconds
            length = min(per_read * block_seconds, item.seconds - offset)
            if length <= 0:
                continue
            data, item_rate = read_wav(item.path, int((item.start_seconds + offset) * layout['rate']),
                                       int(length * layout['rate']))
            data = data[:, :2] if data.shape[1] > 1 else np.repeat(data, 2, axis=1)
            if item_rate != rate:
                source = np.arange(int(len(data) * rate / item_rate)) * (item_rate / rate)
                data = np.stack([np.interp(source, np.arange(len(data)), data[:, c]) for c in (0, 1)], axis=1)
            data = data[:len(mix)]
            mix[:len(data)] += data * item.gain
        peak = max(peak, float(np.abs(mix).max()))
        blocks = mix.reshape(per_read, size, 2)
        spectra = np.abs(np.fft.rfft(blocks * window[None, :, None], axis=1)) ** 2
        powers.append((spectra * weight[None, :, None]).sum(axis=(1, 2)) * scale)
    power = np.concatenate(powers)
    loud = power[power > 10 ** ((-70 + 0.691) / 10)]
    if not len(loud):
        return None
    gated = loud[loud > loud.mean() * 0.1]
    return Loudness(-0.691 + 10 * float(np.log10(gated.mean())), 20 * float(np.log10(max(peak, 1e-6))))

