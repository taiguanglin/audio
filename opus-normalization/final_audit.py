#!/usr/bin/env python3
import collections, hashlib, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '.cursor/skills/opus-loudness-normalization/scripts'))
import opus_loudness as o
import opus_normalize as n

state = o.load_state()
backup_required = state.get('backup_policy', 'required') != 'none'
failures = []
rows = []
for rel, entry in state['files'].items():
    before_path = n.cache_path(rel)
    after_path = Path(entry['output_cache'])
    before = n.read_json(before_path)
    after = n.read_json(after_path)
    current_hash = o.sha256(o.ROOT / rel)
    checks = {
        'verified': entry.get('status') == 'verified',
        'current_hash': current_hash == entry['output_sha256'],
        'output_cache_hash': after['sha256'] == entry['output_sha256'],
        'original_analysis_hash': before['sha256'] == entry['original_sha256'],
        'duration': abs(after['duration'] - before['duration']) <= 0.35,
        'stream_shape': after['channels'] == before['channels'] and after['sample_rate'] == before['sample_rate'],
    }
    if entry['action'] == 'exempt':
        checks['exempt_unchanged'] = entry['output_sha256'] == entry['original_sha256']
    else:
        backup = n.ORIGINALS / rel
        if backup_required:
            checks['backup_exists'] = backup.exists()
            checks['backup_hash'] = backup.exists() and o.sha256(backup) == entry['original_sha256']
        else:
            checks['no_backup_retained'] = not backup.exists()
        fallback = 'fallback_acceptance' in entry.get('plan', {})
        tolerance = 1.75 if fallback else 1.5
        peak_limit = 2.5 if fallback else max(0.1, min(2.5, before['true_peak_dbtp'] + 1.0))
        checks['integrated_target'] = abs(after['integrated_lufs'] + 10.5) <= tolerance
        checks['no_excessive_attenuation'] = after['integrated_lufs'] >= before['integrated_lufs'] - 1.0
        checks['true_peak'] = after['true_peak_dbtp'] <= peak_limit
        check = dict(before); check['plan'] = {'target_lufs': -10.5}
        quiet_gain = n.quiet_speech_improvement(check, after)
        if before['lra_lu'] >= 6.0 and quiet_gain is not None:
            checks['quiet_speech_improvement'] = quiet_gain >= 0.5
    bad = [name for name, ok in checks.items() if not ok]
    if bad: failures.append({'path': rel, 'failed': bad})
    rows.append({'path': rel, 'action': entry['action'], 'before_i': before['integrated_lufs'],
        'after_i': after['integrated_lufs'], 'after_tp': after['true_peak_dbtp'],
        'lowpass_hz': entry.get('plan', {}).get('lowpass_hz'),
        'fallback': 'fallback_acceptance' in entry.get('plan', {}),
        'bytes': (o.ROOT / rel).stat().st_size})
normalized = [r for r in rows if r['action'] == 'normalized']
report = {
    'ok': not failures and len(rows) == 428,
    'total': len(rows), 'verified': sum(e.get('status') == 'verified' for e in state['files'].values()),
    'normalized': len(normalized), 'exempt': sum(r['action'] == 'exempt' for r in rows),
    'backup_policy': state.get('backup_policy', 'required'),
    'original_backups_present': sum((n.ORIGINALS / r['path']).exists() for r in normalized),
    'fallback_files': sum(r['fallback'] for r in rows),
    'lowpass_counts': dict(collections.Counter(str(r['lowpass_hz']) for r in normalized)),
    'before_nonexempt_lufs_min': min(r['before_i'] for r in normalized),
    'before_nonexempt_lufs_max': max(r['before_i'] for r in normalized),
    'after_nonexempt_lufs_min': min(r['after_i'] for r in normalized),
    'after_nonexempt_lufs_max': max(r['after_i'] for r in normalized),
    'after_nonexempt_true_peak_max': max(r['after_tp'] for r in normalized),
    'output_total_bytes': sum(r['bytes'] for r in rows),
    'largest_output_bytes': max(r['bytes'] for r in rows),
    'largest_output_path': max(rows, key=lambda r: r['bytes'])['path'],
    'failures': failures,
}
o.atomic_json(o.WORK / 'final-audit.json', report)
print(json.dumps(report, ensure_ascii=False, indent=2))
if not report['ok']: raise SystemExit(1)
