---
name: audio-dashboard
description: "Moved: narrated audio dashboards are built by the audio-dashboard plugin. Invoke audio-dashboard:adash instead."
---

# Audio Dashboard (moved)

This skill moved to the audio-dashboard plugin (skill `adash`, repo
[EtanHey/audio-dashboard](https://github.com/EtanHey/audio-dashboard)). Invoke
`audio-dashboard:adash`; nothing in this folder builds, narrates or publishes a
dashboard any more.

Install (from the audio-dashboard README; private repo access required). In Claude Code:

```text
/plugin marketplace add EtanHey/audio-dashboard
/plugin install audio-dashboard@audio-dashboard
```

In a terminal for Codex:

```sh
codex plugin marketplace add EtanHey/audio-dashboard
codex plugin add audio-dashboard@audio-dashboard
```

The audio-dashboard README lists the local-checkout, Gemini, Antigravity and Cursor installs.
