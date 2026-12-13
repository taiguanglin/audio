#!/usr/bin/env python3
"""Plan, render, verify, back up, and atomically replace normalized Opus files."""
import json, math, os, re, shutil, statistics, subprocess
from pathlib import Path
from opus_loudness import ROOT, WORK, STATE, analyze_one, atomic_json, load_state, now, save_state, sha256

PLANS = WORK / 'plans'
VERIFY = WORK / 'verification'
RENDERED = WORK / 'rendered'
ORIGINALS = WORK / 'originals'
BACKUP_ENABLED = False
for directory in (PLANS, VERIFY, RENDERED): directory.mkdir(parents=True, exist_ok=True)
if BACKUP_ENABLED: ORIGINALS.mkdir(parents=True, exist_ok=True)

def file_id(rel):
    import hashlib
    return hashlib.sha1(rel.encode()).hexdigest()

def cache_path(rel, directory=WORK / 'analysis'):
    return directory / (file_id(rel) + '.json')

def read_json(path):
    with Path(path).open(encoding='utf-8') as f: return json.load(f)

SPEECHNORM = 'speechnorm=peak=0.125:expansion=50:compression=10:threshold=0.003'
# The original, unnormalized signal decides whether speech is present. A plain
# agate after speechnorm cannot do this: its detector would see the boosted noise.
ACTIVITY_GATE = ('sidechaingate=threshold=0.003:ratio=20:range=0.001:'
    'attack=5:release=80:detection=rms')

def make_plan(analysis, target):
    frames = analysis['frames']
    if not frames: raise ValueError('no loudness frames')
    base = target - analysis['integrated_lufs']
    local_samples = sum(1 for t, momentary, short in frames
        if momentary >= -50.0 and short >= -65.0 and target - short - 1.0 > base + 0.5)
    return {'version': 3, 'target_lufs': target, 'requested_base_gain_db': round(base, 3),
        'activity_floor_lufs': -50.0, 'local_boost_seconds': round(local_samples * 0.5, 1)}

def speech_filter_graph(suffix):
    return (f'[0:a]asplit=2[activity_key][speech_main];'
        f'[speech_main]{SPEECHNORM}[speech_normalized];'
        f'[speech_normalized][activity_key]{ACTIVITY_GATE}[speech_active];'
        f'[speech_active]{suffix}[audio_out]')

