#!/usr/bin/env python3
"""Resumable EBU R128 analysis and normalization for a tree of Opus files."""
import argparse, concurrent.futures, datetime, hashlib, json, os, re, subprocess, sys
from pathlib import Path

VERSION = 1
ROOT = Path('/Users/paul/tai/audio')
WORK = ROOT / 'opus-normalization'
STATE = WORK / 'progress.json'
FRAME_RE = re.compile(r'\bt:\s*(\d+(?:\.\d+)?)\s+TARGET:.*?\bM:\s*(-?\d+(?:\.\d+)?)\s+S:\s*(-?\d+(?:\.\d+)?)')

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()

def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)

def probe(path):
    cp = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a:0',
        '-show_entries', 'stream=codec_name,sample_rate,channels,bit_rate:format=duration,size,bit_rate',
        '-of', 'json', str(path)], capture_output=True, text=True, check=True)
    data = json.loads(cp.stdout)
    stream = data['streams'][0]; fmt = data['format']
    return {'duration': float(fmt.get('duration') or 0), 'size': int(fmt.get('size') or path.stat().st_size),
        'bit_rate': int(fmt.get('bit_rate') or stream.get('bit_rate') or 32000),
        'sample_rate': int(stream.get('sample_rate') or 48000), 'channels': int(stream['channels'])}

def number(line, key):
    m = re.search(r'^\s*' + re.escape(key) + r':\s*(-?\d+(?:\.\d+)?)', line)
    return float(m.group(1)) if m else None

def analyze_one(root, relative, cache_dir=None):
    path = root / relative
    source_hash = sha256(path)
    info = probe(path)
    cmd = ['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'info', '-threads', '1',
        '-i', str(path), '-map', '0:a:0', '-af', 'ebur128=peak=true:framelog=info', '-f', 'null', '-']
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, encoding='utf-8', errors='replace', bufsize=1)
    frames, current, summary = [], None, {}
    def append_frame(frame):
        if frame is not None:
            frames.append([round(frame[0], 3), frame[1], frame[2]])
    for line in proc.stderr:
        m = FRAME_RE.search(line)
        if m:
            t, momentary, short = float(m.group(1)), float(m.group(2)), float(m.group(3))
            bucket = int(t * 2)
            if current is None or bucket != current[0]:
                append_frame(current[1] if current else None)
                current = [bucket, [t, momentary, short]]
            else:
                current[1] = [t, momentary, short]
            continue
        for key, name in [('I', 'integrated_lufs'), ('LRA', 'lra_lu'), ('Peak', 'true_peak_dbtp')]:
            value = number(line, key)
            if value is not None:
                summary[name] = value
    rc = proc.wait()
    append_frame(current[1] if current else None)
    if rc or 'integrated_lufs' not in summary:
        tail = f'ffmpeg exit {rc}; measurements={summary}'
        raise RuntimeError(tail)
    result = {'version': VERSION, 'path': relative, 'sha256': source_hash, 'status': 'analyzed',
        'analyzed_at': now(), **info, **summary, 'frames': frames}
    cache_dir = Path(cache_dir) if cache_dir else WORK / 'analysis'
    cache = cache_dir / (hashlib.sha1(relative.encode()).hexdigest() + '.json')
    atomic_json(cache, result)
    result['cache'] = str(cache)
    return result

def load_state():
    if STATE.exists():
        with STATE.open(encoding='utf-8') as f: return json.load(f)
    return {'version': VERSION, 'root': str(ROOT), 'phase': 'inventory', 'created_at': now(), 'files': {}}

def save_state(state):
    state['updated_at'] = now()
    entries = state['files'].values()
    state['counts'] = {status: sum(e.get('status') == status for e in entries)
        for status in sorted({e.get('status', 'unknown') for e in entries})}
    atomic_json(STATE, state)

def command_analyze(workers):
    state = load_state()
    files = sorted(p for p in ROOT.rglob('*') if p.is_file() and p.suffix.lower() == '.opus' and WORK not in p.parents)
    relatives = [str(p.relative_to(ROOT)) for p in files]
    state['phase'] = 'analyzing'; state['total'] = len(files)
    for rel in relatives:
        old = state['files'].get(rel, {})
        cache = WORK / 'analysis' / (hashlib.sha1(rel.encode()).hexdigest() + '.json')
        if cache.exists() and old.get('status') not in ('normalized', 'verified'):
            try:
                with cache.open(encoding='utf-8') as f: cached = json.load(f)
                if cached['sha256'] == sha256(ROOT / rel) and cached['version'] == VERSION:
                    state['files'][rel] = {k: v for k, v in cached.items() if k != 'frames'}
                    continue
            except (ValueError, KeyError, OSError): pass
            if old.get('status') not in ('normalized', 'verified'):
                state['files'][rel] = {'status': 'pending'}
        else:
            if old.get('status') not in ('normalized', 'verified'):
                state['files'][rel] = {'status': 'pending'}
            else:
                state['files'].setdefault(rel, old)
    save_state(state)
    todo = [r for r in relatives if state['files'][r].get('status') not in
            ('analyzed', 'normalized', 'verified')]
    print(f'ANALYZE total={len(files)} remaining={len(todo)} workers={workers}', flush=True)
    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(analyze_one, ROOT, rel): rel for rel in todo}
        for future in concurrent.futures.as_completed(futures):
            rel = futures[future]
            try:
                result = future.result()
                state['files'][rel] = {k: v for k, v in result.items() if k != 'frames'}
                state['files'][rel]['status'] = 'analyzed'
            except Exception as exc:
                state['files'][rel] = {'status': 'error', 'error': str(exc)}
                print(f'ERROR {rel}: {exc}', flush=True)
            completed += 1
            save_state(state)
            print(f'[{completed}/{len(todo)}] {rel} {state["files"][rel]["status"]}', flush=True)
    state['phase'] = 'analyzed' if all(state['files'][r].get('status') == 'analyzed' for r in relatives) else 'analysis-incomplete'
    save_state(state)
    print('PHASE', state['phase'], 'COUNTS', state['counts'], flush=True)

def command_status():
    state = load_state()
    print(json.dumps({k: state.get(k) for k in ('phase', 'total', 'counts', 'target_lufs', 'updated_at')}, ensure_ascii=False, indent=2))

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['analyze', 'status'])
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    if args.command == 'analyze': command_analyze(max(1, args.workers))
    else: command_status()

if __name__ == '__main__': main()
