# Publication hook baseline

Public golems baseline extracted verbatim with:

```sh
git show 6993c23d1121e563a3848443b08b87a698caac6f:scripts/ci/boundary-prepush.mjs
```

SHA-256: `99e91e0a731ea6775be9d16d24b759df7f44c292989b8748a531364009390700`. The normal installed-hook regression test always
executes this fixture on the same unsafe-workflow ref input as the current hook.
A missing fixture fails the test; no environment flag or local Git history is needed.
