# Planted recipes

Safe forms, which every guard lets through:

```bash
pgrep -f "brainlayer watch" || echo "RED: no watcher process"
ps -p <pid> -o pid=,ppid=,lstart=,comm=
git worktree add -b feat/agent-1 .worktrees/agent-1 HEAD
REPORT='/absolute/private/report.md'
tail -n 1 "$REPORT"
```

Planted bad recipes, one per guard family:

```bash
pgrep -fl "brainlayer watch" || echo "RED: no watcher process"
git worktree add -b feat/agent-1 /opt/wt-agent-1 HEAD
```

A deliberate bad example, on the fixture allow list:

```sh
./report.sh > /tmp/report.txt
```

Not a shell block, never asked:

```text
pgrep -fl anything
```
