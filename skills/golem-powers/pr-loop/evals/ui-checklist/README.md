# UI checklist eval

Does a visual reviewer who gets [the checklist](../../references/ui-review-checklist.md) report more planted UI
faults than one who gets only pr-loop § Visual proof, without more false alarms? Numbers and limits:
[results](../results/live-2026-12-24-ui-checklist.json).

- `cases.json`: the prompt, the claims to judge and the decision rule. Four made-up screens: two with five planted
  faults each, one clean, one whose design system asks for the left border on purpose.
- `screens/`: the pages. `node capture.mjs <outDir>` takes the screenshots headless and closes the browser.
- `node summarize.mjs <runsDir>` sums recorded runs. No model calls.

To run a case, from a skill-creator checkout, with the two arm texts named in `cases.json` saved as files,
and the model and effort it names:

```bash
npm run smoke:record -- --skill pr-loop --prompt "<prompt>" --out "<runsDir>/<case>-r1" \
  --baseline-skill-file main.md --skill-src checklist.md --fixture-dir "<outDir>/<case>" \
  --allowed-tools Read --baseline-allowed-tools Read --auth api-key --model "<model>" --effort "<effort>"
```

Then write the case's assertions into a `smoke-spec.json` beside the two legs as `kind: "semantic"` and run
`npm run smoke:rejudge -- <spec> --allowed-tools none --auth api-key`.
