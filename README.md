# paperloop

Review Claude Code plans by hand on a reMarkable tablet.

Claude presents a plan. About ten seconds later it is on your tablet as a PDF. You circle things and write in the margin. Claude reads your handwriting and revises the plan.

![How paperloop works: a Claude Code session hands a plan to paperloop, which sends a PDF through the reMarkable cloud to the tablet; ink comes back the same way and Claude gets images of the pages with ink.](docs/architecture.svg)

There is no server, no OCR service and no extra model API. It is one script on your laptop, and Claude reads the page images itself.

> **Status:** built and tested on one setup on 2026-11-30 (reMarkable Paper Pro, macOS on Apple Silicon, Claude Code 2.1.332). It works there. See [Status and limits](#status-and-limits) for what has and has not been checked.

## What a plan looks like on the tablet

<img src="docs/sample-page.png" alt="A plan typeset for the tablet: text in the left two thirds, an empty margin on the right for handwriting, the document name and page number in the footer." width="380">

Each plan is typeset at the Paper Pro's exact screen size, so nothing is scaled. The right-hand third of the page is left empty for your notes.

## What you need

- A reMarkable tablet with cloud sync on. In practice that means a Connect subscription.
- macOS with [Homebrew](https://brew.sh). Linux should work but is untested.
- [uv](https://docs.astral.sh/uv/), which runs the script and fetches its Python packages.
- Claude Code with hook support for `asyncRewake` (2.1.332 was used here).

## Set up

1. Get the code and the one system library it needs.

   ```bash
   git clone https://github.com/edifice1989/paperloop.git
   ```

   ```bash
   brew install pango
   ```

2. Pair with your reMarkable account. Open `https://my.remarkable.com/device/desktop/connect`, copy the one-time code, and run this with your code in place of `abcdwxyz`:

   ```bash
   uvx remarkable-mcp --register abcdwxyz
   ```

   Do this step yourself. The code is a credential: don't paste it into a chat.

3. Create the tablet folder that plans go into.

   ```bash
   uv run paperloop/paperloop.py call remarkable_mkdir '{"folder_name": "Claude plans"}'
   ```

4. Add the hooks and the `/ink` skill to Claude Code.

   ```bash
   uv run paperloop/paperloop.py install
   ```

   If you keep a separate Claude Code config folder per account, read [Other Claude accounts, profiles and machines](#other-claude-accounts-profiles-and-machines) first.

5. Allow a project. Run this inside each project whose plans may go to the tablet. Nothing is sent from a project you have not allowed.

   ```bash
   uv run /path/to/paperloop/paperloop.py allow
   ```

To undo step 4, run the same command with `uninstall`. It removes only paperloop's entries and leaves your other hooks alone.

## Use it in a Claude Code session

### The normal loop

1. **Plan as usual.** Put the session in plan mode and ask for a plan. When Claude presents it, the plan also goes to the tablet, into "Claude plans". The document is named after the plan's first heading, with `r1`, `r2`, … for each revision.
2. **Write on it.** Circle a paragraph, strike a line through, underline, write in the margin. Ask questions if you like: "what is this?" works.
3. **Close the document** on the tablet. That is the "I'm done" signal: it makes the tablet sync.
4. **Answer the dialog on the laptop with "keep planning".** Your notes are handed to Claude as soon as the dialog is answered, and Claude revises the plan. If nothing happens, type `/ink`.
5. **Approve on the laptop** when the plan is right. Earlier revisions move to "Claude plans/Archive".

### Hands-off review

In the normal loop you still click once on the laptop per round. Hands-off review removes that click.

Say "turn hands-off tablet review on" in the session. From then on a presented plan shows no dialog. It waits for your ink, up to 30 minutes, and Claude revises as soon as the ink arrives. You can go several rounds from the tablet alone.

When the plan is right, write "ok" on it. Claude presents it again unchanged, and an unchanged plan shows the approval dialog at once. Approval always stays on the laptop.

Say "turn hands-off tablet review off" when you are done. While it is on, you cannot approve a new plan at the laptop until the wait ends.

### Commands

Run these as `uv run /path/to/paperloop/paperloop.py <command>`.

| Command | What it does |
|---|---|
| `install`, `uninstall` | Add or remove the hooks and the `/ink` skill in Claude Code's config folder |
| `allow [FOLDER]` | Let plans from this project folder go to the tablet |
| `hold on`, `hold off` | Switch hands-off review |
| `ink` | Save the latest plan's pages as images, marked `ink` or `clean` |
| `watch` | Wait for ink on the latest plan, then print the pages that have ink |
| `send PLAN.md` | Send any Markdown file by hand |
| `call TOOL [JSON]` | Call a remarkable-mcp tool directly |

To stop sending from a project, delete its line from `projects.txt`.

## Other Claude accounts, profiles and machines

Paperloop has three parts, and each is tied to something different.

| Part | Where it lives | Tied to |
|---|---|---|
| Tablet pairing | `~/.rmapi` | Your user on this computer. Every Claude account here shares it |
| Hooks and `/ink` | Claude Code's config folder | That one config folder |
| Allowed projects and revision history | The paperloop folder | Everything on this computer |

What that means in practice:

- **You switch Claude accounts by logging out and in.** Nothing to do. The pairing and the hooks stay as they are.
- **You keep one config folder per account** and select it with `CLAUDE_CONFIG_DIR`. Run `install` once for each folder that should have the loop, with that folder selected:

  ```bash
  CLAUDE_CONFIG_DIR=~/.claude-work uv run paperloop/paperloop.py install
  ```

  A profile you skip has no hooks and sends nothing, which suits a profile for confidential work. Without the variable, `install` uses `~/.claude`, which is also what the desktop app reads.
- **You add a second computer for the same tablet.** Clone, `install` and `allow` there, and pair once on that computer with a new one-time code. That adds a second pairing and the first keeps working. Skip step 3: the folder already exists, and creating it again makes a duplicate. Revisions are counted per computer, so both can produce an `r1` of a plan with the same title.
- **Someone else uses it with their own tablet.** They pair with their own reMarkable account. Nothing is shared.
- **Cloud sessions** (Claude Code on the web) are not supported. They do not run your local hooks and do not have the pairing.

You never need to register again because of a Claude account change. Register again only on a new computer or a new user account on it.

## How it works

```mermaid
sequenceDiagram
    autonumber
    participant C as Claude Code
    participant P as paperloop
    participant R as reMarkable cloud
    participant T as Tablet
    C->>P: plan presented (hook fires)
    P->>R: upload PDF, keep a clean copy of each page
    R->>T: sync
    Note over T: you write, then close the document
    T->>R: sync ink
    P->>R: poll until the document changes and settles
    P->>P: compare pages with the clean copies
    P->>C: images of the pages that have ink
    Note over C: Claude reads the notes and revises the plan
```

`install` adds three hook entries on `ExitPlanMode`, the tool Claude calls to present a plan.

| Entry | Kind | Job |
|---|---|---|
| `hook` | background, wakes Claude | Sends the plan, watches for ink, wakes Claude with the page images |
| `hook --hold` | blocking | Only acts in hands-off review: holds the dialog, then answers "revise" with the page images |
| `approved` | background, after approval | Stops the watcher and archives earlier revisions |

Three things learned while building it shaped the design.

- **A background hook cannot interrupt an open dialog.** Its wake is delivered only after the dialog is answered. That is why hands-off review exists as a separate, blocking entry.
- **Opening a document on the tablet changes its cloud timestamp.** A changed timestamp is not ink. Paperloop keeps a hash of every clean page at send time and treats only a page whose render changed as inked.
- **The tablet tool refuses scripted deletes.** remarkable-mcp wants its own confirmation prompt for a delete. Paperloop never deletes: it moves old revisions to an Archive folder.

## Privacy and safety

- **Your plans leave your machine.** An allowed project's plans are uploaded to reMarkable's cloud. Keep work that must stay private off the list.
- **The allowlist is the only gate.** A project that is not in `projects.txt` sends nothing, and the hook log records the skip.
- **It is built on an unofficial API.** [remarkable-mcp](https://github.com/sammorrowdrums/remarkable-mcp) is a community tool, and pairing gives it read and write access to your whole reMarkable library. The token lives in `~/.rmapi`.
- **Approval never depends on the tablet.** Any failure in a hook exits quietly and the normal dialog appears. Errors go to `hook.log`.
- **Nothing is deleted.** Not on the tablet and not on your laptop.

## Status and limits

Checked on the one setup above:

| Check | Result |
|---|---|
| Presented plan reaches the tablet | Yes, about 10 seconds, on three real plans |
| Handwriting read back correctly | Yes: circles and margin notes in black and green pen, on three documents |
| Hands-off review, end to end | Yes, once: ink came back unprompted, then approval on the laptop |
| Pages with ink found, clean pages skipped | Yes, with the `watch` command |
| Approval stops the watcher | Yes, within 20 seconds (simulated approval) |
| Project not on the list sends nothing | Yes (simulated event) |
| Earlier revision archived | Yes, on real documents |

Not checked yet:

- The background entry delivering real ink after a real plan dialog is answered. Both halves work separately: the wake arrives within seconds once a dialog is answered, and the watcher finds ink.
- Highlighter, other pen types and colours, and typed text.
- Whether ink lands in exactly the right place. It looked right on three documents and was never measured.
- Other reMarkable models. The page size in `tablet.css` is the Paper Pro's.
- Linux, Windows and Intel Macs.
- Plans longer than three pages.
- A live plan in a session that uses `CLAUDE_CONFIG_DIR`. The installer is tested for it; a real session under a profile folder is not.

Known limits:

- Ink is picked up one to two minutes after you close the document: the tablet has to sync, then the document must stay unchanged for 40 seconds.
- One plan is watched per project at a time.
- Every plan dialog, in every project, is delayed by about 0.6 seconds while the blocking entry checks whether it should act.
- reMarkable can change its cloud API at any time, which would break remarkable-mcp and therefore this.

## For AI agents

If a person asked you to set this up for them, read [AGENTS.md](AGENTS.md). It has the exact steps, the expected output of each, the checks you can run without a tablet, and the two things you must leave to the person: the pairing code and the choice of projects.

Agents other than Claude Code can use the loop without hooks: `send` a Markdown file, run `watch`, and read the PNG paths it prints.

## Tests

```bash
./tests/run
```

37 offline tests, no tablet or account needed. They cover the page size, the allowlist, the hook contract with Claude Code, the ink-detection logic, and install and uninstall, including per-account config folders.

## Credits and license

Built on [remarkable-mcp](https://github.com/sammorrowdrums/remarkable-mcp). Not affiliated with reMarkable or Anthropic.

MIT license, see [LICENSE](LICENSE).
