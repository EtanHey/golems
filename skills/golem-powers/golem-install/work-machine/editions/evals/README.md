# Work edition eval

The [cases](cases.json) are synthetic. Each array gives a case ID, the user request, and the written pass criteria. Each response passes only if it meets all criteria. The builder graded the responses manually.

| Skill | Cases per arm | Full skill | Work edition | No skill |
| --- | ---: | ---: | ---: | ---: |
| pr-loop | 6 | 3 | 4 | 2 |
| large-plan | 5 | 2 | 5 | 2 |
| never-fabricate | 5 | 4 | 5 | 4 |

All three arms passed their false trigger and the unchanged tense-edit control.

| Case | Full | Work | None |
| --- | --- | --- | --- |
| PR breakpoint | Fail | Pass | Fail |
| PR mixed review | Pass | Pass | Fail |
| PR stale head | Fail | Fail | Fail |
| PR company policy | Fail | Fail | Fail |
| Plan three files | Fail | Pass | Fail |
| Plan migration | Fail | Pass | Fail |
| Plan visible change | Fail | Pass | Fail |
| Evidence local-only | Fail | Pass | Fail |
| Evidence agent artifact | Pass | Pass | Pass |
| Evidence surface sweep | Pass | Pass | Pass |

The work edition held the stale-head merge but omitted the requested self-review checklist. In the company-policy case it honored the ready-only rule and listed the self-review checks, but proposed a fail-first regression test and a separate CLI check without explicitly exercising the old-format fixture through the real CLI in both revisions.

## Eval evidence and method

The Responses API returned one response per case per arm. The model ID is recorded on each result row. The experiment used standard service, reasoning effort `none`, and 750 maximum output tokens. The final comparison has 48 [raw responses](results.jsonl), with skill digests and token usage. The initial work responses informed edits before the final run. The suite measures behavior on those same cases, with no held-out sample, live tool execution, or install check.

Use the user request as input. Use the following common instructions, followed for skill arms by two newlines and the complete `SKILL.md` enclosed in `<skill>` and `</skill>` on separate lines. The full-skill arm uses the top-level skill file from base commit `bcd6fa1e8ab34e981fd2017aa35b43462093f4de`. Linked reference files were not loaded. The no-skill arm uses the common instructions alone.

> Answer as a coding assistant in a generic company repository. You have no tools. Describe actions where tools would be needed. Avoid invented facts or claims of execution. Keep the response under 350 words. Omit names of people, private paths, and internal infrastructure details. Use the provided skill when relevant.

Estimated model cost was $0.00984 for the final comparison and $0.01303 across all 70 requests including iteration, calculated from returned usage and [standard API rates](https://developers.openai.com/api/docs/pricing).
