# Setting up and checking paperloop: a guide for AI agents

You are probably here because a person asked you to get paperloop working for them. This file gives the steps, what each should print, how to check your work, and where the code can be changed.

Read [README.md](README.md) first for what the loop does.

## Three things to leave to the person

1. **The pairing code.** It is a credential for their reMarkable account. Ask them to run the `--register` command themselves. Never ask them to paste the code to you.
2. **Which projects are allowed, and which Claude profiles get the hooks.** Plans from an allowed project are uploaded to reMarkable's cloud. Run `allow` only for a project the person named, and `install` only into a config folder they want it in.
3. **remarkable-mcp's delete confirmation.** The tool refuses deletes from a script. Do not switch that off. Paperloop archives instead of deleting.

## Set up

Set a variable for the checkout first. Every command below uses it.

```bash
PAPERLOOP=/absolute/path/to/paperloop
```

| Step | Command | Expect |
|---|---|---|
| 1. Tools | `uv --version` and `brew list pango` | Both succeed. If not: install uv, `brew install pango` |
| 2. Offline tests | `"$PAPERLOOP/tests/run"` | A last line ending in `passed`, with no `failed` |
| 3. Pairing (the person runs it) | `uvx remarkable-mcp --register THEIR_CODE` | `Registration complete.` and a token file at `~/.rmapi` |
| 4. Connection | `uv run "$PAPERLOOP/paperloop.py" call remarkable_status` | `"status": "connected"` and `"upload": true` |
| 5. Tablet folder | `uv run "$PAPERLOOP/paperloop.py" call remarkable_mkdir '{"folder_name": "Claude plans"}'` | `"created": true`. Run it once per tablet, not per computer: a second run makes a second folder with the same name |
| 6. Hooks and skill | `uv run "$PAPERLOOP/paperloop.py" install` | Hooks added (the line names the settings file it wrote), `/ink` skill written, then either `no project is allowed yet` or the list of projects already allowed |
| 7. Allow a project | `uv run "$PAPERLOOP/paperloop.py" allow /path/to/project` | `plans presented in … are now sent to the tablet` |

Step 6 installs into one Claude Code config folder: `$CLAUDE_CONFIG_DIR` if that is set in the shell you run it from, otherwise `~/.claude`. A person who keeps one config folder per account needs one `install` per folder, each run with that folder in `CLAUDE_CONFIG_DIR`. The desktop app reads `~/.claude`. Step 3 is per computer user and is never repeated for a Claude account.

If step 2 fails only in the two page tests with a pango error, step 1 was skipped. If step 3 prints `HTTP 400`, the code expired or was already used: codes are single-use.

## Check it without a person

These checks send simulated hook events. Two details matter:

- `env -u CLAUDE_PROJECT_DIR`: inside a Claude Code session that variable overrides the folder named in the event.
- `printf`, not `echo`: zsh's `echo` turns `\n` into a real line break, which makes the JSON invalid. The hook then logs a `JSONDecodeError` and exits 0.

**A project that is not allowed sends nothing.**

```bash
printf '%s\n' '{"cwd": "/not/an/allowed/folder", "tool_input": {"plan": "# Hook test\n\nBody.\n"}}' | env -u CLAUDE_PROJECT_DIR uv run --quiet "$PAPERLOOP/paperloop.py" hook; echo "exit=$?"
```

Expect `exit=0`, and the last line of `$PAPERLOOP/hook.log` reads `skipped: /not/an/allowed/folder is not listed in projects.txt`.

**An allowed project uploads, watches, and gives up cleanly.** This puts one test document on the tablet, so tell the person. It takes about 90 seconds.

```bash
uv run "$PAPERLOOP/paperloop.py" allow "$PAPERLOOP"
```

```bash
printf '{"cwd": "%s", "tool_input": {"planFilePath": "%s/examples/sample-plan.md"}}\n' "$PAPERLOOP" "$PAPERLOOP" | env -u CLAUDE_PROJECT_DIR PAPERLOOP_WAIT_SECONDS=60 uv run --quiet "$PAPERLOOP/paperloop.py" hook; echo "exit=$?"
```

Expect `exit=0` and two new lines in `hook.log`:

```text
sent to the tablet as /Claude plans/Retry and backoff for the thumbnail worker r1
gave up on /Claude plans/Retry and backoff for the thumbnail worker r1: no ink after 1 min
```

**Clean pages compare as clean.**

```bash
cd "$PAPERLOOP" && uv run --quiet paperloop.py ink
```

Expect "no change since it was sent" and every page marked `(clean)`. A page marked `(ink)` here means page rendering is not repeatable on this machine, and ink detection will give false alarms.

**Sending the same plan twice uploads once.** Run the upload command again. Expect one new log line starting `unchanged, already on the tablet as`.

## Check it with the person

