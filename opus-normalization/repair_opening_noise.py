#!/usr/bin/env python3
"""Repair only excessive leading-speechnorm gain in already-normalized Opus files.

The pre-normalization analysis is the activity reference. Only opening frames whose
original momentary loudness was below -45 LUFS are eligible. The repair removes
local boost beyond the original whole-file gain; it does not mute the opening or
change speech-level frames. Original-audio backups remain disabled by policy.
"""
import argparse
import concurrent.futures
import json
import math
import os
import re
import statistics
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent /
    '.cursor/skills/opus-loudness-normalization/scripts'))
import opus_loudness as o
import opus_normalize as n

REPORT = o.WORK / 'opening-noise-repair.json'
VERIFY_OPENING = n.VERIFY / 'opening'
MAX_OPENING_SECONDS = 60.0
ORIGINAL_QUIET_FLOOR = -45.0
MIN_EXCESS_DB = 6.0


def first_subtitle_start(rel):
    candidates = [o.ROOT / 'srt' / (Path(rel).stem + '.srt'), o.ROOT / Path(rel).with_suffix('.srt')]
    for path in candidates:
        if not path.exists():
            continue
        match = re.search(r'(\d+):(\d+):(\d+),(\d+)\s*-->', path.read_text(encoding='utf-8-sig'))
        if match:
            hour, minute, second, millis = map(int, match.groups())
            return hour * 3600 + minute * 60 + second + millis / 1000
    return None


def opening_plan(rel, entry):
    before = n.read_json(entry['cache'])
    current = n.read_json(entry['output_cache'])
    plan_path = n.PLANS / (n.file_id(rel) + '.json')
    plan = n.read_json(plan_path)
    base_gain = float(plan['requested_base_gain_db'])
    first_speech = first_subtitle_start(rel)
    boundary = MAX_OPENING_SECONDS if first_speech is None else min(MAX_OPENING_SECONDS, first_speech - 0.05)
    corrections = []
    for old, processed in zip(before['frames'], current['frames']):
        t, original_m, _ = old
        if t > boundary:
            break
        # Without subtitles, stop at the first clearly active original frame.
        if first_speech is None and original_m >= -30.0:
            break
        processed_m = processed[1]
        if original_m >= ORIGINAL_QUIET_FLOOR or processed_m <= -50.0:
            continue
        desired_m = original_m + base_gain
        excess = processed_m - desired_m
        if excess >= MIN_EXCESS_DB:
            corrections.append({
                'start': max(0.0, t - 0.5), 'end': t,
                'original_momentary_lufs': original_m,
                'processed_momentary_lufs': processed_m,
                'desired_momentary_lufs': desired_m,
                'reduction_db': round(min(60.0, excess), 3),
            })
    if not corrections:
        return None
    return {
        'version': 1, 'before': before, 'current': current, 'plan_path': plan_path,
        'plan': plan, 'base_gain_db': base_gain, 'first_subtitle_start': first_speech,
        'corrections': corrections, 'last_correction_end': corrections[-1]['end'],
    }


def volume_filter(corrections):
    """Ramp attenuation without releasing early; restore unity after the last interval."""
    by_start = {round(c['start'], 3): -c['reduction_db'] for c in corrections}
    count = max(1, math.ceil(corrections[-1]['end'] * 2))
    values = [by_start.get(round(i * 0.5, 3), 0.0) for i in range(count)]
    fade = 0.04
    knots = [(0.0, values[0])]
    for i in range(1, len(values)):
        boundary = i * 0.5
        previous, current = values[i - 1], values[i]
        if abs(current - previous) < 1e-9:
            continue
        if previous == 0.0:
            # Reach full attenuation by the corrected interval's first sample.
            knots.extend([(boundary - fade, 0.0), (boundary, current)])
        elif current == 0.0:
            # Do not release attenuation inside the corrected interval: even a
            # few milliseconds of boosted noise can dominate its energy average.
            knots.extend([(boundary, previous), (boundary + fade, 0.0)])
        else:
            # Hold the preceding correction for its whole measurement window;
            # ramp only in the following interval, where validation also runs.
            knots.extend([(boundary, previous), (boundary + fade, current)])
    end = len(values) * 0.5
    if values[-1] != 0.0:
        knots.extend([(end, values[-1]), (end + fade, 0.0)])
    else:
        knots.append((end, 0.0))

    def linear(db):
        return f'{10.0 ** (db / 20.0):.12g}'

    expression = '1'
    for i in range(len(knots) - 2, -1, -1):
        t0, gain0 = knots[i]
        t1, gain1 = knots[i + 1]
        if abs(gain1 - gain0) < 1e-9:
            segment = linear(gain0)
        else:
            segment = (f'({linear(gain0)}+({linear(gain1)}-({linear(gain0)}))'
                       f'*(t-{t0:.3f})/{t1 - t0:.3f})')
        expression = f'if(lt(t,{t1:.3f}),{segment},{expression})'
    return f"volume='{expression}':eval=frame"


