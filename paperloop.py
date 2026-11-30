# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=2", "markdown-it-py>=3", "weasyprint>=62"]
# ///
"""Send Claude Code plans to a reMarkable tablet and bring the handwriting back.

  uv run paperloop.py install          add the hooks and the /ink skill to Claude Code (uninstall removes them)
  uv run paperloop.py allow [FOLDER]   send plans from this project folder (default: the current one)
  uv run paperloop.py hook [--hold]    PreToolUse hook for ExitPlanMode (hook JSON on stdin)
  uv run paperloop.py approved         PostToolUse hook for ExitPlanMode: stop watching that plan
  uv run paperloop.py hold on|off      hands-off review: hold the approval dialog until ink arrives
  uv run paperloop.py send PLAN.md     send a Markdown file by hand
  uv run paperloop.py ink [DOCUMENT]   save the pages of the latest plan, with ink, as PNGs
  uv run paperloop.py watch            wait for ink on the latest plan, then print the inked pages
  uv run paperloop.py call TOOL [JSON] call any remarkable-mcp tool

Everything goes through remarkable-mcp's tools, over the reMarkable cloud.
"""
import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from markdown_it import MarkdownIt
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "state.json"
APPROVALS_FILE = HERE / "approvals.tsv"
PROJECTS_FILE = HERE / "projects.txt"
HOLD_FLAG = HERE / "hold"
INK_DIR = HERE / "ink"
HOOK_LOG = HERE / "hook.log"
TABLET_FOLDER = "/Claude plans"
ARCHIVE_FOLDER = f"{TABLET_FOLDER}/Archive"
POLL_SECONDS = 20
QUIET_POLLS = 2  # ink counts as finished once the cloud copy is unchanged for this many polls
WAIT_SECONDS = int(os.environ.get("PAPERLOOP_WAIT_SECONDS", 30 * 60))
# `uv run` exports UV, so the server starts from the same uv even under a hook's minimal PATH.
SERVER = StdioServerParameters(command=os.environ.get("UV", "uv"), args=["tool", "run", "remarkable-mcp"])


@asynccontextmanager
async def tablet():
    with open(os.devnull, "w") as quiet:  # the server logs its startup to stderr
        async with stdio_client(SERVER, errlog=quiet) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


def text_of(result) -> str:
    return "\n".join(item.text for item in result.content if item.type == "text")


def image_of(result) -> bytes | None:
    """Rendered pages come back as embedded resources, not as image content."""
    for item in result.content:
        blob = getattr(getattr(item, "resource", None), "blob", None)
        if blob:
            return base64.b64decode(blob)
    return None


def tool_error(result) -> str | None:
    """remarkable-mcp reports most failures as an `_error` object in a normal reply."""
    if result.is_error:
        return text_of(result)
    try:
        reply = json.loads(text_of(result))
    except ValueError:
        return None
    if not isinstance(reply, dict) or "_error" not in reply:
        return None
    error = reply["_error"]
    return error.get("message", str(error)) if isinstance(error, dict) else str(error)


async def call(session, tool: str, **arguments):
    result = await session.call_tool(tool, arguments)
    error = tool_error(result)
    if error:
        raise RuntimeError(f"{tool} failed: {error}")
    return result


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def log(message: str) -> None:
    with HOOK_LOG.open("a") as handle:
        handle.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")


# --- typesetting ---

def typeset(markdown: str, label: str, pdf: Path) -> None:
    """Typeset Markdown as a PDF the size of the Paper Pro screen (layout in tablet.css)."""
    body = MarkdownIt("commonmark").enable(["table", "strikethrough"]).render(markdown)
    quoted = label.replace("\\", "\\\\").replace('"', '\\"')
    html = (
        '<!doctype html><meta charset="utf-8">'
        f'<link rel="stylesheet" href="{(HERE / "tablet.css").as_uri()}">'
        f'<style>@page {{ @bottom-left {{ content: "{quoted}" }} }}</style>{body}'
    )
    # macOS: WeasyPrint needs Homebrew's pango, which is not on the default loader path. dyld reads
    # this variable only at process start, so WeasyPrint runs as a child process. Harmless elsewhere.
    env = {**os.environ, "DYLD_FALLBACK_LIBRARY_PATH": "/opt/homebrew/lib:/usr/local/lib"}
    subprocess.run(
        [sys.executable, "-m", "weasyprint", "-", str(pdf)],
        input=html.encode(), env=env, check=True, capture_output=True,
    )


