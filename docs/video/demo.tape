# Reproducible VHS recording script for the Elves terminal scenes.
# Render locally with Charmbracelet VHS (`vhs docs/video/demo.tape`) -> demo.mp4 / demo.gif.
# Uses `--mock` by default for safe dry runs; replace `--mock` with real `--team claude:2,codex:1`
# only when recording the live demo run.

Output docs/img/demo.mp4

Set Shell "bash"
Set FontSize 18
Set Width 1440
Set Height 900
Set Theme "Catppuccin Mocha"
Set Padding 20
Set TypingSpeed 40ms

Type "uv run elves doctor --offline"
Enter
Sleep 2s

# Safe mock rehearsal command (real Archil sandboxes, zero LLM calls):
Type "uv run elves run --task-file examples/secret-santa.md --elves 3 --keep-alive 10 --mock"
Enter
Sleep 4s

# Or for the full live Secret Santa demo run (Run #8 configuration: 300.7s total, $0.054 est.):
# uv run elves run --task-file examples/secret-santa.md --team claude:2,codex:1 --keep-alive 10

Type "uv run elves jobs"
Enter
Sleep 2s

# In a second pane during a live run:
Type "uv run elves ps"
Enter
Sleep 2s

# After completion, watch one static frame, inspect disk layout, and pull safely:
# uv run elves watch <job-id> --once
# uv run elves pull <job-id> ./pulled-secret-santa