def validate_repair(candidate, measured):
    problems = []
    current = candidate['current']
    if (measured['channels'] != current['channels'] or
            measured['sample_rate'] != current['sample_rate']):
        problems.append('audio stream shape changed')
    if abs(measured['duration'] - current['duration']) > 0.35:
        problems.append('duration differs by over 0.35 s')
    if abs(measured['integrated_lufs'] - current['integrated_lufs']) > 0.75:
        problems.append('whole-file integrated loudness changed by over 0.75 LU')
    before = candidate['before']
    target = candidate['plan']['target_lufs']
    tolerance = 1.75 if 'fallback_acceptance' in candidate['plan'] else 1.5
    if abs(measured['integrated_lufs'] - target) > tolerance:
        problems.append('integrated loudness falls outside the documented target tolerance')
    if measured['integrated_lufs'] < before['integrated_lufs'] - 1.0:
        problems.append('integrated loudness falls over 1 LU below the original')
    original_peak_limit = (2.5 if 'fallback_acceptance' in candidate['plan'] else
        max(0.1, min(2.5, before['true_peak_dbtp'] + 1.0)))
    if measured['true_peak_dbtp'] > original_peak_limit:
        problems.append('true peak exceeds the original validation ceiling')
    check = dict(before)
    check['plan'] = {'target_lufs': target}
    quiet_gain = n.quiet_speech_improvement(check, measured)
    if before['lra_lu'] >= 6.0 and quiet_gain is not None and quiet_gain < 0.5:
        problems.append('quiet-speech improvement falls below the original validation gate')
    repaired_frames = {round(frame[0], 3): frame for frame in measured['frames']}
    for correction in candidate['corrections']:
        frame = repaired_frames.get(round(correction['end'], 3))
        if frame is None:
            problems.append('corrected frame missing after render')
            break
        old_m = correction['processed_momentary_lufs']
        new_m = frame[1]
        required_drop = min(4.0, correction['reduction_db'] * 0.5)
        if new_m > old_m - required_drop:
            problems.append(f"opening frame {correction['end']} dropped only {old_m - new_m:.1f} LU")
        if new_m > correction['desired_momentary_lufs'] + 4.5:
            problems.append(f"opening frame {correction['end']} remains above desired loudness")
    start = candidate['last_correction_end'] + 0.5
    comparisons = [(old, repaired_frames.get(round(old[0], 3))) for old in current['frames']
                   if start <= old[0] <= start + 10 and old[1] >= -50]
    differences = [(abs(new[1] - old[1]), old[1]) for old, new in comparisons
                   if new is not None and new[1] > -70]
    if differences:
        active_differences = [difference for difference, old_m in differences if old_m >= -20.0]
        # A single near-silent momentary frame can move several LU after another
        # lossy encode. Keep the strict 2.5 LU bound on active speech, a 4 LU
        # codec-drift ceiling elsewhere, and the median bound on every frame.
        if (statistics.median(difference for difference, _ in differences) > 0.75 or
                (active_differences and max(active_differences) > 2.5) or
                max(difference for difference, _ in differences) > 4.0):
            problems.append('speech following the repaired opening changed excessively')
    return problems