def plan_title(markdown: str, fallback: str) -> str:
    heading = re.search(r"^#\s+(.+)$", markdown, re.MULTILINE)
    # Underscores stay: in a plan heading they are part of an identifier far more often than emphasis.
    title = re.sub(r"[`*]", "", heading.group(1)) if heading else fallback
    return re.sub(r"[/\\:]+", "-", title).strip()[:70]


# --- reading the cloud copy ---

async def cloud_modified(session, document: str) -> str | None:
    listing = json.loads(text_of(await call(session, "remarkable_browse", path=str(Path(document).parent))))
    return next((d["modified"] for d in listing.get("documents", []) if d["name"] == Path(document).name), None)


async def page_images(session, document: str) -> list[bytes]:
    images: list[bytes] = []
    total = 1
    while len(images) < total:
        result = await call(session, "remarkable_image", document=document, page=len(images) + 1)
        image = image_of(result)
        if not image:
            raise RuntimeError(f"no image for page {len(images) + 1}: {text_of(result)}")
        total = int(re.search(r"Page \d+/(\d+)", text_of(result)).group(1))
        images.append(image)
    return images


async def clean_baseline(document: str) -> dict:
    """What the cloud copy looks like with no ink. A page whose render later differs has ink on it.

    Uses its own server session: one that just uploaded may not list the new document yet.
    """
    async with tablet() as session:
        return {
            "cloud_modified": await cloud_modified(session, document),
            "page_sha256": [digest(image) for image in await page_images(session, document)],
        }


def ink_folder(document: str) -> Path:
    folder = INK_DIR / re.sub(r"[^\w.-]+", "_", Path(document).name)
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.glob("page-*.png"):
        stale.unlink()
    return folder


async def save_pages(entry: dict, only_inked: bool) -> list[tuple[Path, bool]]:
    """Save page renders as PNGs; returns (path, has ink) per saved page."""
    folder = ink_folder(entry["document"])
    async with tablet() as session:
        images = await page_images(session, entry["document"])
    clean = entry.get("page_sha256", [])
    saved = []
    for number, image in enumerate(images, start=1):
        inked = number > len(clean) or digest(image) != clean[number - 1]
        if only_inked and not inked:
            continue
        path = folder / f"page-{number}.png"
        path.write_bytes(image)
        saved.append((path, inked))
    return saved


# --- state ---

def load_state() -> dict:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}


def save_entry(project: str, entry: dict) -> None:
    STATE_FILE.write_text(json.dumps({**load_state(), project: entry}, indent=2))


def latest_plan(cwd: Path) -> tuple[str, dict] | None:
    """The plan sent from this folder or a parent of it, else the most recent one overall."""
    state = load_state()
    for folder in (cwd, *cwd.parents):
        if str(folder) in state:
            return str(folder), state[str(folder)]
    return max(state.items(), key=lambda item: item[1]["sent_at"], default=None)


def listed_projects() -> list[str]:
    if not PROJECTS_FILE.exists():
        return []
    return [line.strip() for line in PROJECTS_FILE.read_text().splitlines() if line.strip()]


def allowed(project: str) -> bool:
    """Plans leave this machine only from projects listed in projects.txt: a folder, or anything inside it."""
    return any(
        Path(project) == Path(folder) or Path(folder) in Path(project).parents for folder in listed_projects()
    )


def approved_since(project: str, moment: str) -> bool:
    if not APPROVALS_FILE.exists():
        return False
    approvals = (line.split("\t") for line in APPROVALS_FILE.read_text().splitlines())
    return any(where == project and when >= moment for when, where in approvals)


# --- sending ---