def render(source, temp, analysis, plan):
    target = plan['target_lufs']
    common = f'I={target}:LRA=7:TP=-2.0'
    if (plan.get('speech_norm_filter') != SPEECHNORM or
            plan.get('activity_gate_filter') != ACTIVITY_GATE):
        plan.pop('loudnorm_measurements', None)
        plan['gain_trim_db'] = 0.0
        plan['speech_norm_filter'] = SPEECHNORM
        plan['activity_gate_filter'] = ACTIVITY_GATE
    if 'loudnorm_measurements' not in plan:
        measured = subprocess.run(['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'info',
            '-threads', '1', '-i', str(source), '-filter_complex',
            speech_filter_graph(f'loudnorm={common}:print_format=json'), '-map', '[audio_out]',
            '-f', 'null', '-'],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')
        blocks = re.findall(r'\{\s*"input_i".*?\}', measured.stderr, re.S)
        if measured.returncode or not blocks:
            raise RuntimeError(f'loudnorm measurement failed ({measured.returncode}): {measured.stderr[-1000:]}')
        plan['loudnorm_measurements'] = json.loads(blocks[-1])
    data = plan['loudnorm_measurements']
    for key, raw_value in data.items():
        if key == 'normalization_type': continue
        if not math.isfinite(float(raw_value)): raise RuntimeError(f'non-finite loudnorm value: {key}')
    gain = target - float(data['input_i']) + plan.get('gain_trim_db', 0.0)
    predicted_peak = float(data['input_tp']) + gain
    plan['global_gain_db'] = gain
    plan['pre_limiter_predicted_peak_dbtp'] = predicted_peak
    limiter = float(plan.get('limiter_linear', 0.841395))
    if not 0.0625 <= limiter <= 1.0: raise RuntimeError(f'invalid limiter: {limiter}')
    lowpass = plan.get('lowpass_hz')
    tone_control = f',lowpass=f={float(lowpass)}' if lowpass else ''
    second_filter = (f'volume={gain}dB{tone_control},'
        f'alimiter=limit={limiter}:level=false:attack=5:release=80:latency=true')
    bitrate = min(128000, max(32000, analysis['bit_rate']))
    encoded = subprocess.run(['ffmpeg', '-y', '-hide_banner', '-nostdin', '-loglevel', 'error',
        '-threads', '1', '-i', str(source), '-map_metadata', '0', '-filter_complex',
        speech_filter_graph(second_filter), '-map', '[audio_out]',
        '-ar', str(analysis['sample_rate']), '-c:a', 'libopus',
        '-b:a', str(bitrate), '-vbr', 'on', '-compression_level', '10', str(temp)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')
    if encoded.returncode or encoded.stderr.strip():
        raise RuntimeError(f'loudnorm render failed ({encoded.returncode}): {encoded.stderr[-1000:]}')

def quiet_speech_improvement(before, after):
    target = before['plan']['target_lufs']
    pairs = [(a, b) for a, b in zip(before['frames'], after['frames'])
        if a[1] >= -30.0 and -65.0 <= a[2] < target - 2.0]
    if len(pairs) < 10: return None
    return statistics.median(b[2] - a[2] for a, b in pairs)

def valid_render(before, after):
    problems = []
    if after['channels'] != before['channels'] or after['sample_rate'] != before['sample_rate']:
        problems.append('audio stream shape changed')
    if abs(after['duration'] - before['duration']) > 0.35: problems.append('duration differs by over 0.35 s')
    peak_limit = max(0.1, min(2.5, before['true_peak_dbtp'] + 1.0))
    if after['true_peak_dbtp'] > peak_limit:
        problems.append(f"true peak {after['true_peak_dbtp']} exceeds {peak_limit:.1f} dBTP")
    target = before['plan']['target_lufs']
    if after['integrated_lufs'] < target - 1.5: problems.append(f"integrated {after['integrated_lufs']} below target tolerance")
    if after['integrated_lufs'] > target + 1.5: problems.append(f"integrated {after['integrated_lufs']} above target tolerance")
    if after['integrated_lufs'] < before['integrated_lufs'] - 1.0: problems.append('integrated loudness fell over 1 LU')
    quiet_gain = quiet_speech_improvement(before, after)
    if before['lra_lu'] >= 6.0 and quiet_gain is not None and quiet_gain < 0.5:
        problems.append(f'quiet-speech median improvement only {quiet_gain:.2f} LU')
    return problems

def render_calibrated(source, temp, analysis, plan, verification_dir):
    last_problems = []
    for attempt in range(1, 7):
        plan['calibration_attempt'] = attempt
        render(source, temp, analysis, plan)
        measured = analyze_one(temp.parent, temp.name, verification_dir)
        check = dict(analysis); check['plan'] = plan
        problems = valid_render(check, measured)
        if not problems:
            plan['quiet_speech_median_improvement_lu'] = quiet_speech_improvement(check, measured)
            return measured
        last_problems = problems
        correctable = all(p.startswith('integrated ') for p in problems)
        if not correctable: break
        correction = plan['target_lufs'] - measured['integrated_lufs']
        plan['gain_trim_db'] = plan.get('gain_trim_db', 0.0) + correction
    raise RuntimeError('calibration failed after 6 attempts: ' + '; '.join(last_problems))

def preserve_original(source, rel, original_hash):
    if not BACKUP_ENABLED: return None
    backup = ORIGINALS / rel
    backup.parent.mkdir(parents=True, exist_ok=True)
    if backup.exists():
        if sha256(backup) != original_hash: raise RuntimeError('existing backup hash mismatch')
        return backup
    temporary = backup.with_name(backup.name + '.copying')
    if temporary.exists(): temporary.unlink()
    shutil.copy2(source, temporary)
    if sha256(temporary) != original_hash: raise RuntimeError('backup hash mismatch')
    os.replace(temporary, backup)
    return backup

def public_plan(plan):
    return {k: v for k, v in plan.items() if k not in ('times', 'gain_db')}

def process_one(rel, target, state, lock, exempt=False, limiter=None, lowpass=None):
    source = ROOT / rel
    temp = RENDERED / (file_id(rel) + '.opus')
    try:
        with lock: entry = dict(state['files'][rel])
        if entry.get('status') == 'verified':
            if sha256(source) == entry['output_sha256']: return rel, 'verified-skip'
        original_hash = entry.get('original_sha256', entry.get('sha256'))
        if entry.get('status') == 'rendered' and entry.get('output_sha256'):
            current = sha256(source)
            if current == entry['output_sha256']:
                with lock:
                    state['files'][rel].update(status='verified', verified_at=now())
                    save_state(state)
                return rel, 'verified-recovered'
            if current == original_hash and temp.exists() and sha256(temp) == entry['output_sha256']:
                preserve_original(source, rel, original_hash)
                os.chmod(temp, source.stat().st_mode)
                os.replace(temp, source)
                with lock:
                    state['files'][rel].update(status='verified', verified_at=now())
                    save_state(state)
                return rel, 'verified-recovered'
        analysis_path = cache_path(rel)
        if not analysis_path.exists(): raise RuntimeError('original analysis cache missing')
        analysis = read_json(analysis_path)
        original_hash = analysis['sha256']
        if sha256(source) != original_hash:
            raise RuntimeError('source changed after analysis; re-analysis required')
        if exempt:
            with lock:
                state['files'][rel].update(status='verified', action='exempt',
                    original_sha256=original_hash, output_sha256=original_hash,
                    output_integrated_lufs=analysis['integrated_lufs'],
                    output_true_peak_dbtp=analysis['true_peak_dbtp'],
                    output_duration=analysis['duration'], output_cache=str(analysis_path),
                    verified_at=now(), error=None)
                save_state(state)
            return rel, 'exempt-unchanged'
        plan_path = PLANS / (file_id(rel) + '.json')
        if plan_path.exists(): plan = read_json(plan_path)
        else:
            plan = make_plan(analysis, target)
            atomic_json(plan_path, plan)
        if limiter is not None:
            if plan.get('limiter_linear') != limiter: plan['gain_trim_db'] = 0.0
            plan['limiter_linear'] = limiter
        if lowpass is not None:
            if plan.get('lowpass_hz') != lowpass: plan['gain_trim_db'] = 0.0
            plan['lowpass_hz'] = lowpass
        summary = public_plan(plan)
        if (abs(plan['requested_base_gain_db']) < 0.05 and
                plan['local_boost_seconds'] == 0 and analysis['true_peak_dbtp'] <= 0.1):
            with lock:
                state['files'][rel].update(status='verified', action='unchanged', plan=summary,
                    original_sha256=original_hash, output_sha256=original_hash,
                    output_integrated_lufs=analysis['integrated_lufs'],
                    output_true_peak_dbtp=analysis['true_peak_dbtp'], verified_at=now())
                save_state(state)
            return rel, 'unchanged'
        preserve_original(source, rel, original_hash)
        with lock:
            state['files'][rel].update(status='rendering', original_sha256=original_hash,
                plan=summary, error=None)
            save_state(state)
        measured = render_calibrated(source, temp, analysis, plan, VERIFY)
        atomic_json(plan_path, plan)
        output_hash = sha256(temp)
        with lock:
            state['files'][rel].update(status='rendered', output_sha256=output_hash,
                output_integrated_lufs=measured['integrated_lufs'],
                output_true_peak_dbtp=measured['true_peak_dbtp'],
                output_duration=measured['duration'], output_cache=measured['cache'])
            save_state(state)
        if sha256(source) != original_hash: raise RuntimeError('source changed while rendering')
        os.chmod(temp, source.stat().st_mode)
        os.replace(temp, source)
        if sha256(source) != output_hash: raise RuntimeError('post-replace hash mismatch')
        with lock:
            state['files'][rel].update(status='verified', action='normalized', sha256=output_hash,
                verified_at=now(), error=None)
            save_state(state)
        return rel, f"normalized I={analysis['integrated_lufs']}->{measured['integrated_lufs']}"
    except Exception as exc:
        with lock:
            state['files'][rel].update(status='error', error=str(exc))
            save_state(state)
        return rel, 'ERROR: ' + str(exc)

def final_summary(state, target):
    rows = []
    for rel, entry in state['files'].items():
        if entry.get('status') != 'verified': continue
        if sha256(ROOT / rel) != entry['output_sha256']:
            entry.update(status='error', error='final hash mismatch')
            continue
        rows.append(entry)
    save_state(state)
    report = {'created_at': now(), 'total': len(state['files']), 'verified': len(rows),
        'target_lufs': target, 'standard_target_lufs': state.get('standard_target_lufs'),
        'backup_policy': state.get('backup_policy', 'none'),
        'history_policy': state.get('history_policy', 'fresh-short-current-snapshot-history'),
        'volume_key_reduction_db': state.get('volume_key_reduction_db'),
        'reference_file': state.get('reference_file'),
        'normalized': sum(e.get('action') == 'normalized' for e in rows),
        'unchanged': sum(e.get('action') == 'unchanged' for e in rows),
        'exempt': sum(e.get('action') == 'exempt' for e in rows),
        'local_adjustment_files': sum(e.get('plan', {}).get('local_boost_seconds', 0) > 0 for e in rows),
        'before_lufs_min': min((e['integrated_lufs'] for e in rows), default=None),
        'before_lufs_max': max((e['integrated_lufs'] for e in rows), default=None),
        'after_lufs_min': min((e['output_integrated_lufs'] for e in rows), default=None),
        'after_lufs_max': max((e['output_integrated_lufs'] for e in rows), default=None),
        'after_nonexempt_lufs_min': min((e['output_integrated_lufs'] for e in rows if e.get('action') == 'normalized'), default=None),
        'after_nonexempt_lufs_max': max((e['output_integrated_lufs'] for e in rows if e.get('action') == 'normalized'), default=None),
        'after_nonexempt_true_peak_max': max((e['output_true_peak_dbtp'] for e in rows if e.get('action') == 'normalized'), default=None),
        'fallback_files': sum('fallback_acceptance' in e.get('plan', {}) for e in rows),
        'output_total_bytes': sum((ROOT / e['path']).stat().st_size for e in rows),
        'errors': {r: e.get('error') for r, e in state['files'].items() if e.get('status') == 'error'}}
    atomic_json(WORK / 'summary.json', report)
    return report

def main():
    import argparse, concurrent.futures, threading
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--only', help='process one exact relative path for validation')
    parser.add_argument('--configure-only', action='store_true', help='record targets without rendering')
    parser.add_argument('--retry-errors', action='store_true', help='retry only files currently marked error')
    parser.add_argument('--limiter', type=float, help='override linear limiter ceiling for retries')
    parser.add_argument('--lowpass', type=float, help='apply speech low-pass filter in Hz for retries')
    args = parser.parse_args()
    state = load_state()
    discovered = sorted(str(p.relative_to(ROOT)) for p in ROOT.rglob('*.opus') if p.is_file() and WORK not in p.parents)
    if set(discovered) != set(state['files']): raise SystemExit('inventory changed; rerun analyze')
    target = state.get('target_lufs')
    if target is None:
        if any(state['files'][r].get('status') != 'analyzed' for r in discovered):
            raise SystemExit('all files must be analyzed before choosing target')
        reference = max(discovered, key=lambda r: state['files'][r]['integrated_lufs'])
        target = state['files'][reference]['integrated_lufs']
        state.update(target_lufs=target, reference_file=reference)
    state.setdefault('mac_volume_step_db', 1.5)
    state.setdefault('volume_key_reduction_db', 3.0)
    state.setdefault('exempt_pattern', '大悲咒')
    state['standard_target_lufs'] = target - state['volume_key_reduction_db']
    save_state(state)
    if args.configure_only:
        print(json.dumps({'reference_lufs': target, 'standard_lufs': state['standard_target_lufs'],
            'exempt_pattern': state['exempt_pattern'], 'volume_key_reduction_db': state['volume_key_reduction_db']}, ensure_ascii=False))
        return
    selected = ([args.only] if args.only else
        [r for r in discovered if state['files'][r].get('status') == 'error'] if args.retry_errors else discovered)
    if args.only and args.only not in state['files']: raise SystemExit('unknown --only path')
    state['phase'] = 'normalizing'; save_state(state)
    lock = threading.Lock()
    print(f'NORMALIZE files={len(selected)} target={target} workers={args.workers}', flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = [pool.submit(process_one, rel,
            target if state['exempt_pattern'] in rel else state['standard_target_lufs'],
            state, lock, state['exempt_pattern'] in rel, args.limiter, args.lowpass) for rel in selected]
        for i, future in enumerate(concurrent.futures.as_completed(futures), 1):
            rel, result = future.result()
            print(f'[{i}/{len(selected)}] {rel} {result}', flush=True)
    if not args.only:
        state['phase'] = 'verified' if all(state['files'][r].get('status') == 'verified' for r in discovered) else 'normalization-incomplete'
        save_state(state)
        print('SUMMARY', json.dumps(final_summary(state, target), ensure_ascii=False), flush=True)

if __name__ == '__main__': main()