def render_candidate(rel, entry):
    source = o.ROOT / rel
    source_hash = o.sha256(source)
    if source_hash != entry['output_sha256']:
        raise RuntimeError('source hash differs from the verified normalized output')
    candidate = opening_plan(rel, entry)
    if candidate is None:
        return None
    temp = n.RENDERED / (n.file_id(rel) + '.opening.opus')
    current = candidate['current']
    bitrate = min(128000, max(32000, int(current['bit_rate'])))
    trim = 0.0
    limiter = 0.9
    problems = []
    for _attempt in range(1, 7):
        filters = (volume_filter(candidate['corrections']) +
            f',alimiter=limit={limiter}:level=false:attack=5:release=80:latency=true' +
            f',volume={trim:.6f}dB')
        encoded = subprocess.run([
            'ffmpeg', '-y', '-hide_banner', '-nostdin', '-loglevel', 'error', '-threads', '1',
            '-i', str(source), '-map_metadata', '0', '-af', filters,
            '-ar', str(current['sample_rate']), '-c:a', 'libopus', '-b:a', str(bitrate),
            '-vbr', 'on', '-compression_level', '10', str(temp)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='replace')
        if encoded.returncode or encoded.stderr.strip():
            raise RuntimeError(f'opening repair render failed ({encoded.returncode}): {encoded.stderr[-1000:]}')
        measured = o.analyze_one(temp.parent, temp.name, VERIFY_OPENING)
        problems = validate_repair(candidate, measured)
        if not problems:
            break
        if not all(problem.startswith(('integrated loudness', 'true peak')) for problem in problems):
            break
        if any(problem.startswith('true peak') for problem in problems) and limiter > 0.841395:
            limiter = 0.841395
            continue
        if not all(problem.startswith('integrated loudness') for problem in problems):
            break
        target = candidate['plan']['target_lufs']
        tolerance = 1.75 if 'fallback_acceptance' in candidate['plan'] else 1.5
        lower = max(target - tolerance + 0.2, candidate['before']['integrated_lufs'] - 0.9)
        upper = target + tolerance - 0.2
        if measured['integrated_lufs'] < lower:
            trim += lower - measured['integrated_lufs']
        elif measured['integrated_lufs'] > upper:
            trim += upper - measured['integrated_lufs']
        else:
            trim += target - measured['integrated_lufs']
    if problems:
        raise RuntimeError('; '.join(problems))
    candidate.update(source=source, source_hash=source_hash, temp=temp, measured=measured,
                     whole_file_gain_trim_db=round(trim, 6), limiter_linear=limiter,
                     output_hash=o.sha256(temp))
    return candidate


def result_row(rel, status, candidate=None, error=None):
    row = {'path': rel, 'status': status, 'error': error}
    if candidate:
        corrections = candidate['corrections']
        row.update(corrected_frames=len(corrections),
                   corrected_seconds=sum(c['end'] - c['start'] for c in corrections),
                   max_reduction_db=max(c['reduction_db'] for c in corrections),
                   last_correction_end=candidate['last_correction_end'],
                   first_subtitle_start=candidate['first_subtitle_start'])
        if 'measured' in candidate:
            row.update(output_integrated_lufs=candidate['measured']['integrated_lufs'],
                       output_true_peak_dbtp=candidate['measured']['true_peak_dbtp'],
                       whole_file_gain_trim_db=candidate.get('whole_file_gain_trim_db', 0.0),
                       limiter_linear=candidate.get('limiter_linear'),
                       output_sha256=candidate['output_hash'])
    return row


def recover_replaced_source(rel, state, lock):
    """Recover if interrupted after atomic replacement but before state commit."""
    entry = state['files'][rel]
    plan_path = n.PLANS / (n.file_id(rel) + '.json')
    if not plan_path.exists():
        return None
    plan = n.read_json(plan_path)
    repair = plan.get('opening_noise_repair')
    if not repair:
        return None
    source = o.ROOT / rel
    if o.sha256(source) == entry['output_sha256']:
        return None
    if o.sha256(source) != repair['output_sha256']:
        return None
    temp = n.RENDERED / (n.file_id(rel) + '.opening.opus')
    measured_path = VERIFY_OPENING / (n.file_id(temp.name) + '.json')
    measured = n.read_json(measured_path)
    if measured['sha256'] != repair['output_sha256']:
        raise RuntimeError('recovery measurement hash mismatch')
    with lock:
        state['files'][rel].update(status='verified', action='normalized',
            sha256=repair['output_sha256'], output_sha256=repair['output_sha256'],
            output_integrated_lufs=measured['integrated_lufs'],
            output_true_peak_dbtp=measured['true_peak_dbtp'],
            output_duration=measured['duration'], output_cache=str(measured_path),
            plan=n.public_plan(plan), verified_at=o.now(), error=None)
        o.save_state(state)
    candidate = {'corrections': repair['corrections'],
                 'last_correction_end': repair['last_correction_end'],
                 'first_subtitle_start': first_subtitle_start(rel),
                 'measured': measured, 'output_hash': repair['output_sha256']}
    return result_row(rel, 'verified-recovered', candidate)


def repair_one(rel, state, lock, apply):
    entry = dict(state['files'][rel])
    repair = entry.get('plan', {}).get('opening_noise_repair')
    if repair and o.sha256(o.ROOT / rel) == entry['output_sha256']:
        candidate = {'corrections': repair['corrections'],
                     'last_correction_end': repair['last_correction_end'],
                     'first_subtitle_start': first_subtitle_start(rel),
                     'measured': {'integrated_lufs': entry['output_integrated_lufs'],
                                  'true_peak_dbtp': entry['output_true_peak_dbtp']},
                     'whole_file_gain_trim_db': repair.get('whole_file_gain_trim_db', 0.0),
                     'limiter_linear': repair.get('limiter_linear'),
                     'output_hash': entry['output_sha256']}
        return result_row(rel, 'verified-skip', candidate)
    recovered = recover_replaced_source(rel, state, lock) if apply else None
    if recovered:
        return recovered
    candidate = None
    try:
        candidate = render_candidate(rel, entry)
        if candidate is None:
            return result_row(rel, 'no-excess-opening-gain')
        if not apply:
            return result_row(rel, 'render-validated', candidate)
        repair = {'version': 1, 'method': 'cached-original-activity-envelope',
                  'original_quiet_floor_lufs': ORIGINAL_QUIET_FLOOR,
                  'base_gain_db': candidate['base_gain_db'],
                  'corrected_frames': len(candidate['corrections']),
                  'last_correction_end': candidate['last_correction_end'],
                  'max_reduction_db': max(c['reduction_db'] for c in candidate['corrections']),
                  'whole_file_gain_trim_db': candidate.get('whole_file_gain_trim_db', 0.0),
                  'limiter_linear': candidate.get('limiter_linear'),
                  'input_sha256': candidate['source_hash'], 'output_sha256': candidate['output_hash'],
                  'corrections': candidate['corrections']}
        plan = candidate['plan']
        plan['opening_noise_repair'] = repair
        o.atomic_json(candidate['plan_path'], plan)
        measured = candidate['measured']
        if o.sha256(candidate['source']) != candidate['source_hash']:
            raise RuntimeError('source changed while rendering')
        os.chmod(candidate['temp'], candidate['source'].stat().st_mode)
        os.replace(candidate['temp'], candidate['source'])
        if o.sha256(candidate['source']) != candidate['output_hash']:
            raise RuntimeError('post-replace hash mismatch')
        with lock:
            state['files'][rel].update(status='verified', action='normalized',
                sha256=candidate['output_hash'], output_sha256=candidate['output_hash'],
                output_integrated_lufs=measured['integrated_lufs'],
                output_true_peak_dbtp=measured['true_peak_dbtp'],
                output_duration=measured['duration'], output_cache=measured['cache'],
                plan=n.public_plan(plan), verified_at=o.now(), error=None)
            o.save_state(state)
        return result_row(rel, 'repaired-verified', candidate)
    except Exception as exc:
        if apply:
            with lock:
                state['files'][rel].update(status='error', error='opening repair: ' + str(exc))
                o.save_state(state)
        return result_row(rel, 'error', candidate, str(exc))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=3)
    parser.add_argument('--only', help='process one exact relative path')
    parser.add_argument('--render-only', action='store_true', help='validate renders without replacing sources')
    parser.add_argument('--dry-run', action='store_true', help='list candidates without rendering')
    parser.add_argument('--retry-errors', action='store_true', help='process only failed opening repairs')
    args = parser.parse_args()
    state = o.load_state()
    selected = ([args.only] if args.only else
                [rel for rel, entry in state['files'].items()
                 if entry.get('action') == 'normalized' and
                 (not args.retry_errors or entry.get('status') == 'error')])
    if args.only and args.only not in state['files']:
        raise SystemExit('unknown --only path')
    if args.dry_run:
        rows = []
        for rel in selected:
            candidate = opening_plan(rel, state['files'][rel])
            rows.append(result_row(rel, 'candidate' if candidate else 'no-excess-opening-gain', candidate))
    else:
        rows = []
        lock = threading.Lock()
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {pool.submit(repair_one, rel, state, lock, not args.render_only): rel
                       for rel in selected}
            for index, future in enumerate(concurrent.futures.as_completed(futures), 1):
                row = future.result()
                rows.append(row)
                print(f"[{index}/{len(selected)}] {json.dumps(row, ensure_ascii=False)}", flush=True)
    report = {'version': 1, 'mode': 'dry-run' if args.dry_run else 'render-only' if args.render_only else 'apply',
              'created_at': o.now(), 'selected': len(rows),
              'candidates': sum(row['status'] in ('candidate', 'render-validated', 'repaired-verified',
                                                   'verified-skip', 'verified-recovered') for row in rows),
              'errors': sum(row['status'] == 'error' for row in rows), 'results': rows}
    o.atomic_json(REPORT, report)
    if not args.dry_run and not args.render_only and not args.only:
        state['phase'] = ('verified' if not report['errors'] and all(entry.get('status') == 'verified'
                          for entry in state['files'].values()) else 'opening-repair-incomplete')
        o.save_state(state)
        n.final_summary(state, state['target_lufs'])
    print('SUMMARY ' + json.dumps({key: value for key, value in report.items() if key != 'results'},
                                    ensure_ascii=False), flush=True)
    if report['errors']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
