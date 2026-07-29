---
name: Bug report
about: Something in AEGIS does not work the way it should
title: ""
labels: bug
assignees: ""
---

<!--
STOP if this is a security or privacy vulnerability — do not file it here.
See SECURITY.md and use GitHub's private vulnerability reporting instead.

And please: scrub screenshots and logs. AEGIS handles faces, clips and floor
plans of a real home. Do not paste anything you would not put on a billboard.
-->

## What happened

<!-- What you saw. -->

## What you expected

<!-- What should have happened instead. -->

## Steps to reproduce

1.
2.
3.

## Environment

- AEGIS version / commit:
- OS and version:
- Python version (`.venv/bin/python -V`):
- Node version (`node -v`):
- Mode: `./run.sh mock` / `./run.sh` (live) / MCP only
- Vision backend: mock / lite (MediaPipe + InsightFace)
- WiFi sensing hardware attached: yes / no / simulated (`sensor_test_mode`)

## Logs

<!--
Relevant backend output or browser console errors. Redact SSIDs, tokens,
IP addresses and anything identifying.
-->

```
```

## Does it reproduce in mock mode?

<!--
`./run.sh mock` needs no camera and no hardware. If the bug reproduces there it
is much faster to fix, so please check.
-->

- [ ] Yes, reproduces in mock mode
- [ ] No, live mode only
- [ ] Have not tried

## Anything else

<!-- Workarounds you found, when it started, what you already ruled out. -->
