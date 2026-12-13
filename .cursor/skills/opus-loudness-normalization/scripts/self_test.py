#!/usr/bin/env python3
"""Isolated end-to-end test; never touches the real audio inventory."""
import hashlib, json, math, statistics, subprocess, threading, wave
from pathlib import Path
import numpy as np
import opus_loudness as o
import opus_normalize as n

BASE = Path('/Users/paul/tai/audio/opus-normalization/self-test')
BASE.mkdir(parents=True, exist_ok=True)
import tempfile
root = Path(tempfile.mkdtemp(prefix='run-', dir=BASE))
sr = 48000
t = np.arange(sr * 24, dtype=np.float64) / sr
amplitude = np.where(t < 6, 0.03, np.where(t < 12, 0.006, np.where(t < 16, 0.0, 0.03)))
samples = amplitude * np.sin(2 * np.pi * 440 * t)
# Non-zero leading room noise catches speechnorm's initial max-expansion state;
# an exact-silence-only test cannot reproduce the reported problem.
rng = np.random.default_rng(20261213)
samples[:sr * 2] = rng.normal(0.0, 0.00003, sr * 2)
samples = (np.clip(samples, -1.0, 1.0) * 32767).astype('<i2')
wav = root / 'input.wav'
with wave.open(str(wav), 'wb') as f:
    f.setnchannels(1); f.setsampwidth(2); f.setframerate(sr); f.writeframes(samples.tobytes())
subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', str(wav), '-c:a', 'libopus', '-b:a', '32000', str(root / 'input.opus')], check=True)
analysis = o.analyze_one(root, 'input.opus', root / 'analysis')
original_hash = analysis['sha256']
n.ROOT = root
n.PLANS = root / 'plans'; n.VERIFY = root / 'verification'
n.RENDERED = root / 'rendered'; n.ORIGINALS = root / 'originals'
for directory in (n.PLANS, n.VERIFY, n.RENDERED, n.ORIGINALS): directory.mkdir()
n.cache_path = lambda rel, directory=None: Path(directory or (root / 'analysis')) / (n.file_id(rel) + '.json')
n.save_state = lambda state: o.atomic_json(root / 'progress.json', state)
state = {'files': {'input.opus': {k: v for k, v in analysis.items() if k != 'frames'}}}
target = analysis['integrated_lufs'] + 4.0
lock = threading.Lock()
first_rel, first_result = n.process_one('input.opus', target, state, lock)
assert state['files']['input.opus']['status'] == 'verified', first_result
output_hash = o.sha256(root / 'input.opus')
assert not (root / 'originals' / 'input.opus').exists()
assert output_hash != original_hash
verification_path = Path(state['files']['input.opus']['output_cache'])
after = json.loads(verification_path.read_text())
assert abs(after['duration'] - analysis['duration']) <= 0.35
assert abs(after['integrated_lufs'] - target) <= 1.0, (analysis['integrated_lufs'], after['integrated_lufs'], target)
assert after['true_peak_dbtp'] <= 0.1
quiet_before = [f[2] for f in analysis['frames'] if 7 <= f[0] <= 11]
quiet_after = [f[2] for f in after['frames'] if 7 <= f[0] <= 11]
quiet_improvement = statistics.median(quiet_after) - statistics.median(quiet_before)
assert quiet_improvement >= 6.0, quiet_improvement
silence_after = [f[1] for f in after['frames'] if 13 <= f[0] <= 15]
assert statistics.median(silence_after) < -70.0, silence_after
leading_after = [f[1] for f in after['frames'] if 0.5 <= f[0] <= 1.5]
assert len(leading_after) == 3, leading_after
assert statistics.median(leading_after) < -55.0, leading_after
assert max(leading_after) < -45.0, leading_after
plan = n.read_json(n.PLANS / (n.file_id('input.opus') + '.json'))
assert plan['activity_gate_filter'] == n.ACTIVITY_GATE
second_rel, second_result = n.process_one('input.opus', target, state, lock)
assert second_result == 'verified-skip', second_result
assert o.sha256(root / 'input.opus') == output_hash
report = {'ok': True, 'test_root': str(root), 'first_result': first_result,
    'second_result': second_result, 'before_integrated_lufs': analysis['integrated_lufs'],
    'after_integrated_lufs': after['integrated_lufs'], 'target_lufs': target,
    'quiet_segment_improvement_lu': quiet_improvement,
    'after_true_peak_dbtp': after['true_peak_dbtp'],
    'silence_median_momentary_lufs': statistics.median(silence_after),
    'leading_noise_median_momentary_lufs': statistics.median(leading_after),
    'leading_noise_max_momentary_lufs': max(leading_after),
    'activity_gate_filter': plan['activity_gate_filter'],
    'original_sha256': original_hash, 'backup_retained': False, 'output_sha256': output_hash,
    'duration_before': analysis['duration'], 'duration_after': after['duration']}
o.atomic_json(BASE / 'latest-result.json', report)
print(json.dumps(report, ensure_ascii=False, indent=2))
