#!/usr/bin/env python3
"""Synthetic envelope regression tests for repair_opening_noise.volume_filter."""
import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import repair_opening_noise as repair

BASE = Path('/Users/paul/tai/audio/opus-normalization/self-test')
BASE.mkdir(parents=True, exist_ok=True)
root = Path(tempfile.mkdtemp(prefix='opening-envelope-', dir=BASE))
sr = 48000
rng = np.random.default_rng(20261213)
samples = rng.normal(0.0, 0.05, sr * 2).astype('<f4')
(source := root / 'noise.f32').write_bytes(samples.tobytes())
corrections = [
    {'start': 0.0, 'end': 0.5, 'reduction_db': 40.0},
    {'start': 0.5, 'end': 1.0, 'reduction_db': 10.0},
]
subprocess.run([
    'ffmpeg', '-y', '-v', 'error', '-f', 'f32le', '-ar', str(sr), '-ac', '1',
    '-i', str(source), '-af', repair.volume_filter(corrections), '-f', 'f32le',
    str(root / 'processed.f32')], check=True)
processed = np.fromfile(root / 'processed.f32', dtype='<f4')


def rms_db(start, end):
    segment = processed[int(start * sr):int(end * sr)]
    return float(20 * np.log10(np.sqrt(np.mean(segment * segment)) + 1e-15))


# Input noise is approximately -26 dB RMS. The first interval must remain fully
# attenuated through its last 40 ms; the different second gain ramps only after
# 0.5 s. Unity gain must be restored after the final correction plus its fade.
def validation_case(quiet_delta=0.0, active_delta=0.0):
    current_frames = [[float(i), -25.0 if i == 5 else -15.0, -12.0] for i in range(1, 21)]
    measured_frames = [list(frame) for frame in current_frames]
    measured_frames[4][1] += quiet_delta
    measured_frames[5][1] += active_delta
    base = {'channels': 1, 'sample_rate': 48000, 'duration': 10.0,
            'integrated_lufs': -11.5, 'true_peak_dbtp': 1.0}
    candidate = {
        'before': {'integrated_lufs': -12.0, 'true_peak_dbtp': 1.0, 'lra_lu': 0.0, 'frames': []},
        'current': dict(base, frames=current_frames),
        'plan': {'target_lufs': -10.5}, 'corrections': [], 'last_correction_end': 0.0,
    }
    measured = dict(base, frames=measured_frames)
    return repair.validate_repair(candidate, measured)


checks = {
    'first_interval_body': -67.0 <= rms_db(0.05, 0.40) <= -65.0,
    'first_interval_tail_not_released_early': rms_db(0.44, 0.495) < -60.0,
    'second_interval_body': -37.0 <= rms_db(0.60, 0.90) <= -35.0,
    'unity_gain_restored_after_fade': -26.2 <= rms_db(1.10, 1.50) <= -25.8,
    'isolated_quiet_codec_drift_accepted': not validation_case(quiet_delta=-3.2),
    'active_speech_drift_still_rejected': bool(validation_case(active_delta=-3.0)),
}
report = {'ok': all(checks.values()), 'checks': checks,
          'rms_db': {'first_body': rms_db(0.05, 0.40),
                     'first_tail': rms_db(0.44, 0.495),
                     'second_body': rms_db(0.60, 0.90),
                     'after_fade': rms_db(1.10, 1.50)},
          'test_root': str(root)}
(BASE / 'opening-envelope-latest-result.json').write_text(
    json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps(report, ensure_ascii=False, indent=2))
if not report['ok']:
    raise SystemExit(1)
