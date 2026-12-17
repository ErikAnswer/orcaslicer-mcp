"""Check the stable OrcaSlicer tags newer than a reference for an exact setting key under src/, read-only.

Run it from the update-the-fork routine (docs/fork.md) against a local clone of the slicer whose tags are
fetched. It only reads objects that are already in the clone: no fetch, no checkout, no lazy download of a
partial clone. Release candidates, our own erik-* builds and tag names that a branch also uses are skipped.

    python scripts/check_orca_release_key.py --repo ~/source/OrcaSlicer-mcp --since v2.5.4 \
        [--key multi_nozzle_diameter_mode] [--json]

Exit status 0 when every new tag was read (found or absent, or no new tag); 1 on a git error or an
incomplete clone.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_REPO = Path.home() / "source" / "OrcaSlicer-mcp"
DEFAULT_REFERENCE = "v2.5.4"
DEFAULT_KEY = "multi_nozzle_diameter_mode"
SEARCHED_DIR = "src"
MAX_EVIDENCE_LINES = 20
MAX_LINE_CHARS = 160

STABLE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
VERSIONED_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)\D")
MISSING_OBJECT_SIGNS = (
    "unable to read",
    "could not read",
    "missing blob",
    "missing tree",
    "promisor",
    "lazy fetch",
    "not allowed",
    "bad object",
    "invalid object",
)

FOUND = "found"
ABSENT = "absent"
GIT_ERROR = "git_error"
INCOMPLETE_CLONE = "incomplete_clone"
NO_NEW_TAG = "no_new_tag"
CHECKED = "checked"


@dataclass
class TagCheck:
    tag: str
    commit: str
    result: str
    evidence: list = field(default_factory=list)


@dataclass
class Report:
    repo: str
    reference: str
    key: str
    result: str
    evidence: list = field(default_factory=list)
    tags: list = field(default_factory=list)
    ignored: list = field(default_factory=list)


class GitFailure(Exception):
    def __init__(self, args, returncode, stderr):
        super().__init__(stderr.strip() or f"git {' '.join(args)} exited with {returncode}")
        self.returncode = returncode
        self.stderr = stderr.strip()

    @property
    def missing_objects(self) -> bool:
        text = self.stderr.lower()
        return any(sign in text for sign in MISSING_OBJECT_SIGNS)

    def summary(self) -> str:
        lines = [line for line in self.stderr.splitlines() if line.strip()]
        return lines[-1] if lines else str(self)


class ReadOnlyGit:
    def __init__(self, repo: Path):
        self.repo = repo
        self.env = {
            **os.environ,
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "LC_ALL": "C",
        }

    def run(self, *args: str, allowed_codes: tuple = (0,)) -> subprocess.CompletedProcess:
        command = ["git", "-c", "protocol.allow=never", "-c", "core.fsmonitor=false", "-C", str(self.repo), *args]
        try:
            done = subprocess.run(command, capture_output=True, text=True, env=self.env, check=False)
        except OSError as exc:
            raise GitFailure(list(args), -1, str(exc)) from exc
        if done.returncode not in allowed_codes:
            raise GitFailure(list(args), done.returncode, done.stderr)
        return done

    def output(self, *args: str) -> str:
        return self.run(*args).stdout


def parse_version(text: str):
    match = STABLE_TAG.match(text if text.startswith("v") else f"v{text}")
    return tuple(int(part) for part in match.groups()) if match else None


def reference_argument(text: str) -> str:
    if parse_version(text) is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not a stable version like v2.5.4")
    return text if text.startswith("v") else f"v{text}"


def key_argument(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a setting key")
    return text


@dataclass
class Ref:
    name: str
    object_type: str
    peeled_type: str
    peeled_commit: str


def read_refs(git: ReadOnlyGit) -> list:
    fmt = "%(refname)%00%(objecttype)%00%(objectname)%00%(*objecttype)%00%(*objectname)"
    refs = []
    for line in git.output("for-each-ref", f"--format={fmt}").splitlines():
        name, object_type, object_name, peeled_type, peeled_name = line.split("\0")
        if peeled_type:
            refs.append(Ref(name, object_type, peeled_type, peeled_name))
        else:
            refs.append(Ref(name, object_type, object_type, object_name))
    return refs


def branch_names(refs: list) -> set:
    names = set()
    for ref in refs:
        if ref.name.startswith("refs/heads/"):
            names.add(ref.name[len("refs/heads/"):])
        elif ref.name.startswith("refs/remotes/"):
            names.add(ref.name.split("/", 3)[-1])
    return names


def classify_tags(refs: list, reference: tuple):
    branches = branch_names(refs)
    new_tags, ignored, known_stable = [], [], set()
    for ref in refs:
        if not ref.name.startswith("refs/tags/"):
            continue
        tag = ref.name[len("refs/tags/"):]
        version = parse_version(tag) if STABLE_TAG.match(tag) else None
        if version is None:
            loose = VERSIONED_TAG.match(tag)
            if loose and tuple(int(p) for p in loose.groups()) > reference:
                ignored.append({"tag": tag, "reason": "not a stable release tag"})
            continue
        known_stable.add(version)
        if version <= reference:
            continue
        if tag in branches:
            ignored.append({"tag": tag, "reason": "ambiguous: a branch has the same name"})
        elif ref.peeled_type != "commit":
            ignored.append({"tag": tag, "reason": f"ambiguous: points to a {ref.peeled_type}, not a commit"})
        else:
            new_tags.append((version, tag, ref.peeled_commit))
    new_tags.sort()
    return [(tag, commit) for _, tag, commit in new_tags], ignored, known_stable


def grep_evidence(stdout: str, commit: str) -> list:
    prefix = f"{commit}:"
    lines = [line[len(prefix):] if line.startswith(prefix) else line for line in stdout.splitlines()]
    shown = [line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS] + "..." for line in lines]
    if len(shown) > MAX_EVIDENCE_LINES:
        return shown[:MAX_EVIDENCE_LINES] + [f"... and {len(shown) - MAX_EVIDENCE_LINES} more lines"]
    return shown


def failure_check(tag: str, commit: str, failure: GitFailure) -> TagCheck:
    result = INCOMPLETE_CLONE if failure.missing_objects else GIT_ERROR
    return TagCheck(tag, commit, result, [failure.summary()])


def check_tag(git: ReadOnlyGit, tag: str, commit: str, key: str) -> TagCheck:
    try:
        listed = git.output("ls-tree", "-d", "--name-only", commit, "--", SEARCHED_DIR).split()
        if SEARCHED_DIR not in listed:
            return TagCheck(tag, commit, GIT_ERROR, [f"{SEARCHED_DIR}/ is not a directory at {tag}"])
        found = git.run(
            "grep", "-n", "-I", "-F", "-w", "--no-color", "-e", key, commit, "--", SEARCHED_DIR,
            allowed_codes=(0, 1),
        )
    except GitFailure as failure:
        return failure_check(tag, commit, failure)
    if found.returncode == 0:
        return TagCheck(tag, commit, FOUND, grep_evidence(found.stdout, commit))
    if found.stderr.strip():
        return failure_check(tag, commit, GitFailure(["grep"], found.returncode, found.stderr))
    return TagCheck(tag, commit, ABSENT, [f"no exact match of {key} under {SEARCHED_DIR}/ at {commit[:10]}"])


def overall_result(checks: list) -> str:
    results = {check.result for check in checks}
    if INCOMPLETE_CLONE in results:
        return INCOMPLETE_CLONE
    if GIT_ERROR in results:
        return GIT_ERROR
    return CHECKED


def check_release_key(repo: Path, reference: str, key: str) -> Report:
    report = Report(str(repo), reference, key, GIT_ERROR)
    if not repo.is_dir():
        report.evidence = [f"{repo} is not a directory"]
        return report
    git = ReadOnlyGit(repo)
    try:
        inside = git.output("rev-parse", "--is-inside-work-tree", "--is-bare-repository").split()
        if "true" not in inside:
            report.evidence = [f"{repo} is not a git repository"]
            return report
        if git.output("rev-parse", "--is-shallow-repository").strip() == "true":
            report.result = INCOMPLETE_CLONE
            report.evidence = ["shallow clone: tags and history may be missing; unshallow it first"]
            return report
        refs = read_refs(git)
    except GitFailure as failure:
        report.result = INCOMPLETE_CLONE if failure.missing_objects else GIT_ERROR
        report.evidence = [failure.summary()]
        return report

    reference_version = parse_version(reference)
    new_tags, report.ignored, known_stable = classify_tags(refs, reference_version)
    if not new_tags:
        if reference_version not in known_stable:
            report.result = INCOMPLETE_CLONE
            report.evidence = [f"tag {reference} is not in the clone, so newer tags may be missing too: "
                               "fetch the tags first"]
        else:
            report.result = NO_NEW_TAG
            report.evidence = [f"no stable tag newer than {reference}"]
        return report

    report.tags = [check_tag(git, tag, commit, key) for tag, commit in new_tags]
    report.result = overall_result(report.tags)
    return report


def render_text(report: Report) -> str:
    lines = [f"Clone {report.repo}, reference {report.reference}, key {report.key}", f"Result: {report.result}"]
    lines += [f"  {line}" for line in report.evidence]
    for check in report.tags:
        lines.append(f"{check.tag}  {check.commit[:10]}  {check.result}")
        lines += [f"  {line}" for line in check.evidence]
    for skipped in report.ignored:
        lines.append(f"Ignored {skipped['tag']}: {skipped['reason']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="local clone of OrcaSlicer with its tags")
    parser.add_argument("--since", type=reference_argument, default=DEFAULT_REFERENCE,
                        help="stable version already checked; only newer stable tags are read")
    parser.add_argument("--key", type=key_argument, default=DEFAULT_KEY, help="exact setting key to look for")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    report = check_release_key(args.repo.expanduser(), args.since, args.key)
    print(json.dumps(asdict(report), indent=2) if args.json else render_text(report))
    return 0 if report.result in (NO_NEW_TAG, CHECKED) else 1


if __name__ == "__main__":
    sys.exit(main())
