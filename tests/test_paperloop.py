"""Offline tests: no tablet and no reMarkable account needed.

Expected values come from outside the code under test: the Paper Pro's published screen size,
Claude Code's hook contract, a reply captured from remarkable-mcp, and what the README promises.
"""
import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import paperloop  # noqa: E402

PROJECT = "/work/app"
PAGE = Path("/tmp/ink/Example_r1/page-2.png")


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Point every file the script touches at a temporary folder."""
    for name in ("STATE_FILE", "APPROVALS_FILE", "PROJECTS_FILE", "HOLD_FLAG", "HOOK_LOG"):
        monkeypatch.setattr(paperloop, name, tmp_path / name.lower())
    monkeypatch.setattr(paperloop, "INK_DIR", tmp_path / "ink")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", PROJECT)
    paperloop.PROJECTS_FILE.write_text(f"{PROJECT}\n")


@pytest.fixture
def entry():
    plan = {
        "title": "Example", "revision": 1, "document": "/Claude plans/Example r1", "sha256": "plan-a",
        "presented_at": "2026-01-05T10:00:00", "sent_at": "2026-01-05T10:00:10",
        "cloud_modified": "A", "page_sha256": ["clean-1", "clean-2"],
    }
    paperloop.save_entry(PROJECT, plan)
    return plan


# --- the page ---

def test_page_is_the_paper_pro_screen_at_full_size(tmp_path):
    # reMarkable Paper Pro screen: 1620 x 2160 px at 229 ppi.
    width_mm, height_mm = 1620 / 229 * 25.4, 2160 / 229 * 25.4
    paperloop.typeset("# Title\n\nBody text.\n", "Title r1", tmp_path / "plan.pdf")
    box = PdfReader(tmp_path / "plan.pdf").pages[0].mediabox
    assert float(box.width) / 72 * 25.4 == pytest.approx(width_mm, abs=0.2)
    assert float(box.height) / 72 * 25.4 == pytest.approx(height_mm, abs=0.2)


def test_page_carries_the_plan_text_and_its_label(tmp_path):
    paperloop.typeset("# Title\n\nBody text.\n\n| File | Change |\n|---|---|\n| a.py | new |\n", "Title r1", tmp_path / "plan.pdf")
    text = PdfReader(tmp_path / "plan.pdf").pages[0].extract_text()
    for expected in ("Body text.", "a.py", "Title r1", "Page 1 / 1"):
        assert expected in text


# --- document names ---

@pytest.mark.parametrize("markdown, expected", [
    ("# Retry and backoff\n\nBody", "Retry and backoff"),
    ("Intro line\n\n# Later heading\n", "Later heading"),
    ("no heading at all", "fallback-name"),
    ("# Use `lease_until` for **locks**", "Use lease_until for locks"),
])
def test_document_is_named_after_the_first_heading(markdown, expected):
    assert paperloop.plan_title(markdown, "fallback-name") == expected


def test_document_name_cannot_add_a_folder_level_or_run_long():
    title = paperloop.plan_title("# Fix a/b: " + "very long " * 20, "fallback")
    assert "/" not in title
    assert len(title) <= 70


# --- which projects may send ---

def test_listed_projects_and_their_subfolders_are_allowed():
    paperloop.PROJECTS_FILE.write_text("/work/app\n\n/work/site\n")
    assert paperloop.allowed("/work/app")
    assert paperloop.allowed("/work/app/packages/api")
    assert paperloop.allowed("/work/site")
    assert not paperloop.allowed("/work/app2")
    assert not paperloop.allowed("/work")


def test_nothing_is_allowed_before_a_list_exists():
    paperloop.PROJECTS_FILE.unlink()
    assert not paperloop.allowed(PROJECT)


def test_allow_adds_a_folder_once():
    paperloop.allow(Path("/work/site"))
    paperloop.allow(Path("/work/site"))
    assert paperloop.PROJECTS_FILE.read_text().splitlines() == [PROJECT, "/work/site"]


# --- replies from remarkable-mcp ---

class Reply:
    def __init__(self, text, is_error=False):
        self.is_error = is_error
        self.content = [type("Text", (), {"type": "text", "text": text})()]


# Captured from remarkable-mcp when a script asked it to delete a document.
DELETE_REFUSAL = json.dumps({"_error": {
    "type": "confirmation_unavailable",
    "message": "Refused to delete '/Claude plans/Example r1': this client cannot show a confirmation prompt.",
}}, indent=2)


def test_refusal_inside_a_normal_reply_counts_as_an_error():
    assert "Refused to delete" in paperloop.tool_error(Reply(DELETE_REFUSAL))


@pytest.mark.parametrize("text", ['{"uploaded": true, "name": "Example r1"}', "Page 1/2 of 'Example r1' as PNG."])
def test_ordinary_replies_are_not_errors(text):
    assert paperloop.tool_error(Reply(text)) is None


# --- when a watcher should stop ---

def approve(when, project=PROJECT):
    with paperloop.APPROVALS_FILE.open("a") as handle:
        handle.write(f"{when}\t{project}\n")


def test_watching_continues_while_the_plan_is_current_and_unapproved(entry):
    assert paperloop.still_wanted(PROJECT, entry)


def test_approval_stops_it_even_when_it_lands_before_the_upload_finished(entry):
    approve("2026-01-05T10:00:05")  # after presentation, before sent_at
    assert not paperloop.still_wanted(PROJECT, entry)


def test_an_earlier_plans_approval_does_not_stop_it(entry):
    approve("2026-01-05T09:59:00")
    assert paperloop.still_wanted(PROJECT, entry)


def test_another_projects_approval_does_not_stop_it(entry):
    approve("2026-01-05T10:05:00", project="/work/site")
    assert paperloop.still_wanted(PROJECT, entry)


def test_a_newer_revision_stops_it(entry):
    paperloop.save_entry(PROJECT, {**entry, "sha256": "plan-b", "revision": 2})
    assert not paperloop.still_wanted(PROJECT, entry)


# --- waiting for ink ---

def watch_cloud(monkeypatch, entry, timeline, inked_states):
    """Run watch() against a scripted cloud: `timeline` is what each poll sees; pages have ink in `inked_states`."""
    seen, fetched_at = [], []

    async def modified_now(document):
        seen.append(timeline[min(len(seen), len(timeline) - 1)])
        return seen[-1]

    async def save_pages(plan, only_inked):
        fetched_at.append(seen[-1])
        return [(PAGE, True)] if seen[-1] in inked_states else []

    monkeypatch.setattr(paperloop, "POLL_SECONDS", 0)
    monkeypatch.setattr(paperloop, "modified_now", modified_now)
    monkeypatch.setattr(paperloop, "save_pages", save_pages)
    return asyncio.run(paperloop.watch(PROJECT, entry)), fetched_at


def test_opening_the_document_is_not_ink(monkeypatch, entry):
    # The cloud copy changes to B when the document is opened, and to C when ink is written.
    pages, fetched_at = watch_cloud(monkeypatch, entry, ["B", "B", "B", "C", "C", "C"], inked_states={"C"})
    assert pages == [PAGE]
    assert fetched_at == ["B", "C"]


def test_pages_are_fetched_only_once_writing_has_settled(monkeypatch, entry):
    pages, fetched_at = watch_cloud(monkeypatch, entry, ["B", "C", "D", "E", "E", "E"], inked_states={"B", "C", "D", "E"})
    assert pages == [PAGE]
    assert fetched_at == ["E"]


def test_watching_gives_up_quietly_when_time_runs_out(monkeypatch, entry):
    monkeypatch.setattr(paperloop, "WAIT_SECONDS", 0)
    pages, fetched_at = watch_cloud(monkeypatch, entry, ["A"], inked_states=set())
    assert pages == [] and fetched_at == []


# --- the hook contract with Claude Code ---

def run_hook(monkeypatch, hold, send=None, pages=(), project=PROJECT):
    calls = []

    async def fake_send(plan, where, fallback):
        calls.append("send")
        if isinstance(send, Exception):
            raise send
        return send or ("sent", {"title": "Example", "revision": 1, "document": "/Claude plans/Example r1"})

    async def fake_watch(where, plan):
        calls.append("watch")
        return list(pages)

    monkeypatch.setattr(paperloop, "send", fake_send)
    monkeypatch.setattr(paperloop, "watch", fake_watch)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", project)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"tool_input": {"plan": "# Example\n"}})))
    return paperloop.hook(hold), calls


def test_a_project_that_is_not_listed_sends_nothing(monkeypatch):
    code, calls = run_hook(monkeypatch, hold=False, project="/work/secret")
    assert (code, calls) == (0, [])
    assert "skipped" in paperloop.HOOK_LOG.read_text()


def test_a_failure_never_blocks_plan_approval(monkeypatch):
    code, _ = run_hook(monkeypatch, hold=False, send=RuntimeError("tablet unreachable"))
    assert code == 0
    assert "tablet unreachable" in paperloop.HOOK_LOG.read_text()


def test_background_entry_wakes_claude_with_exit_2_and_the_pages_on_stderr(monkeypatch, capsys):
    # Claude Code: an asyncRewake hook wakes the model when it exits 2, and shows it stderr.
    code, calls = run_hook(monkeypatch, hold=False, pages=[PAGE])
    assert (code, calls) == (2, ["send", "watch"])
    assert str(PAGE) in capsys.readouterr().err


def test_hands_off_entry_answers_the_tool_call_with_deny_and_the_pages(monkeypatch, capsys):
    # Claude Code: a PreToolUse hook rejects a call by printing permissionDecision "deny" and exiting 0.
    paperloop.HOLD_FLAG.touch()
    code, _ = run_hook(monkeypatch, hold=True, pages=[PAGE])
    answer = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert code == 0
    assert (answer["hookEventName"], answer["permissionDecision"]) == ("PreToolUse", "deny")
    assert str(PAGE) in answer["permissionDecisionReason"]


@pytest.mark.parametrize("hands_off_on, hold", [(True, False), (False, True)])
def test_only_the_entry_matching_the_mode_acts(monkeypatch, hands_off_on, hold):
    if hands_off_on:
        paperloop.HOLD_FLAG.touch()
    assert run_hook(monkeypatch, hold=hold) == (0, [])


def test_an_unchanged_plan_is_not_watched_again(monkeypatch):
    assert run_hook(monkeypatch, hold=False, send=("unchanged", None)) == (0, ["send"])


def test_no_ink_shows_the_normal_dialog(monkeypatch, capsys):
    paperloop.HOLD_FLAG.touch()
    code, _ = run_hook(monkeypatch, hold=True, pages=[])
    assert code == 0 and capsys.readouterr().out == ""


# --- install and uninstall ---

THEIR_SETTINGS = {
    "model": "sonnet",
    "hooks": {
        "PreToolUse": [
            {"matcher": "ExitPlanMode", "hooks": [{"type": "command", "command": "their-plan-check"}]},
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "their-bash-log"}]},
        ],
        "Stop": [{"hooks": [{"type": "command", "command": "their-stop-hook"}]}],
    },
}


def settings():
    return json.loads(paperloop.settings_file().read_text())


def our_entries(event):
    return [hook for group in settings()["hooks"].get(event, []) for hook in group["hooks"] if paperloop.is_ours(hook)]


@pytest.fixture
def their_settings():
    paperloop.settings_file().parent.mkdir(parents=True)
    paperloop.settings_file().write_text(json.dumps(THEIR_SETTINGS))


def test_install_adds_three_entries_and_keeps_the_users_hooks(their_settings):
    paperloop.install()
    background, hands_off = our_entries("PreToolUse")
    (approval,) = our_entries("PostToolUse")
    assert background["asyncRewake"] is True and background["args"][-1] == "hook"
    assert hands_off["args"][-1] == "--hold" and "async" not in hands_off and "asyncRewake" not in hands_off
    assert approval["async"] is True and approval["args"][-1] == "approved"
    commands = json.dumps(settings())
    for theirs in ("their-plan-check", "their-bash-log", "their-stop-hook"):
        assert theirs in commands
    assert "paperloop.py" in paperloop.skill_file().read_text() and "{{" not in paperloop.skill_file().read_text()


def test_installing_twice_changes_nothing_more(their_settings):
    paperloop.install()
    once = settings()
    paperloop.install()
    assert settings() == once


def test_uninstall_restores_the_users_settings_exactly(their_settings):
    paperloop.install()
    paperloop.uninstall()
    assert settings() == THEIR_SETTINGS
    assert not paperloop.skill_file().exists()


def test_install_works_with_no_settings_file_and_uninstall_leaves_it_empty():
    paperloop.install()
    assert len(our_entries("PreToolUse")) == 2
    paperloop.uninstall()
    assert settings() == {}


def test_another_skill_named_ink_is_left_alone():
    paperloop.skill_file().parent.mkdir(parents=True)
    paperloop.skill_file().write_text("# My own ink skill\n")
    paperloop.install()
    paperloop.uninstall()
    assert paperloop.skill_file().read_text() == "# My own ink skill\n"


# --- which Claude Code config folder gets the install ---

def run_installer(command, home, config_dir=None):
    """Run the script as a person would, with its own HOME, so the real ~/.claude is never touched."""
    env = {**os.environ, "HOME": str(home)}
    env.pop("CLAUDE_CONFIG_DIR", None)
    if config_dir:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    script = Path(paperloop.__file__)
    subprocess.run([sys.executable, str(script), command], env=env, check=True, capture_output=True)


def has_our_hooks(config_dir):
    file = config_dir / "settings.json"
    return file.exists() and "paperloop.py" in file.read_text()


def test_install_goes_to_dot_claude_when_no_profile_is_selected(tmp_path):
    run_installer("install", home=tmp_path)
    assert has_our_hooks(tmp_path / ".claude")
    assert (tmp_path / ".claude" / "skills" / "ink" / "SKILL.md").exists()


def test_install_goes_to_the_selected_profile_folder(tmp_path):
    # Claude Code reads its settings, hooks and skills from CLAUDE_CONFIG_DIR when that is set.
    profile = tmp_path / "profiles" / "personal"
    run_installer("install", home=tmp_path, config_dir=profile)
    assert has_our_hooks(profile)
    assert (profile / "skills" / "ink" / "SKILL.md").exists()
    assert not (tmp_path / ".claude").exists()


def test_uninstalling_one_profile_leaves_the_others_installed(tmp_path):
    personal, work = tmp_path / "personal", tmp_path / "work"
    run_installer("install", home=tmp_path, config_dir=personal)
    run_installer("install", home=tmp_path, config_dir=work)
    run_installer("uninstall", home=tmp_path, config_dir=work)
    assert has_our_hooks(personal)
    assert not has_our_hooks(work)


# --- what install says about allowed projects ---

def test_install_says_so_when_no_project_is_allowed(capsys):
    paperloop.PROJECTS_FILE.write_text("")
    paperloop.install()
    assert "no project is allowed yet" in capsys.readouterr().out


def test_install_names_the_projects_that_are_already_allowed(capsys):
    # The list is shared by every Claude profile, so a second install usually finds it filled in.
    paperloop.PROJECTS_FILE.write_text("/work/app\n/work/site\n")
    paperloop.install()
    said = capsys.readouterr().out
    assert "/work/app" in said and "/work/site" in said
    assert "no project is allowed yet" not in said
