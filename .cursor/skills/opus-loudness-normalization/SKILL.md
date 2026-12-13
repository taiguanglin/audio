---
name: opus-loudness-normalization
description: Analyzes and normalizes every Opus audio file with EBU R128 whole-file and short-term loudness, including quieter internal passages, resumable progress, safe overwrite, configurable backup policy, and verification. Use when a user asks to inspect all Opus files, make their volume consistent, raise quiet sections, align to the loudest file, or resume an interrupted audio-normalization session.
disable-model-invocation: true
---

# Opus Loudness Normalization

## Safety and scope

- Include every `*.opus` file recursively beneath the requested root; do not confuse the format name with a subdirectory.
- Inspect the full duration of every file with FFmpeg EBU R128, not only samples or peak levels.
- Treat metrics as inspection results; never claim to have listened to audio unless it was actually played.
- Honor the recorded backup policy. The current project explicitly uses `backup_policy: none`; do not create or retain original-audio backups. Always verify a temporary render before atomic replacement.
- Never overwrite an input with an unverified render. Verify decoding, stream shape, duration, loudness, and true peak first.
- If the user forbids agents, perform all work directly without subagents or workflows.

## Current project

Root: `/Users/paul/tai/audio`

Visible progress: `/Users/paul/tai/audio/opus-normalization/progress.json`

Scripts: [scripts/opus_loudness.py](scripts/opus_loudness.py), [scripts/opus_normalize.py](scripts/opus_normalize.py), and [scripts/self_test.py](scripts/self_test.py)

The inventory contains 428 files in the root, `jiangjing/`, and `yili/`. Re-scan on resume instead of assuming this count is unchanged. Exclude `opus-normalization/` itself so backups and test files never enter the inventory.

Current requested calibration: files whose names contain `大悲咒` are exempt and unchanged. The reference is −7.5 LUFS; all other files target −10.5 LUFS, representing two Mac volume-key steps at the explicitly recorded assumption of 1.5 dB per step (3 dB total). Keep these values in `progress.json`; do not silently change them.

Final status: 428/428 verified (426 normalized, 2 exempt), with no audit failures. The opening-noise repair scanned all 426 normalized files, repaired 386, and left 40 without excess opening gain unchanged; its report is `/Users/paul/tai/audio/opus-normalization/opening-noise-repair.json`. Other reports are `/Users/paul/tai/audio/opus-normalization/REPORT.md` and `/Users/paul/tai/audio/opus-normalization/final-audit.json`. Original-audio backups were explicitly deleted and old Git history was replaced with a fresh short history containing only current-version uploads.

## Workflow

1. Read `opus-normalization/progress.json` and the relevant per-file cache in `opus-normalization/analysis/`.
2. Run full-file analysis for every pending or externally changed file. Cache identity is the source SHA-256.
3. Only after every analysis succeeds, set the reference to the maximum valid integrated loudness (LUFS) among the original files. Record the reference, exempt pattern, volume-key reduction, and per-group targets.
4. For each non-exempt file, identify active frames whose short-term loudness is below target. Apply `speechnorm=peak=0.125:expansion=50:compression=10:threshold=0.003`, then gate the normalized signal with `sidechaingate=threshold=0.003:ratio=20:range=0.001:attack=5:release=80:detection=rms`, using the unprocessed input as the activity key. This prevents the initial 50× speechnorm state from boosting leading room noise. Measure the gated input with loudnorm JSON, then apply the exact whole-file LUFS gain and a limiter.
5. Use a closed loop of render → full re-analysis → gain correction, at most six attempts. Accept integrated loudness within ±1.5 LU, duration/stream shape equality, and output true peak no more than 1 dB above the original with an absolute 2.5 dBTP ceiling. For files with LRA ≥ 6, require at least 0.5 LU median improvement in active quiet-speech frames. This project's six final fallback renders were explicitly documented at ±1.75 LU and absolute peak ≤2.5 dBTP; do not apply that fallback to new files without full revalidation.
6. Render to `opus-normalization/rendered/`, never directly over the source. Validate the synthetic flow and real-audio copies before touching originals.
7. When backups are enabled, preserve a hash-verified original under `opus-normalization/originals/`. When `backup_policy` is `none`, do not create a backup. In either mode, atomically replace the source only when all checks pass.
8. Record output SHA-256 and `verified` status immediately. On resume, skip a verified file only if its current hash equals the recorded output hash. Reprocess changed or incomplete files.
9. Finish only when every discovered file is verified and the final report agrees with the progress file.

## Commands

Run from `/Users/paul/tai/audio` using the workspace Python when NumPy is needed.

```bash
python3 /Users/paul/.cursor/skills/opus-loudness-normalization/scripts/opus_loudness.py analyze --workers 4
python3 /Users/paul/.cursor/skills/opus-loudness-normalization/scripts/opus_loudness.py status
/Users/paul/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3 /Users/paul/.cursor/skills/opus-loudness-normalization/scripts/self_test.py
/Users/paul/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3 /Users/paul/.cursor/skills/opus-loudness-normalization/scripts/opus_normalize.py --workers 3
/Users/paul/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3 /Users/paul/.cursor/skills/opus-loudness-normalization/scripts/opus_normalize.py --workers 3 --retry-errors --lowpass 12000
python3 /Users/paul/tai/audio/opus-normalization/final_audit.py

# Audit and repair excessive leading gain in outputs made by the old ungated flow
python3 /Users/paul/tai/audio/opus-normalization/repair_opening_noise.py --dry-run
python3 /Users/paul/tai/audio/opus-normalization/repair_opening_noise.py --render-only --only '2024年11月11日Tai師父答疑.opus'
python3 /Users/paul/tai/audio/opus-normalization/repair_opening_noise.py --workers 3
```

For a background run, retain the job ID and collect its output before reporting completion. Do not start a duplicate analysis or render job while one is active.

## Progress states

`pending` → `analyzed` → `rendering` → `rendered` → `verified`

`error` requires investigation; do not count it as complete. The JSON `phase`, `counts`, `target_lufs`, and `updated_at` fields provide a compact resume summary.

## Quality rules

- Use smooth gain transitions to avoid clicks and pumping.
- Exclude silence and low-activity room noise from local speech boost; do not turn pauses into loud noise. Use the unprocessed signal as the gate key, because a gate placed after speechnorm would detect the already-boosted noise.
- Regression-test leading non-zero noise, adjacent correction intervals with different gains, and exact silence. An exact-silence test alone does not cover the initial max-expansion defect.
- Account for Opus true-peak overshoot and enforce the recorded relative/absolute peak limits after encoding.
- Expect another lossy encode; honor the no-backup policy and avoid reprocessing verified outputs.
- Validate utility changes on synthetic audio or copies before touching real sources.

## Artifact checks

After creating or changing a deliverable, run:

```bash
/Users/paul/.openclaw/workspace/bin/verify-artifact.py <path>
```

Report the actual `VERDICT:` line. Keep reports and progress outside hidden directories.