async def send(markdown: str, project: str, fallback_title: str) -> tuple[str, dict | None]:
    """Upload a plan as the next revision for this project. An identical resend returns no entry."""
    presented_at = now()
    last = load_state().get(project, {})
    plan_sha = digest(markdown.encode())
    if last.get("sha256") == plan_sha:
        return f"unchanged, already on the tablet as {last['document']}", None

    title = plan_title(markdown, fallback_title)
    revision = last["revision"] + 1 if last.get("title") == title else 1
    name = f"{title} r{revision}"
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / "plan.pdf"
        typeset(markdown, f"{name} · {datetime.now():%Y-%m-%d %H:%M}", pdf)
        async with tablet() as session:
            reply = json.loads(text_of(await call(
                session, "remarkable_upload",
                file_path=str(pdf), parent_folder=TABLET_FOLDER, document_name=name,
            )))
    if not reply.get("uploaded"):
        raise RuntimeError(f"upload refused: {reply}")

    entry = {
        "title": title, "revision": revision, "document": f"{TABLET_FOLDER}/{name}", "sha256": plan_sha,
        # Taken before the upload: a fast approval can land before the upload finishes.
        "presented_at": presented_at, "sent_at": now(),
        **await clean_baseline(f"{TABLET_FOLDER}/{name}"),
    }
    save_entry(project, entry)
    return f"sent to the tablet as {entry['document']}", entry


# --- waiting for ink ---

def still_wanted(project: str, entry: dict) -> bool:
    """False once a newer revision replaced this plan or the plan was approved."""
    if load_state().get(project, {}).get("sha256") != entry["sha256"]:
        log(f"stopped watching {entry['document']}: a newer plan replaced it")
        return False
    if approved_since(project, entry.get("presented_at", entry["sent_at"])):
        log(f"stopped watching {entry['document']}: the plan was approved")
        return False
    return True


async def modified_now(document: str) -> str | None:
    async with tablet() as session:
        return await cloud_modified(session, document)


async def watch(project: str, entry: dict) -> list[Path]:
    """Wait until ink arrives and settles; returns the inked pages, or nothing if it gave up."""
    settled = entry["cloud_modified"]  # the last cloud state already checked for ink
    seen, quiet = settled, 0
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        await asyncio.sleep(POLL_SECONDS)
        if not still_wanted(project, entry):
            return []
        try:
            current = await modified_now(entry["document"])
        except Exception as error:  # one failed poll must not end a 30-minute wait
            log(f"poll failed, retrying: {error}")
            continue
        quiet = quiet + 1 if current == seen else 0
        seen = current
        if seen == settled or quiet < QUIET_POLLS:
            continue
        pages = [path for path, _ in await save_pages(entry, only_inked=True)]
        if pages:
            return pages
        settled = seen  # opening the document also changes the cloud copy
    log(f"gave up on {entry['document']}: no ink after {WAIT_SECONDS // 60} min")
    return []


def ink_note(entry: dict, pages: list[Path], hold: bool) -> str:
    listed = "\n".join(str(page) for page in pages)
    ending = (
        "The approval dialog was held back for this review. If the notes ask for no change, "
        "present the plan again unchanged: that shows the approval dialog on the laptop."
        if hold else
        "If the plan was already approved, apply the notes that still make sense and say what you changed."
    )
    return (
        f"Handwritten notes arrived from the tablet on the plan \"{entry['title']}\" (r{entry['revision']}).\n"
        f"Read these page images; ink is everything that is not the typeset plan:\n{listed}\n"
        "List each note with the plan text it points at, marking any word you cannot read with (?). "
        "Then revise the plan and present it again with ExitPlanMode. " + ending
    )


# --- hooks ---

def plan_from_hook(tool_input: dict) -> str | None:
    if tool_input.get("plan"):
        return tool_input["plan"]
    path = tool_input.get("planFilePath")
    return Path(path).read_text() if path and Path(path).exists() else None


def hook_project(event: dict) -> str:
    # The session's cwd moves with `cd`; the project root does not.
    return os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd()


