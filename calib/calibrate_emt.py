#!/usr/bin/env python
"""Re-reference an EMT antenna pattern to a different .cal calibration.

Usage:
    python calibrate_emt.py <input.emt> <original.cal> <target.cal>

A .cal file is plain text with four columns:

    Frequency(MHz)   Gain-S21_V(dB)   Gain-S21_H(dB)   constant(0)

(a header line and comma/semicolon/tab separators are accepted as well).

For every frequency the script computes

    correction_V(f) = target_V(f) - original_V(f)
    correction_H(f) = target_H(f) - original_H(f)

and adds the result (in dB) to the matching polarization layer of
``Data_Mea_Amp``.  Frequencies of the EMT file are matched to the .cal
files by linear interpolation; outside the .cal range the nearest
endpoint value is used.

Only ``Data_Mea_Amp`` is modified.  Every other variable of the EMT
file (phase, axes, polar labels, port, ...) is copied unchanged.  The
result is written next to the input as
``<source>_from_<original cal>_to_<target cal>.emt``.

Both file layouts used by the project are supported: files containing
H and V layers (``polar == ['H', 'V']``) and single-polarization files
(``polar == ['V']`` or ``['H']``).  The layer indices are taken from the
``polar`` label, never hard-coded.
"""

import os
import re
import sys

import numpy as np
import scipy.io

POLAR_H = "H"
POLAR_V = "V"


def clean_path(text):
    """Remove the quotes Windows adds when a file is dragged into a console."""
    s = str(text).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        s = s[1:-1]
    return s.strip()


def read_cal(path):
    """Read a .cal text file.

    Returns ``(freq_mhz, gain_v_db, gain_h_db)`` sorted by frequency.
    """
    sep = re.compile(r"[\s,;]+")
    freqs, gains_v, gains_h = [], [], []

    with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
        for lineno, raw_line in enumerate(handle, 1):
            line = raw_line.strip()
            if not line or line.startswith(("#", "//")):
                continue

            values = []
            for token in sep.split(line)[:4]:
                try:
                    values.append(float(token))
                except ValueError:
                    break

            if len(values) < 3:
                # Ignore the text header (e.g. "Frequency(MHz) Gain-S21_V(dB) ...")
                # before any data row has been seen.
                if not freqs:
                    continue
                raise ValueError(
                    f"{path}: line {lineno} has fewer than 3 numeric columns: {line!r}"
                )

            freqs.append(values[0])
            gains_v.append(values[1])
            gains_h.append(values[2])

    if not freqs:
        raise ValueError(f"{path}: no numeric data rows found")

    freq = np.asarray(freqs, dtype=float)
    gain_v = np.asarray(gains_v, dtype=float)
    gain_h = np.asarray(gains_h, dtype=float)
    if not (
        np.all(np.isfinite(freq))
        and np.all(np.isfinite(gain_v))
        and np.all(np.isfinite(gain_h))
    ):
        raise ValueError(f"{path}: non-finite value found")

    order = np.argsort(freq)
    freq, gain_v, gain_h = freq[order], gain_v[order], gain_h[order]

    # Average duplicated frequency points so np.interp gets a strictly
    # increasing x axis.
    unique, inverse = np.unique(freq, return_inverse=True)
    if unique.size != freq.size:
        counts = np.bincount(inverse)
        gain_v = np.bincount(inverse, weights=gain_v) / counts
        gain_h = np.bincount(inverse, weights=gain_h) / counts
        freq = unique

    return freq, gain_v, gain_h


def build_corrections(original, target, emt_freq):
    """Return ``(H_correction, V_correction)`` arrays for the EMT frequencies."""
    f0, v0, h0 = original
    f1, v1, h1 = target

    lo, hi = float(np.min(emt_freq)), float(np.max(emt_freq))
    for label, axis in (("original", f0), ("target", f1)):
        if lo < axis[0] - 1e-9 or hi > axis[-1] + 1e-9:
            print(
                f"WARNING: EMT range {lo:.3f}-{hi:.3f} MHz is outside the {label} "
                f".cal range {axis[0]:.3f}-{axis[-1]:.3f} MHz; "
                "the closest endpoint is used."
            )

    # target - original: express the data as if measured with the target calibration.
    corr_v = np.interp(emt_freq, f1, v1) - np.interp(emt_freq, f0, v0)
    corr_h = np.interp(emt_freq, f1, h1) - np.interp(emt_freq, f0, h0)
    return corr_h, corr_v


