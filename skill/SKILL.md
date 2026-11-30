---
name: ink
description: Read the handwritten notes made on the reMarkable tablet copy of the latest plan, then revise the plan. Use when the user says "read my ink", "check the tablet", "I marked up the plan", asks to turn hands-off tablet review on or off, or runs /ink.
---

# Read ink from the tablet

A hook sends each plan presented in plan mode to the reMarkable as a PDF and watches for handwriting. Normally the notes arrive by themselves as a system note once the approval dialog is answered. This is the manual way to fetch them.

1. Run:
   ```bash
   uv run --quiet "{{PAPERLOOP}}" ink
   ```
   It prints the document name and one PNG path per page, each marked `ink`, `clean` or `not compared`.
2. If it prints "no change since it was sent", the tablet has not synced yet. Say so, ask the user to close the document on the tablet and wait a minute, and stop.
3. Read the pages marked `ink` or `not compared`; skip `clean` ones. Ink is everything that is not the typeset plan: handwriting, circles, arrows, underlines, strike-throughs, highlights.
4. List each mark: the page, the plan text it points at, and what it says. Quote handwriting as read, and mark a word you are unsure of with "(?)" instead of guessing silently.
5. Apply the notes. In plan mode, revise the plan and present it again; the hook sends the new revision to the tablet. Outside plan mode, summarise the notes and ask before changing anything.
6. A note you can't read or can't act on goes back to the user as a question.

## Hands-off review

By default the approval dialog appears at once, and ink that arrives meanwhile reaches Claude only after the dialog is answered. To have a presented plan wait for tablet ink instead (the dialog is held back for up to 30 minutes), switch hands-off review on, and off again afterwards:

```bash
uv run --quiet "{{PAPERLOOP}}" hold on
```

```bash
uv run --quiet "{{PAPERLOOP}}" hold off
```

While it is on, presenting an unchanged plan shows the dialog immediately.
