"""Minimal WAV access with numpy only, so it works in the packaged app without ffmpeg."""

import struct
from pathlib import Path
from typing import Tuple

import numpy as np


def wav_layout(path: Path) -> dict:
    """Locate the sample data and format of a PCM or float WAV, including 24-bit and extensible files."""
    info = {}
    with open(path, 'rb') as handle:
        header = handle.read(12)
        if len(header) < 12 or header[:4] not in (b'RIFF', b'RF64') or header[8:12] != b'WAVE':
            raise ValueError(f"not a WAV file: {path.name}")
        file_size = path.stat().st_size
        while True:
            chunk = handle.read(8)
            if len(chunk) < 8:
                break
            tag, size = chunk[:4], struct.unpack('<I', chunk[4:])[0]
            if tag == b'fmt ':
                data = handle.read(size)
                code, channels, rate, _, align, bits = struct.unpack('<HHIIHH', data[:16])
                if code == 0xFFFE and len(data) >= 26:
                    code = struct.unpack('<H', data[24:26])[0]
                info.update(code=code, channels=channels, rate=rate, align=align, bits=bits)
                handle.seek(size & 1, 1)
            elif tag == b'data':
                info['offset'] = handle.tell()
                info['bytes'] = min(size, file_size - info['offset'])
                break
            else:
                handle.seek(size + (size & 1), 1)
    if 'offset' not in info or 'rate' not in info or not info['align']:
        raise ValueError(f"no audio data in {path.name}")
    if (info['code'], info['bits']) not in {(1, 16), (1, 24), (1, 32), (3, 32), (3, 64)}:
        raise ValueError(f"unsupported WAV format {info['code']}/{info['bits']} in {path.name}")
    info['frames'] = info['bytes'] // info['align']
    return info


def read_wav(path: Path, start: int = 0, count: int = None, mono: bool = False) -> Tuple[np.ndarray, int]:
    """Return (frames x channels float32 in -1..1, sample rate)."""
    info = wav_layout(path)
    start = min(max(0, start), info['frames'])
    count = info['frames'] - start if count is None else min(count, info['frames'] - start)
    with open(path, 'rb') as handle:
        handle.seek(info['offset'] + start * info['align'])
        raw = handle.read(count * info['align'])
    if info['code'] == 3:
        data = np.frombuffer(raw, '<f4' if info['bits'] == 32 else '<f8').astype(np.float32)
    elif info['bits'] == 16:
        data = np.frombuffer(raw, '<i2').astype(np.float32) / 32768.0
    elif info['bits'] == 32:
        data = np.frombuffer(raw, '<i4').astype(np.float32) / 2147483648.0
    else:
        parts = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        padded = np.zeros((len(parts), 4), np.uint8)
        padded[:, 1:] = parts
        data = padded.view('<i4')[:, 0].astype(np.float32) / 2147483648.0
    data = data.reshape(-1, info['channels'])
    if mono:
        data = data.mean(axis=1, keepdims=True)
    return data, info['rate']


def resample(samples: np.ndarray, rate: int, target: int) -> np.ndarray:
    """Band-limited resampling of a mono signal, done in blocks to keep the FFTs small."""
    if rate == target:
        return samples
    block, pad = rate * 20, rate
    padded = np.concatenate([np.zeros(pad, np.float32), samples, np.zeros(pad + block, np.float32)])
    pieces = []
    for start in range(0, len(samples), block):
        chunk = padded[start:start + block + 2 * pad]
        size = len(chunk) * target // rate
        spectrum = np.fft.rfft(chunk)[:size // 2 + 1]
        out = np.fft.irfft(spectrum, size) * (size / len(chunk))
        pieces.append(out[target:target + block * target // rate])
    return np.concatenate(pieces)[:len(samples) * target // rate].astype(np.float32)