def hook(hold: bool) -> int:
    """Send the presented plan, wait for ink, hand it to Claude.

    Two entries run this per presentation: a background one that wakes Claude (exit 2),
    and a blocking one (--hold) that answers the tool call itself. Only the one matching
    the current mode acts. Any failure exits 0: approving a plan must not depend on the tablet.
    """
    try:
        event = json.load(sys.stdin)
        if hold != HOLD_FLAG.exists():
            return 0
        project = hook_project(event)
        if not allowed(project):
            log(f"skipped: {project} is not listed in projects.txt")
            return 0
        tool_input = event.get("tool_input") or {}
        plan = plan_from_hook(tool_input)
        if not plan:
            log(f"no plan text in hook input; keys: {sorted(event)} / {sorted(tool_input)}")
            return 0
        message, entry = asyncio.run(send(plan, project, Path(tool_input.get("planFilePath") or "plan").stem))
        log(message)
        if not entry:
            return 0
        pages = asyncio.run(watch(project, entry))
        if not pages:
            return 0
        log(f"ink on {len(pages)} page(s) of {entry['document']}: handed to Claude")
        note = ink_note(entry, pages, hold)
        if hold:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": note,
            }}))
            return 0
        print(note, file=sys.stderr)
        return 2
    except Exception:
        log(traceback.format_exc())
        return 0


def folder_names(listing: dict) -> set[str]:
    return {folder if isinstance(folder, str) else folder.get("name") for folder in listing.get("folders", [])}


async def archive_earlier(entry: dict) -> str:
    """Move a plan's earlier revisions into the archive folder. Nothing is deleted."""
    earlier = {f"{entry['title']} r{number}" for number in range(1, entry["revision"])}
    async with tablet() as session:
        listing = json.loads(text_of(await call(session, "remarkable_browse", path=TABLET_FOLDER)))
        if "Archive" not in folder_names(listing):
            await call(session, "remarkable_mkdir", folder_name="Archive", parent=TABLET_FOLDER)
    names = [d["name"] for d in listing.get("documents", []) if d["name"] in earlier]
    # A second session: the one that created the folder may not list it yet.
    async with tablet() as session:
        for name in names:
            await call(session, "remarkable_move", document=f"{TABLET_FOLDER}/{name}", dest_folder=ARCHIVE_FOLDER)
    return f"archived {len(names)} earlier revision(s) of {entry['title']}"


def approved() -> int:
    """PostToolUse fires only for an approved plan: stop its watcher and archive its earlier revisions."""
    try:
        project = hook_project(json.load(sys.stdin))
        if not allowed(project):
            return 0
        with APPROVALS_FILE.open("a") as handle:
            handle.write(f"{now()}\t{project}\n")
        entry = load_state().get(project)
        if entry and entry["revision"] > 1:
            log(asyncio.run(archive_earlier(entry)))
    except Exception:
        log(traceback.format_exc())
    return 0


# --- commands ---

async def show_ink(document: str, entry: dict | None) -> None:
    print(f"document: {document}")
    if entry and entry.get("cloud_modified") == await modified_now(document):
        print("no change since it was sent: the tablet has not synced any ink yet")
    compared = bool(entry and "page_sha256" in entry)
    for path, inked in await save_pages(entry or {"document": document}, only_inked=False):
        print(f"{path}  ({('ink' if inked else 'clean') if compared else 'not compared'})")


async def watch_latest(project: str, entry: dict) -> None:
    if "page_sha256" not in entry:  # sent before baselines existed: take the current copy as clean
        entry = {**entry, **await clean_baseline(entry["document"])}
        save_entry(project, entry)
    print(f"watching {entry['document']}")
    for page in await watch(project, entry):
        print(page)


async def call_tool(tool: str, arguments: dict) -> None:
    async with tablet() as session:
        result = await call(session, tool, **arguments)
    print(text_of(result))
    image = image_of(result)
    if image:
        INK_DIR.mkdir(exist_ok=True)
        (INK_DIR / "call.png").write_bytes(image)
        print(INK_DIR / "call.png")


def set_hold(on: bool) -> None:
    if on:
        HOLD_FLAG.touch()
        print("hands-off review is on: a presented plan waits for tablet ink before its dialog appears")
        return
    HOLD_FLAG.unlink(missing_ok=True)
    print("hands-off review is off: the dialog appears at once and ink is handed over when it is answered")


def allow(folder: Path) -> None:
    listed = listed_projects()
    if str(folder) not in listed:
        PROJECTS_FILE.write_text("".join(f"{line}\n" for line in [*listed, str(folder)]))
    print(f"plans presented in {folder} are now sent to the tablet")


# --- installing into Claude Code ---