def build_polar_index(labels, axis_len):
    """Map polarization labels to the amplitude array's second axis.

    Same rule as DataProcessor._build_polar_index: the labels in ``polar``
    decide which layer is H and which is V.  A missing/unknown label falls
    back to the fixed order H=0, V=1.
    """
    index = {}
    for axis, label in enumerate(list(labels)[:axis_len]):
        key = str(label).strip().upper()[:1]
        if key in (POLAR_H, POLAR_V) and key not in index:
            index[key] = axis

    if index:
        return index

    for key, axis in ((POLAR_H, 0), (POLAR_V, 1)):
        if axis < axis_len:
            index[key] = axis
    return index


def output_path_for(emt_path, original_path, target_path):
    """Return ``<source>_from_<original cal>_to_<target cal><emt extension>``."""
    folder = os.path.dirname(os.path.abspath(emt_path))
    emt_base, ext = os.path.splitext(os.path.basename(emt_path))
    if not ext:
        ext = ".emt"
    original_base = os.path.splitext(os.path.basename(original_path))[0]
    target_base = os.path.splitext(os.path.basename(target_path))[0]
    name = f"{emt_base}_from_{original_base}_to_{target_base}{ext}"
    return os.path.join(folder, name)


def main(argv):
    if len(argv) != 4:
        print("Usage: python calibrate_emt.py <input.emt> <original.cal> <target.cal>")
        return 2

    emt_path, original_path, target_path = [clean_path(a) for a in argv[1:4]]
    for path in (emt_path, original_path, target_path):
        if not os.path.isfile(path):
            print(f"ERROR: file not found: {path}")
            return 1

    print(f"Loading EMT file: {emt_path}")
    raw = scipy.io.loadmat(emt_path)
    if "Data_Mea_Amp" not in raw or "Freq" not in raw:
        print("ERROR: the EMT file must contain Data_Mea_Amp and Freq variables")
        return 1

    amp = np.asarray(raw["Data_Mea_Amp"])
    if amp.ndim < 3 or amp.shape[2] == 0:
        print(f"ERROR: unexpected Data_Mea_Amp shape {amp.shape}")
        return 1

    # The project stores Freq as strings (some with trailing spaces); accept
    # numeric axes too.
    emt_freq = np.array(
        [float(str(x).strip()) for x in np.asarray(raw["Freq"]).ravel()]
    )
    if emt_freq.size != amp.shape[2]:
        print(
            f"ERROR: Freq has {emt_freq.size} points but Data_Mea_Amp "
            f"has {amp.shape[2]} frequency layers"
        )
        return 1

    polar_raw = raw.get("polar")
    labels = np.asarray(polar_raw).ravel() if polar_raw is not None else []
    polar_index = build_polar_index(labels, amp.shape[1])
    polar_text = ", ".join(f"{k}={v}" for k, v in sorted(polar_index.items())) or "none"
    print(f"  amplitude shape: {amp.shape}")
    print(
        f"  frequency range: {emt_freq.min():.3f} - {emt_freq.max():.3f} MHz "
        f"({emt_freq.size} points)"
    )
    print(f"  polarizations: {polar_text}")

    print(f"Reading original .cal: {original_path}")
    original = read_cal(original_path)
    print(f"Reading target   .cal: {target_path}")
    target = read_cal(target_path)

    corr_h, corr_v = build_corrections(original, target, emt_freq)

    # Apply the offset only to the amplitude array, one frequency vector per
    # measured polarization layer.
    for key, correction in ((POLAR_H, corr_h), (POLAR_V, corr_v)):
        axis = polar_index.get(key)
        if axis is None or axis >= amp.shape[1]:
            print(f"  {key}: not measured in this file - skipped")
            continue
        view = amp[:, axis]
        broadcast_shape = [1] * view.ndim
        broadcast_shape[1] = correction.size  # frequency axis of the sliced view
        amp[:, axis] = view + correction.reshape(broadcast_shape)
        print(
            f"  {key}: applied {correction.min():+.3f} ... "
            f"{correction.max():+.3f} dB (layer {axis})"
        )

    out_path = output_path_for(emt_path, original_path, target_path)

    # Drop scipy's internal __header__/__version__/__globals__ keys.
    to_save = {k: v for k, v in raw.items() if not k.startswith("__")}
    scipy.io.savemat(out_path, to_save)
    print(f"Done. Calibrated EMT saved to: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
