"""`ink locomove --auto`: open a Core PR adding the moved strings, then a project PR switching to them."""
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import config
import loco_updater as lu

CORE_R = "com.infomaniak.core.common.R"
CORE_STRINGS_RES = Path("Common/src/main/res")
CORE_GRADLE_DEPENDENCY = "implementation(core.infomaniak.core.common)"


@dataclass
class Plan:
    repo: Path
    core: Path
    branch: str
    worktree: Path
    core_worktree: Path
    res: Path  # Old project's res folder, relative to the repo


def _git(cwd, *args, check=True):
    result = subprocess.run(("git", *args), cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        print(f"git {' '.join(args)} failed in {cwd}:\n{result.stderr}")
        raise SystemExit(1)
    return result.stdout.strip()


def _abort(message):
    print(message)
    raise SystemExit(1)


def prepare(args, moves):
    """Validates everything we can before touching loco, so a failure doesn't leave a half moved string."""
    if args.new_project != "core" or args.old_project == "core":
        _abort("--auto only supports moving a string from a project into core")

    project_root = Path(config.manually_get_project(args.old_project, "global", "project_root")).resolve()
    if _git(project_root, "rev-parse", "--show-superproject-working-tree"):
        _abort(f"--auto doesn't support {args.old_project} because it lives inside a submodule")
    repo = Path(_git(project_root, "rev-parse", "--show-toplevel"))
    core = repo / "Core"
    if not (core / ".git").exists():
        _abort(f"Couldn't find the Core submodule in {repo}")

    branch = f"move-{'strings' if len(moves) > 1 else 'string'}-{moves[0][1]}"
    worktrees = repo.parent / f"{repo.name}.worktrees"
    plan = Plan(repo, core, branch, worktrees / branch, worktrees / f"core-{branch}", project_root.relative_to(repo) / "src/main/res")

    for path in (plan.worktree, plan.core_worktree):
        if path.exists():
            _abort(f"{path} already exists")
    for git_dir in (repo, core):
        if _git(git_dir, "branch", "--list", branch) or _git(git_dir, "ls-remote", "--heads", "origin", branch):
            _abort(f"Branch {branch} already exists in {git_dir}")

    return plan


def run(plan, args, moves, exported):
    """`exported` maps each locale to an Android XML containing the moved strings with their new names."""
    new_keys = [new for _, new in moves]
    description = f"{', '.join(new_keys)} {'strings' if len(moves) > 1 else 'string'}"
    core_pr_url = _open_core_pr(plan, args, new_keys, description, exported)
    _open_project_pr(plan, moves, description, core_pr_url)


def _open_core_pr(plan, args, new_keys, description, exported):
    _create_worktree(plan.core, plan.core_worktree, plan.branch)

    with tempfile.TemporaryDirectory() as tmp:
        for locale, xml in exported.items():
            strings = plan.core_worktree / CORE_STRINGS_RES / ("values" if locale == "en" else f"values-{locale}") / "strings.xml"
            if not strings.exists():
                print(f"Warning: {strings} doesn't exist, skipping {locale}")
                continue
            source = Path(tmp) / f"{locale}.xml"
            source.write_bytes(xml)
            _update_strings(strings, source, new_keys, plan.core_worktree)

    _commit_and_push(plan.core_worktree, plan.branch, f"feat: Add {description} moved from {args.old_project}")
    _open_pr_page(plan.core_worktree, plan.branch)
    return input("\nPaste the Core PR URL once created: ").strip()


def _open_project_pr(plan, moves, description, core_pr_url):
    _create_worktree(plan.repo, plan.worktree, plan.branch)

    # Point Core to the commit of the Core PR
    core_sha = _git(plan.core_worktree, "rev-parse", "HEAD")
    _git(plan.worktree, "update-index", "--cacheinfo", f"160000,{core_sha},Core")
    _git(plan.worktree, "submodule", "update", "--init", "--reference", _git(plan.core, "rev-parse", "--absolute-git-dir"), "Core")

    with tempfile.NamedTemporaryFile("w", suffix=".xml") as empty:
        empty.write("<resources/>")
        empty.flush()
        for strings in (plan.worktree / plan.res).glob("values*/strings.xml"):
            text = strings.read_text()
            old_keys = [old for old, _ in moves if f'name="{old}"' in text]
            if old_keys:
                _update_strings(strings, Path(empty.name), old_keys, plan.worktree)

    touched = [path for path in map(plan.worktree.joinpath, _git(plan.worktree, "ls-files", "*.kt", "*.java", "*.xml").splitlines())
               if _replace_references(path, moves)]
    for build_file in {_build_file_of(path, plan.worktree) for path in touched} - {None}:
        _add_core_dependency(build_file)

    print(f"\nUpdated references in {len(touched)} files:")
    for path in touched:
        print(f"  {path.relative_to(plan.worktree)}")

    _commit_and_push(plan.worktree, plan.branch, f"refactor: Use {description} from Core")
    _open_pr_page(plan.worktree, plan.branch, f"Depends on {core_pr_url}")


def _create_worktree(git_dir, path, branch):
    _git(git_dir, "fetch", "origin")
    default_branch = _git(git_dir, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    _git(git_dir, "worktree", "add", "--no-track", "-b", branch, str(path), default_branch)
    print(f"Created worktree {path}")


def _update_strings(strings, source, keys, git_root):
    lu.update_android_strings(strings, source, keys, strings)
    lu.add_missing_new_line_at_end_of(strings)
    lu.fix_loco_header(str(strings), str(git_root))


def _commit_and_push(worktree, branch, message):
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-m", message)
    _git(worktree, "push", "--set-upstream", "origin", branch)


def _open_pr_page(worktree, branch, body=None):
    remote = _git(worktree, "remote", "get-url", "origin")
    web = re.sub(r"^(git@github\.com:|https://github\.com/)", "https://github.com/", remote).removesuffix(".git")
    url = f"{web}/compare/{branch}?expand=1" + (f"&body={quote(body)}" if body else "")
    subprocess.run(("open", url))
    print(f"Opened PR page: {url}")


def _replace_references(path, moves):
    text = updated = path.read_text()
    for old_key, new_key in moves:
        if path.suffix == ".xml":
            updated = re.sub(rf"@(string|plurals)/{re.escape(old_key)}\b", rf"@\1/{new_key}", updated)
        else:
            updated = _replace_code_references(updated, old_key, new_key, is_java=path.suffix == ".java")
    if updated == text:
        return False
    path.write_text(updated)
    return True


def _replace_code_references(text, old_key, new_key, is_java):
    # Matches `R.string.key`, `RMail.plurals.key` or `com.infomaniak.mail.R.string.key`, but not already Core ones
    pattern = re.compile(rf"(?<![\w.])(?:[a-z_]\w*\.)*(R\w*)\.(string|plurals)\.{re.escape(old_key)}\b")
    if all(match.group(1).startswith("RCore") for match in pattern.finditer(text)):
        return text

    if is_java:  # No import aliases in Java
        return pattern.sub(lambda m: m.group(0) if m.group(1).startswith("RCore") else f"{CORE_R}.{m.group(2)}.{new_key}", text)

    text = _free_rcore_alias(text)
    text = pattern.sub(lambda m: m.group(0) if m.group(1).startswith("RCore") else f"RCore.{m.group(2)}.{new_key}", text)
    text = _add_import(text, f"import {CORE_R} as RCore")
    return _remove_unused_r_imports(text)


def _free_rcore_alias(text):
    """`RCore` must be Core Common's R, so rename any other `X.R as RCore` into `RCoreX`."""
    match = re.search(r"^import ([\w.]+)\.R as RCore$", text, re.M)
    if match is None or f"{match.group(1)}.R" == CORE_R:
        return text
    text = re.sub(r"\bRCore\b", "RCore" + match.group(1).rsplit(".", 1)[-1].capitalize(), text)
    # The renamed import might now duplicate an already existing one
    lines = text.split("\n")
    return "\n".join(line for i, line in enumerate(lines) if not (line.startswith("import ") and line in lines[:i]))


def _add_import(text, import_line):
    lines = text.split("\n")
    if import_line in lines:
        return text
    imports = [i for i, line in enumerate(lines) if line.startswith("import ")]
    if imports:
        lines.insert(next((i for i in imports if lines[i] > import_line), imports[-1] + 1), import_line)
    else:
        package = next((i for i, line in enumerate(lines) if line.startswith("package ")), -1)
        lines[package + 1:package + 1] = ["", import_line]
    return "\n".join(lines)


def _remove_unused_r_imports(text):
    code = re.sub(r"^import .*$", "", text, flags=re.M)
    for match in list(re.finditer(r"^import [\w.]+\.R(?: as (\w+))?\n", text, re.M)):
        if not re.search(rf"\b{match.group(1) or 'R'}\b", code):
            text = text.replace(match.group(0), "", 1)
    return text


def _build_file_of(path, root):
    for parent in path.parents:
        if parent == root:
            return None
        if (parent / "build.gradle.kts").exists():
            return parent / "build.gradle.kts"
    return None


def _add_core_dependency(build_file):
    text = build_file.read_text()
    if "core.infomaniak.core.common" in text or ":Core:Common" in text:
        return
    updated = re.sub(r"^dependencies \{\n", lambda m: f"{m.group(0)}    {CORE_GRADLE_DEPENDENCY}\n", text, count=1, flags=re.M)
    if updated == text:
        print(f"Warning: couldn't add {CORE_GRADLE_DEPENDENCY} to {build_file}, add it manually")
        return
    build_file.write_text(updated)
    print(f"Added {CORE_GRADLE_DEPENDENCY} to {build_file}")
