"""Group sustained screen motion while retaining the native timestamps of cuts."""
import subprocess
import sys


def samples(video, threshold):
    # Score every decoded frame for cuts. Also take the first frame of each
    # 50 ms PTS bucket, so even an unpadded 0.2 s swipe gives four samples
    # at 30 fps. Using elapsed time avoids depending on a fixed frame rate.
    # Average across roughly 11x11 pixels or more before differencing. This
    # smooths changes to fine strokes at keyframes. Keep the full residual
    # above the noise floor so a small high-contrast popup still registers.
    floor = min(2, float(threshold) * 100)
    keys = ('scene_score', 'corr.corr.Y', 'signalstats.YAVG', 'signalstats.YLOW', 'signalstats.YMAX')
    filters = (
        f"select='gt(scene,{threshold})+isnan(prev_selected_t)+gt(floor(t*20),floor(prev_selected_t*20))',"
        "scale='max(2,min(192,iw/11))':'max(2,min(192,ih/11))':flags=area,"
        # Delay the reference by one microsecond. FFmpeg pairs each sample
        # with the last reference at or before it, even on irregular PTS.
        "format=yuv420p,settb=AVTB,split[now][ref];[ref]setpts=PTS+1[lag];"
        "[now][lag]corr=shortest=1,tblend=all_mode=difference,"
        f"lut=y='max(val-{floor},0)',signalstats"
        + ''.join(f',metadata=print:key=lavfi.{key}:file=-:direct=1' for key in keys)
    )
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-filter_threads', '1', '-i', video, '-an',
                             '-vf', filters, '-f', 'null', '-'], capture_output=True, text=True)
    if result.returncode:
        sys.stderr.write(result.stderr)
        sys.exit(f'scene-cues: ffmpeg failed on {video}')
    # Each metadata filter prints a timestamp line followed by its key/value.
    lines = iter(result.stdout.splitlines())
    for frame in lines:
        values = []
        for key in keys:
            if values and next(lines, '') != frame:
                sys.exit('scene-cues: mismatched ffmpeg timestamps')
            name, _, value = next(lines, '').partition('=')
            if name != f'lavfi.{key}':
                sys.exit(f'scene-cues: missing ffmpeg score {key}')
            values.append(float(value))
        yield float(frame.split('pts_time:')[1]), *values


def cues(frames, threshold):
    # Allow gaps between discrete scroll steps. Three changes distinguish
    # sustained motion from a single tick or a pulse and its return.
    previous = 0
    changes = []
    for t, scene, correlation, motion, low, peak in frames:
        if changes and t - changes[-1][1] > 0.3:
            yield from summarize(changes)
            changes = []
        if min(1, motion) > threshold:
            # Compression pulses keep the same structure. A uniform change
            # can also correlate perfectly, but shifts even the 10th percentile
            # of the differences. A strong local change (a quarter of the luma
            # range) can reveal a small badge diluted by the rest of the page.
            # Require enough area too: at the default threshold a 64-level
            # change must cover at least 0.5% of the frame to count alone.
            local = low == 0 and peak >= 64 and motion > 16 * threshold
            changed = correlation < 0.98 or low > 0 or local
            cut = local or (changed and scene > threshold)
            # Don't extend a window through a long VFR freeze.
            changes.append((max(previous, t - 0.1), t, cut, changed))
        previous = t
    yield from summarize(changes)


def summarize(changes):
    # Keep the gentler leading and trailing samples of a confirmed swipe.
    if sum(changed for _, _, _, changed in changes) >= 3:
        yield changes[0][0], changes[-1][1]
    else:
        for _, t, cut, _ in changes:
            if cut:
                yield t, t


if __name__ == '__main__':
    video, threshold = sys.argv[1:]
    rows = list(cues(samples(video, threshold), float(threshold)))
    for start, end in rows:
        print(f'{start:.3f}\t{end:.3f}\tscene')
    if not rows:
        # run-step merges stderr into a log appended verbatim to cues.tsv.
        print('# No visual change was detected. This does not prove nothing happened.', file=sys.stderr)