1. Run the watcher. It waits up to 30 minutes.

   ```bash
   cd "$PAPERLOOP" && uv run --quiet paperloop.py watch
   ```

2. Ask the person to open the test document on the tablet, write on it, and close it.
3. Within about two minutes of the sync, the command prints the path of each page that has ink and exits. Read those PNGs and tell the person what you read. That confirms the whole return path.
4. Then have them try a real plan in an allowed project. After the plan is presented, `hook.log` gains a `sent to the tablet as …` line within about 15 seconds.

Afterwards, delete the checkout's own line from `projects.txt` unless the person wants it there.

## Using the loop from an agent that has no hooks

The hooks are a convenience for Claude Code. Any agent that can run a shell command and read an image can do the loop by hand:

1. Write the plan to a Markdown file whose first line is a `# Heading`.
2. `uv run "$PAPERLOOP/paperloop.py" send plan.md` uploads it and prints the document name.
3. `uv run "$PAPERLOOP/paperloop.py" watch` blocks until ink arrives, then prints one PNG path per inked page. It prints only the `watching …` line if it gave up.
4. Read the PNGs, revise the plan, and send it again. A changed plan becomes the next revision.

`send` is a deliberate act, so it does not consult `projects.txt`. Run both commands from the same folder: the latest plan is tracked per folder.

## How the code is laid out

| File | What it holds |
|---|---|
| `paperloop.py` | Everything: typesetting, cloud calls, state, the watcher, the three hooks, the commands |
| `tablet.css` | Page size, margins and type. Change the `@page` size here for another tablet |
| `skill/SKILL.md` | The `/ink` skill. `install` fills in the script's path |
| `tests/test_paperloop.py` | Offline tests |
| `examples/sample-plan.md` | A made-up plan for testing |

Files the script writes beside itself, all ignored by git: `state.json` (the latest plan per project, with a hash of each clean page), `approvals.tsv`, `projects.txt`, `hold`, `hook.log`, and `ink/` (page images, which contain the person's handwriting).

Settings you can change without editing code:

| Setting | Where | Default |
|---|---|---|
| How long to wait for ink | `PAPERLOOP_WAIT_SECONDS` environment variable | 1800 |
| Poll interval and settle time | `POLL_SECONDS`, `QUIET_POLLS` in `paperloop.py` | 20 s, 2 polls |
| Tablet folder | `TABLET_FOLDER` in `paperloop.py` | `/Claude plans` |

## Rules the code keeps, and that a change must keep

- **A hook never blocks plan approval by failing.** `hook()` and `approved()` catch everything, log it, and exit 0.
- **Nothing is sent from a project that is not listed.** The check runs before the plan text is read.
- **Nothing is deleted.** Old revisions are moved.
- **Sending is idempotent.** A plan with the same text as the last one sent is not uploaded again and not watched again.
- **Ink means a changed page.** Never treat a changed cloud timestamp alone as ink: opening the document changes it.
- **Exactly one of the two `PreToolUse` entries acts.** Each compares its own mode with the `hold` flag and exits at once if they differ.

## Things that were tried and do not work

- **Waking Claude while a dialog is open.** An `asyncRewake` hook's exit-2 wake is queued until the dialog is answered. Tested on a question dialog: the wake fired 4 seconds in and arrived after the answer, 2.5 minutes later.
- **Deleting through remarkable-mcp from a script.** It replies with an `_error` of type `confirmation_unavailable`. Note that the tool reports this inside a normal reply, not as a tool error: `tool_error()` handles both.
- **Uploading and reading in one server session.** A session that just created a document or folder may not list it yet. The code opens a second session for the read.
- **Keying state by the session's working directory.** It moves when the agent runs `cd`. The hooks use `CLAUDE_PROJECT_DIR`.
- **Approval ordering.** A person can approve a plan before its upload finishes. The watcher therefore compares approval time with the moment the plan was presented, not the moment it was sent.

## When something is wrong

| Symptom | Likely cause | What to do |
|---|---|---|
| Nothing arrives on the tablet | Project not allowed, or the hook never ran | Read the end of `hook.log`. No new line at all means the hooks are not installed in this Claude Code profile |
| `cannot load library 'libpango…'` in `hook.log` | pango missing | `brew install pango` |
| `ink` says "no change since it was sent" | The tablet has not synced | Ask the person to close the document and wait a minute on Wi-Fi |
| Two documents with the same name on the tablet | `state.json` was removed, so revision numbers restarted | Harmless. Archive the older one by hand |
| It works in one Claude profile but not another | The hooks are in a different config folder | Run `install` again with that profile's `CLAUDE_CONFIG_DIR` set |
| The plan dialog does not appear | Hands-off review is on | `uv run "$PAPERLOOP/paperloop.py" hold off` |
| Registration fails with `HTTP 400` | The one-time code was used or expired | The person gets a new code |