def claude_home() -> Path:
    """Claude Code's config folder. People who keep one per account select it with CLAUDE_CONFIG_DIR."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()


def settings_file() -> Path:
    return claude_home() / "settings.json"


def skill_file() -> Path:
    return claude_home() / "skills" / "ink" / "SKILL.md"


def hook_entries() -> dict[str, list[dict]]:
    """The entries Claude Code runs around plan approval, with this checkout's absolute paths."""
    def run(*arguments: str) -> dict:
        return {
            "type": "command", "command": os.environ.get("UV") or shutil.which("uv") or "uv",
            "args": ["run", "--quiet", str(HERE / "paperloop.py"), *arguments],
        }
    return {
        "PreToolUse": [
            {**run("hook"), "asyncRewake": True},
            # Blocking, so its timeout must outlast the wait for ink.
            {**run("hook", "--hold"), "timeout": WAIT_SECONDS + 300, "statusMessage": "Waiting for ink on the tablet"},
        ],
        "PostToolUse": [{**run("approved"), "async": True}],
    }


def is_ours(entry: dict) -> bool:
    return any(str(argument).endswith("paperloop.py") for argument in entry.get("args", []))


def without_ours(groups: list[dict]) -> list[dict]:
    """Drop paperloop's entries from one hook event, keeping everything else the user has there."""
    kept = [{**group, "hooks": [entry for entry in group.get("hooks", []) if not is_ours(entry)]} for group in groups]
    return [group for group in kept if group["hooks"]]


def write_settings(installing: bool) -> None:
    settings = json.loads(settings_file().read_text()) if settings_file().exists() else {}
    hooks = settings.get("hooks", {})
    for event, entries in hook_entries().items():
        hooks[event] = without_ours(hooks.get(event, []))
        if installing:
            hooks[event].append({"matcher": "ExitPlanMode", "hooks": entries})
    settings["hooks"] = {event: groups for event, groups in hooks.items() if groups}
    if not settings["hooks"]:
        del settings["hooks"]
    settings_file().parent.mkdir(parents=True, exist_ok=True)
    settings_file().write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")


def skill_is_ours() -> bool:
    return not skill_file().exists() or "paperloop.py" in skill_file().read_text()


def install() -> None:
    write_settings(installing=True)
    print(f"hooks added to {settings_file()}")
    if skill_is_ours():
        skill_file().parent.mkdir(parents=True, exist_ok=True)
        skill_file().write_text(
            (HERE / "skill" / "SKILL.md").read_text().replace("{{PAPERLOOP}}", str(HERE / "paperloop.py"))
        )
        print(f"/ink skill written to {skill_file()}")
    else:
        print(f"{skill_file()} belongs to another skill and was left alone: /ink is not installed")
    PROJECTS_FILE.touch()
    if not listed_projects():
        print("no project is allowed yet: run `allow` in each project whose plans may go to the tablet")
        return
    print("plans are sent from these projects (the list is shared by every Claude profile):")
    for project in listed_projects():
        print(f"  {project}")


def uninstall() -> None:
    write_settings(installing=False)
    if skill_file().exists() and skill_is_ours():
        skill_file().unlink()
    print(f"hooks and /ink skill removed; {PROJECTS_FILE.name} and the pairing in ~/.rmapi are untouched")


def main(argv: list[str]) -> int:
    command = argv[0] if argv else ""
    if command == "install":
        install()
        return 0
    if command == "uninstall":
        uninstall()
        return 0
    if command == "allow":
        allow(Path(argv[1] if len(argv) > 1 else ".").resolve())
        return 0
    if command == "hook":
        return hook(hold="--hold" in argv)
    if command == "approved":
        return approved()
    if command == "hold" and argv[1:] in (["on"], ["off"]):
        set_hold(argv[1] == "on")
        return 0
    if command == "send":
        print(asyncio.run(send(Path(argv[1]).read_text(), os.getcwd(), Path(argv[1]).stem))[0])
        return 0
    if command == "ink" and len(argv) > 1:
        asyncio.run(show_ink(argv[1], None))
        return 0
    if command == "call":
        asyncio.run(call_tool(argv[1], json.loads(argv[2]) if len(argv) > 2 else {}))
        return 0
    if command in ("ink", "watch"):
        latest = latest_plan(Path.cwd())
        if not latest:
            print("no plan has been sent to the tablet yet")
            return 1
        asyncio.run(show_ink(latest[1]["document"], latest[1]) if command == "ink" else watch_latest(*latest))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
