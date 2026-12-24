"""Group sustained screen motion while retaining the native timestamps of cuts."""
import subprocess
import sys
from typing import NamedTuple


def samples(video, threshold):
    # Score every decoded frame for cuts. Also take the first frame of each
    # 50 ms PTS bucket, so even an unpadded 0.2 s swipe gives four samples
    # at 30 fps. Using elapsed time avoids depending on a fixed frame rate.
    # Average across roughly 11x11 pixels or more before differencing. This
    # smooths changes to fine strokes at keyframes. Keep the full residual
    # above the noise floor so a small high-contrast popup still registers.
    floor = min(2, float(threshold) * 100)
    slow = ('corr.corr.Y', 'signalstats.YDIF')
    near = ('scene_score', 'corr.corr.Y', 'signalstats.YAVG', 'signalstats.YLOW', 'signalstats.YMAX')

    def emit(keys):
        return ''.join(f',metadata=print:key=lavfi.{key}:file=-:direct=1' for key in keys)

    filters = (
        f"select='gt(scene,{threshold})+isnan(prev_selected_t)+gt(floor(t*20),floor(prev_selected_t*20))',"
        "scale='max(2,min(192,iw/11))':'max(2,min(192,ih/11))':flags=area,"
        # Delay the reference by one microsecond. FFmpeg pairs each sample
        # with the last reference at or before it, even on irregular PTS.
        # Also compare to half a second ago, holding the first sample
        # during startup. YDIF measures each step before noise filtering.
        "format=yuv420p,settb=AVTB,split=3[now][ref][old];[ref]setpts=PTS+1[lag];"
        "[old]setpts='PTS+500000*gt(N,0)'[past];"
        f"[now][past]corr=shortest=1,signalstats{emit(slow)}[current];"
        "[current][lag]corr=shortest=1,tblend=all_mode=difference,"
        f"lut=y='max(val-{floor},0)',signalstats{emit(near)}"
    )
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-filter_threads', '1', '-i', video, '-an',
                             '-vf', filters, '-f', 'null', '-'], capture_output=True, text=True)
    if result.returncode:
        sys.stderr.write(result.stderr)
        sys.exit(f'scene-cues: ffmpeg failed on {video}')
    # Each metadata filter prints a timestamp line followed by its key/value.
    lines = iter(result.stdout.splitlines())
    # tblend emits no difference for the first frame. Its frame numbers
    # then trail the first comparison by one, so match by timestamp.
    for index, frame in enumerate(lines):
        values = []
        for key in slow + (near if index else ()):
            if values and next(lines, '').partition('pts:')[2] != frame.partition('pts:')[2]:
                sys.exit('scene-cues: mismatched ffmpeg timestamps')
            name, _, value = next(lines, '').partition('=')
            if name != f'lavfi.{key}':
                sys.exit(f'scene-cues: missing ffmpeg score {key}')
            values.append(float(value))
        if index:
            yield float(frame.split('pts_time:')[1]), *values


class Change(NamedTuple):
    start: float
    end: float
    cut: bool
    immediate: bool
    above_floor: bool
    moving: bool
    past: float


def cues(frames, threshold):
    # Allow gaps between discrete scroll steps. Three changes distinguish
    # sustained motion from a single tick or a pulse and its return.
    previous = 0
    changes = []
    for t, past, step, scene, correlation, motion, low, peak in frames:
        if changes and t - changes[-1].end > 0.3:
            yield from summarize(changes)
            changes = []
        # Compression pulses keep the same structure. A uniform change
        # can also correlate perfectly, but shifts even the 10th percentile
        # of the differences. A strong local change (a quarter of the luma
        # range) can reveal a small badge diluted by the rest of the page.
        # Require enough area too: at the default threshold a 64-level
        # change must cover at least 0.5% of the frame to count alone.
        local = low == 0 and peak >= 64 and motion > 16 * threshold
        changed = motion > threshold and (correlation < 0.98 or low > 0 or local)
        # Sparse text can shift average luma by less than one level. Require
        # similar neighbours to reject grain, and some drift to reject tiny
        # changes as the encoder settles. Lag alone would extend every cut.
        moving = step >= 1 or (step >= 0.05 and 0.9 <= correlation < 0.999)
        above_floor = motion > threshold or step >= 1
        if threshold < 1 and (above_floor or moving):
            cut = local or (changed and scene > threshold)
            # Don't extend a window through a long VFR freeze.
            changes.append(Change(max(previous, t - 0.1), t, cut, changed, above_floor, moving, past))
        previous = t
    yield from summarize(changes)


def summarize(changes):
    # Only gradual motion can use steps below the original noise floor.
    if sum(c.immediate for c in changes) >= 3:
        swipe = [c for c in changes if c.above_floor]
        yield swipe[0].start, swipe[-1].end
        return
    # Only sustained steps qualify for the longer comparison. Encoder
    # sharpening can briefly change a still, especially at low bitrates.
    steps = [c for c in changes if c.moving]
    if sum(c.past < 0.9 for c in steps) >= 3 and steps[-1].end - steps[0].start >= 0.4:
        yield steps[0].start, steps[-1].end
    else:
        for c in changes:
            if c.cut:
                yield c.end, c.end


if __name__ == '__main__':
    video, threshold = sys.argv[1:]
    rows = list(cues(samples(video, threshold), float(threshold)))
    for start, end in rows:
        print(f'{start:.3f}\t{end:.3f}\tscene')
    if not rows:
        # run-step merges stderr into a log appended verbatim to cues.tsv.
        print('# No visual change was detected. This does not prove nothing happened.', file=sys.stderr)
