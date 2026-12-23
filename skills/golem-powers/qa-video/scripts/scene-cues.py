"""Group sustained screen motion while retaining the native timestamps of cuts."""
import subprocess
import sys


def samples(video, threshold):
    # Score every decoded frame for cuts. Also take the first frame of each
    # 50 ms PTS bucket, so even an unpadded 0.2 s swipe gives four samples
    # at 30 fps. Using elapsed time avoids depending on a fixed frame rate.
    # Average at least 4x4 pixels per cell, including on small recordings.
    # Subtract a two-level luma noise floor (less at sensitive thresholds)
    # and cap outliers so a few bright pixels can't dominate the mean.
    floor = min(2, float(threshold) * 100)
    filters = (
        f"select='gt(scene,{threshold})+isnan(prev_selected_t)+gt(floor(t*20),floor(prev_selected_t*20))',"
        "scale='max(2,min(192,iw/4))':'max(2,min(192,ih/4))':flags=area,"
        "format=yuv420p,tblend=all_mode=difference,"
        f"lut=y='clip(val-{floor},0,32)',signalstats,"
        "metadata=print:key=lavfi.scene_score:file=-:direct=1,"
        "metadata=print:key=lavfi.signalstats.YAVG:file=-:direct=1"
    )
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-filter_threads', '1', '-i', video, '-an',
                             '-vf', filters, '-f', 'null', '-'], capture_output=True, text=True)
    if result.returncode:
        sys.stderr.write(result.stderr)
        sys.exit(f'scene-cues: ffmpeg failed on {video}')
    # Each metadata filter prints a timestamp line followed by its key/value.
    lines = iter(result.stdout.splitlines())
    for frame in lines:
        scene = next(lines, '')
        other = next(lines, '')
        motion = next(lines, '')
        if (frame != other or not scene.startswith('lavfi.scene_score=') or
                not motion.startswith('lavfi.signalstats.YAVG=')):
            sys.exit('scene-cues: missing or mismatched ffmpeg scores')
        yield (float(frame.split('pts_time:')[1]), float(scene.split('=')[1]),
               float(motion.split('=')[1]))


def cues(frames, threshold):
    # Allow gaps between discrete scroll steps. Three changes distinguish
    # sustained motion from a single tick or a pulse and its return.
    previous = 0
    changes = []
    for t, scene, motion in frames:
        if changes and t - changes[-1][1] > 0.3:
            yield from summarize(changes)
            changes = []
        if min(1, motion) > threshold:
            # Don't extend a window through a long VFR freeze.
            changes.append((max(previous, t - 0.1), t, scene > threshold))
        previous = t
    yield from summarize(changes)


def summarize(changes):
    if len(changes) >= 3:
        yield changes[0][0], changes[-1][1]
    else:
        for _, t, cut in changes:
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
