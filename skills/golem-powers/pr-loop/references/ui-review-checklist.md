# UI review checklist

The visual reviewer answers all ten on every visual PR and puts the filled-in table in the review.

- **Answer** each item `yes`, `no` or `does not apply`, and name the screenshot or recording you judged. `yes` means
  the screen is fine. Judge what the artifacts show. If none shows it, answer `does not apply` and note what is
  missing; that alone is not a finding. Proof that [Visual proof](../SKILL.md#visual-proof) requires stays BLOCKING when
  it is missing. Never guess from the code.
- **A `no` is a finding.** Label it BLOCKING or NON-BLOCKING by [the usual rule](review-loop.md#classify-each-review-comment).
- **The product's own design system wins.** If it asks for something else on purpose, answer `does not apply` and name
  the file and rule. That is not a finding. A habit seen in other screens is not a design system rule.
- The list is a floor. Still report other faults you see.

| # | Question | What to look at |
|---|---|---|
| 1 | Are list items free of a coloured left border? | The left edge of rows, cards and callouts. Alignment and spacing should do the grouping. |
| 2 | Do modals and form fields manage without an explanatory paragraph? | The text under modal titles and fields. Expect short labels and one clear main button. |
| 3 | Does every modal open from a page, never from another modal? | Any capture with two stacked panels or two dimmed layers. The second choice belongs in a dropdown or popover in place. |
| 4 | Are titles and labels the standard words? | Headings, navigation and tabs: "Files", "Storage", "Backups", not a slogan or a clever name. |
| 5 | Does everything on the screen serve the task? | Stat blocks above the content, and details that repeat the same value on every row. |
| 6 | Are badges kept for exceptions? | The status column. A normal state ("Active", "Healthy") is plain text; only what needs attention gets a badge. |
| 7 | Does the layout stay still while it loads? | The loading and loaded captures side by side, or the recording. Images and media have their space reserved. |
| 8 | Does a row that opens something look like one link? | A chevron at the end, not a small boxed "View" button. A still cannot show whether the whole row clicks: judge that from a recording if there is one, otherwise leave it to a browser test. A missing recording of it is not a finding by itself. |
| 9 | Does mobile look native? | The 390 px capture: full-width content and the main action in a bottom bar, not a floating web-form card. Judge whether the bar is sticky only when a scrolled capture or a recording shows it. |
| 10 | Does the loading placeholder have the shape of the real content? | The loading capture: the same rows, columns and image boxes as the loaded one, not a lone spinner or a grey slab. |

Copy into the review:

```markdown
| # | Answer | Artifact | Note (finding and label, or the design system rule) |
|---|---|---|---|
| 1 | yes / no / does not apply | desktop-after.png | |
```

## Could be a test

Not built. How a browser test would catch each:

- **Layout shift (7):** hold the image responses, record the box of a row below them, release them, and assert the box did not move.
- **Nested modals (3):** after each click inside a dialog, assert at most one visible `[role="dialog"]` or open `<dialog>`.
- **Row not fully clickable (8):** click the row's empty middle, away from any text or button, and assert it opens the item.

Source: the ten points are our own wording of a [public video by @gkurttech](https://x.com/gkurttech/status/2136014514784989589).
A bot took them down; nobody has checked them against the video.
