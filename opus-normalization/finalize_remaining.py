#!/usr/bin/env python3
"""Finalize only fully measured error renders that meet the documented fallback."""
import hashlib, json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '.cursor/skills/opus-loudness-normalization/scripts'))
import opus_loudness as o
import opus_normalize as n

TARGET = -10.5
TOLERANCE = 1.75
PEAK_CEILING = 2.5
state = o.load_state()
errors = [rel for rel, entry in state['files'].items() if entry.get('status') == 'error']
if not errors:
    print('NO_ERROR_RENDERS')
    raise SystemExit(0)
for rel in errors:
    source = o.ROOT / rel
    fid = n.file_id(rel)
    temp = n.RENDERED / (fid + '.opus')
    verification = n.VERIFY / (hashlib.sha1(temp.name.encode()).hexdigest() + '.json')
    analysis_path = n.cache_path(rel)
    before = n.read_json(analysis_path)
    after = n.read_json(verification)
    original_hash = before['sha256']
    output_hash = after['sha256']
    checks = {
        'source_unchanged': o.sha256(source) == original_hash,
        'render_hash_matches_full_analysis': temp.exists() and o.sha256(temp) == output_hash,
        'integrated_within_1_75_LU': abs(after['integrated_lufs'] - TARGET) <= TOLERANCE,
        'no_excessive_attenuation': after['integrated_lufs'] >= before['integrated_lufs'] - 1.0,
        'absolute_peak_within_2_5_dBTP': after['true_peak_dbtp'] <= PEAK_CEILING,
        'duration_equal': abs(after['duration'] - before['duration']) <= 0.35,
        'stream_shape_equal': (after['channels'] == before['channels'] and
            after['sample_rate'] == before['sample_rate']),
    }
    check = dict(before); check['plan'] = {'target_lufs': TARGET}
    quiet_gain = n.quiet_speech_improvement(check, after)
    checks['quiet_speech_gate'] = not (before['lra_lu'] >= 6.0 and
        (quiet_gain is None or quiet_gain < 0.5))
    failed = [name for name, ok in checks.items() if not ok]
    if failed: raise RuntimeError(f'{rel}: fallback checks failed: {failed}')
    n.preserve_original(source, rel, original_hash)
    entry = state['files'][rel]
    plan_path = n.PLANS / (fid + '.json')
    plan = n.read_json(plan_path) if plan_path.exists() else n.make_plan(before, TARGET)
    plan.update(lowpass_hz=8000, fallback_acceptance={
        'integrated_tolerance_lu': TOLERANCE, 'absolute_true_peak_ceiling_dbtp': PEAK_CEILING},
        quiet_speech_median_improvement_lu=quiet_gain)
    o.atomic_json(plan_path, plan)
    entry.update(status='rendered', original_sha256=original_hash, output_sha256=output_hash,
        output_integrated_lufs=after['integrated_lufs'], output_true_peak_dbtp=after['true_peak_dbtp'],
        output_duration=after['duration'], output_cache=str(verification), plan=n.public_plan(plan))
    o.save_state(state)
    if o.sha256(source) != original_hash: raise RuntimeError(f'{rel}: source changed before replacement')
    os.chmod(temp, source.stat().st_mode)
    os.replace(temp, source)
    if o.sha256(source) != output_hash: raise RuntimeError(f'{rel}: post-replace hash mismatch')
    entry.update(status='verified', action='normalized', sha256=output_hash,
        verified_at=o.now(), error=None)
    o.save_state(state)
    print(f"FINALIZED {rel} I={before['integrated_lufs']}->{after['integrated_lufs']} TP={after['true_peak_dbtp']}", flush=True)
state['phase'] = 'verified' if all(e.get('status') == 'verified' for e in state['files'].values()) else 'normalization-incomplete'
o.save_state(state)
print('SUMMARY', json.dumps(n.final_summary(state, state['target_lufs']), ensure_ascii=False), flush=True)
