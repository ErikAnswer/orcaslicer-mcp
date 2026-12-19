"""Check the stable OrcaSlicer tags newer than a reference for an exact setting key under src/, read-only.

Run it from the update-the-fork routine (docs/fork.md) against a local clone of the slicer whose tags are
fetched. It only reads objects that are already in the clone: no fetch, no checkout, no lazy download of a
partial clone. --repo must be the root of a clone or a bare repository. Release candidates and our own erik-*
builds are skipped; a newer stable tag whose name a branch also uses, or that does not point to a commit, is not
read and is reported as ambiguous.

    python scripts/check_orca_release_key.py --repo ~/source/OrcaSlicer-mcp --since v2.5.4 --json

Exit status 0 when every new tag was read (found or absent, or no new tag); 1 on a git error, an incomplete
clone or an ambiguous newer tag.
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
HEX_DIGITS = re.compile(rb"[0-9A-Fa-f]+")
VERSIONED_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)\D")
REF_IN_MESSAGE = re.compile(r"(['\"]?)(refs/[^ \t\n]+)")
GREP_MATCH = re.compile(r"^(.*?:\d+:)(.*)$")
FAILURE_PREFIXES = ("error:", "fatal:")
BRANCH_NAMESPACES = ("refs/heads/", "refs/remotes/")
REPOSITORY_OVERRIDES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_INDEX_FILE")
MISSING_OBJECT_SIGNS = (
    "unable to read",
    "could not read",
    "missing object",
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
AMBIGUOUS_TAGS = "ambiguous_tags"
NO_NEW_TAG = "no_new_tag"
CHECKED = "checked"
RESULT_PRIORITY = (INCOMPLETE_CLONE, GIT_ERROR, AMBIGUOUS_TAGS)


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
        lines = text_lines(self.stderr)
        return lines[-1] if lines else str(self)


class UnreadableTag(Exception):
    def __init__(self, check: "TagCheck" = None, ignored: dict = None):
        super().__init__(check.evidence[0] if check else ignored["reason"])
        self.check = check
        self.ignored = ignored


def text_lines(text: str) -> list:
    return [line for line in text.split("\n") if line.strip()]


class ReadOnlyGit:
    def __init__(self, repo: Path):
        self.repo = repo
        inherited = {name: value for name, value in os.environ.items() if name not in REPOSITORY_OVERRIDES}
        self.env = {
            **inherited,
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "LC_ALL": "C",
        }

    def run(self, *args: str, allowed_codes: tuple = (0,), raw: bool = False) -> subprocess.CompletedProcess:
        command = ["git", "-c", "protocol.allow=never", "-c", "core.fsmonitor=false", "-C", str(self.repo), *args]
        decoding = {} if raw else {"text": True, "encoding": "utf-8", "errors": "replace"}
        try:
            done = subprocess.run(command, capture_output=True, env=self.env, check=False, **decoding)
        except OSError as exc:
            raise GitFailure(list(args), -1, str(exc)) from exc
        if done.returncode not in allowed_codes:
            stderr = done.stderr.decode("utf-8", "replace") if raw else done.stderr
            raise GitFailure(list(args), done.returncode, stderr)
        return done

    def path_output(self, *args: str) -> str:
        return os.fsdecode(self.run(*args, raw=True).stdout.removesuffix(b"\n"))

    def output(self, *args: str) -> str:
        return self.run(*args).stdout

    def has_object(self, name: str) -> bool:
        return self.run("cat-file", "-e", name, allowed_codes=(0, 1, 128)).returncode == 0


def parse_version(text: str):
    match = STABLE_TAG.match(text if text.startswith("v") else f"v{text}")
    return tuple(int(part) for part in match.groups()) if match else None


def tag_name(version_text: str) -> str:
    return version_text if version_text.startswith("v") else f"v{version_text}"


def reference_argument(text: str) -> str:
    if parse_version(text) is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not a stable version like v2.5.4")
    return tag_name(text)


def key_argument(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a setting key")
    return text


def read_refs(git: ReadOnlyGit):
    listed = git.run("for-each-ref", "--format=%(refname)%00%(objectname)")
    refs = [tuple(line.split("\0", 1)) for line in text_lines(listed.stdout)]
    return refs, text_lines(listed.stderr)


def short_ref_name(refname: str):
    for namespace in ("refs/tags/", "refs/heads/"):
        if refname.startswith(namespace):
            return refname[len(namespace):]
    if refname.startswith("refs/remotes/"):
        return refname.split("/", 3)[-1]
    return None


def hides_a_tag_to_read(message: str, reference: tuple) -> bool:
    named = REF_IN_MESSAGE.search(message)
    if not named:
        return True
    quote, refname = named.group(1), named.group(2).rstrip(":")
    refname = refname.removesuffix(quote) if quote else refname
    if not refname.startswith("refs/tags/"):
        return False
    name = short_ref_name(refname)
    version = parse_version(name) if STABLE_TAG.match(name) else None
    return version is not None and version >= reference


def branch_names(refs: list) -> set:
    return {short_ref_name(name) for name, _ in refs if name.startswith(BRANCH_NAMESPACES)}


def is_root_of(found: str, repo: Path) -> bool:
    try:
        return os.path.samefile(found, repo)
    except OSError:
        return False


def classify_tags(refs: list, reference: tuple):
    branches = branch_names(refs)
    candidates, ignored = [], []
    for name, target in refs:
        if not name.startswith("refs/tags/"):
            continue
        tag = name[len("refs/tags/"):]
        version = parse_version(tag) if STABLE_TAG.match(tag) else None
        if version is None:
            loose = VERSIONED_TAG.match(tag)
            if loose and tuple(int(p) for p in loose.groups()) > reference:
                ignored.append({"tag": tag, "reason": "not a stable release tag"})
            continue
        if version <= reference:
            continue
        if tag in branches:
            ignored.append({"tag": tag, "reason": "ambiguous: a branch has the same name"})
        else:
            candidates.append((version, tag, target))
    candidates.sort()
    return [(tag, target) for _, tag, target in candidates], ignored


def header_object_id(git: ReadOnlyGit, kind: str, name: str, header: str, owner: str) -> str:
    first_line, line_end, _ = git.run("cat-file", kind, name, raw=True).stdout.partition(b"\n")
    object_id = first_line.removeprefix(f"{header} ".encode())
    well_formed = line_end and object_id != first_line and len(object_id) == len(name)
    if not well_formed or not HEX_DIGITS.fullmatch(object_id):
        raise GitFailure(["cat-file", kind, name], 0, f"{kind} {name[:10]} of {owner} has a malformed {header} header")
    return object_id.decode("ascii").lower()


def resolve_commit(git: ReadOnlyGit, tag: str, target: str) -> str:
    name, seen = target, set()
    while name not in seen:
        seen.add(name)
        if not git.has_object(name):
            raise UnreadableTag(check=TagCheck(tag, "", INCOMPLETE_CLONE,
                                               [f"object {name[:10]} of {tag} is not in the clone"]))
        kind = git.output("cat-file", "-t", name).strip()
        if kind == "commit":
            return name
        if kind != "tag":
            raise UnreadableTag(ignored={"tag": tag, "reason": f"ambiguous: points to a {kind}, not a commit"})
        name = header_object_id(git, "tag", name, "object", tag)
    raise UnreadableTag(ignored={"tag": tag, "reason": "ambiguous: its chain of tags loops"})


def root_tree(git: ReadOnlyGit, tag: str, commit: str) -> str:
    return header_object_id(git, "commit", commit, "tree", tag)


def shorten_match(line: str) -> str:
    match = GREP_MATCH.match(line)
    place, text = (match.group(1), match.group(2)) if match else ("", line)
    return place + (text if len(text) <= MAX_LINE_CHARS else text[:MAX_LINE_CHARS] + "...")


def grep_evidence(stdout: str, commit: str) -> list:
    prefix = f"{commit}:"
    lines = [line[len(prefix):] if line.startswith(prefix) else line for line in text_lines(stdout)]
    shown = [shorten_match(line) for line in lines]
    if len(shown) > MAX_EVIDENCE_LINES:
        return shown[:MAX_EVIDENCE_LINES] + [f"... and {len(shown) - MAX_EVIDENCE_LINES} more lines"]
    return shown


def failure_check(tag: str, commit: str, failure: GitFailure, evidence: list = ()) -> TagCheck:
    result = INCOMPLETE_CLONE if failure.missing_objects else GIT_ERROR
    return TagCheck(tag, commit, result, [failure.summary(), *evidence])


def split_diagnostics(stderr: str):
    problems, warnings = [], []
    for line in text_lines(stderr):
        failed = line.startswith(FAILURE_PREFIXES) or any(sign in line.lower() for sign in MISSING_OBJECT_SIGNS)
        (problems if failed else warnings).append(line)
    return problems, warnings


def check_tag(git: ReadOnlyGit, tag: str, commit: str, key: str) -> TagCheck:
    try:
        tree = root_tree(git, tag, commit)
        if not git.has_object(tree):
            return TagCheck(tag, commit, INCOMPLETE_CLONE, [f"tree {tree[:10]} of {tag} is not in the clone"])
        listed = git.output("ls-tree", "-d", "--name-only", commit, "--", SEARCHED_DIR).split()
        if SEARCHED_DIR not in listed:
            return TagCheck(tag, commit, GIT_ERROR, [f"{SEARCHED_DIR}/ is not a directory at {tag}"])
        found = git.run(
            "grep", "-n", "-I", "-F", "-w", "--no-color", "-e", key, commit, "--", SEARCHED_DIR,
            allowed_codes=(0, 1, 128),
        )
    except GitFailure as failure:
        return failure_check(tag, commit, failure)
    problems, warnings = split_diagnostics(found.stderr)
    if problems or found.returncode not in (0, 1):
        unread = GitFailure(["grep"], found.returncode, "\n".join(problems or warnings))
        return failure_check(tag, commit, unread, grep_evidence(found.stdout, commit))
    if found.returncode == 0:
        return TagCheck(tag, commit, FOUND, grep_evidence(found.stdout, commit) + warnings)
    absent = f"no exact match of {key} under {SEARCHED_DIR}/ at {commit[:10]}"
    return TagCheck(tag, commit, ABSENT, [absent, *warnings])


def read_tag(git: ReadOnlyGit, tag: str, target: str, key: str) -> TagCheck:
    try:
        commit = resolve_commit(git, tag, target)
    except GitFailure as failure:
        return failure_check(tag, "", failure)
    return check_tag(git, tag, commit, key)


def reference_problem(git: ReadOnlyGit, refs: list, reference: str):
    target = dict(refs).get(f"refs/tags/{reference}")
    if target is None:
        return INCOMPLETE_CLONE, (f"tag {reference} is not in the clone, so tags between it and the newer ones "
                                  "may be missing too: fetch the tags first")
    try:
        resolve_commit(git, reference, target)
    except UnreadableTag as unreadable:
        return INCOMPLETE_CLONE, f"tag {reference} does not lead to a commit in the clone ({unreadable})"
    except GitFailure as failure:
        result = INCOMPLETE_CLONE if failure.missing_objects else GIT_ERROR
        return result, f"tag {reference} could not be read: {failure.summary()}"
    return None


def ambiguous_newer(ignored: list) -> list:
    return [skipped["tag"] for skipped in ignored if skipped["reason"].startswith("ambiguous")]


def overall_result(checks: list, ambiguous: list, unusable_reference, unreadable_refs: list) -> str:
    results = {check.result for check in checks}
    if unusable_reference:
        results.add(unusable_reference[0])
    if unreadable_refs:
        results.add(GIT_ERROR)
    if ambiguous:
        results.add(AMBIGUOUS_TAGS)
    for result in RESULT_PRIORITY:
        if result in results:
            return result
    return CHECKED if checks else NO_NEW_TAG


def overall_evidence(report: Report, ambiguous: list, unusable_reference, unreadable_refs: list) -> list:
    evidence = list(unreadable_refs)
    if unusable_reference:
        evidence.append(unusable_reference[1])
    if ambiguous:
        evidence.append(f"newer stable tags not read because they are ambiguous: {', '.join(ambiguous)}")
    if not report.tags and not evidence:
        evidence.append(f"no stable tag newer than {report.reference}")
    return evidence


def check_release_key(repo: Path, reference: str, key: str) -> Report:
    reference = tag_name(reference)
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
        root = git.path_output("rev-parse", "--absolute-git-dir" if inside[-1] == "true" else "--show-toplevel")
        if not is_root_of(root, repo):
            report.evidence = [f"{repo} is inside the repository at {root}, not its root: pass the root"]
            return report
        if git.output("rev-parse", "--is-shallow-repository").strip() == "true":
            report.result = INCOMPLETE_CLONE
            report.evidence = ["shallow clone: tags and history may be missing; unshallow it first"]
            return report
        refs, ref_warnings = read_refs(git)
    except GitFailure as failure:
        report.result = INCOMPLETE_CLONE if failure.missing_objects else GIT_ERROR
        report.evidence = [failure.summary()]
        return report

    reference_version = parse_version(reference)
    candidates, report.ignored = classify_tags(refs, reference_version)
    unreadable_refs = [line for line in ref_warnings if hides_a_tag_to_read(line, reference_version)]
    for tag, target in candidates:
        try:
            report.tags.append(read_tag(git, tag, target, key))
        except UnreadableTag as unreadable:
            if unreadable.check:
                report.tags.append(unreadable.check)
            else:
                report.ignored.append(unreadable.ignored)

    ambiguous = ambiguous_newer(report.ignored)
    unusable_reference = reference_problem(git, refs, reference)
    report.result = overall_result(report.tags, ambiguous, unusable_reference, unreadable_refs)
    report.evidence = overall_evidence(report, ambiguous, unusable_reference, unreadable_refs)
    return report


def render_text(report: Report) -> str:
    lines = [f"Clone {report.repo}, reference {report.reference}, key {report.key}", f"Result: {report.result}"]
    lines += [f"  {line}" for line in report.evidence]
    for check in report.tags:
        lines.append(f"{check.tag}  {check.commit[:10] or '-'}  {check.result}")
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
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(json.dumps(asdict(report), indent=2) if args.json else render_text(report))
    return 0 if report.result in (NO_NEW_TAG, CHECKED) else 1


if __name__ == "__main__":
    sys.exit(main())
