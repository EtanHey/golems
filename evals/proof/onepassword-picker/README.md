# 1Password picker window

Pictures and a recording of the real debug build at b77af4ca7 with a made-up `op`, made-up items and a plain backdrop.

- `desktop-*`: the picking step. The base (eb4c1acaf) has no picker, so "before" is the empty backdrop.
- `390-*`: the middle 390 px of the same pictures. The window is always 600 points wide and has no narrow layout.
- `states.png`: waiting, error and finished in light; waiting, picking and finished in dark.
- `flow.gif`: waiting, picking three items, the fetch, and the Replace answer, typed by the test keys.

The diffs were made with ImageMagick: 0% marks every changed pixel, 5% ignores smaller changes.
