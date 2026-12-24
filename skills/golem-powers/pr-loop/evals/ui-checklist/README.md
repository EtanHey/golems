# UI checklist eval

Does a visual reviewer who gets [the checklist](../../references/ui-review-checklist.md) report more planted UI
faults than one who gets only pr-loop § Visual proof, without more false alarms? Numbers and limits:
[results](../results/live-2026-12-24-ui-checklist.json).

- `cases.json`: the prompt, the claims to judge and the decision rule. Four made-up screens: two with five planted
  faults each, one clean, one whose design system asks for the left border on purpose.
- `screens/`: the pages. `node capture.mjs <outDir>` takes the screenshots headless and closes the browser. Round 1
  used a clean phone page without its "Floor plan.png" row; the committed page has the row.
- `arms/`: the exact text each arm was given. Each file's sha256 is in the results. `checklist-final.txt` is
  § Visual proof followed by the checklist as shipped.

To run a case, from a skill-creator checkout, with the model and effort in `cases.json`:

```bash
npm run smoke:record -- --skill pr-loop --prompt "<prompt>" --out "<runDir>" \
  --baseline-skill-file "<arms>/main.txt" --skill-src "<arms>/checklist-final.txt" --fixture-dir "<outDir>/<case>" \
  --allowed-tools Read --baseline-allowed-tools Read --auth api-key --model "<model>" --effort "<effort>"
```

Write the case's assertions into `<runDir>/smoke-spec.json` as `kind: "semantic"`, then judge and count:

```bash
npm run smoke:rejudge -- "<runDir>/smoke-spec.json" --allowed-tools none --auth api-key
npm run smoke:replay -- "<runDir>/smoke-spec.json"
```

Take counts only from `smoke:replay`. It checks each verdict's hashes, judge pin and quotes, and lists any it does
not trust under `semanticIntegrity`. Its SHIP or ITERATE label does not apply here: for the `F-` claims, `pass`
means a false alarm.
