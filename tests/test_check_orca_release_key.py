"""scripts/check_orca_release_key.py against throwaway local repositories: no network, no OrcaSlicer build."""
import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "check_orca_release_key", Path(__file__).resolve().parents[1] / "scripts/check_orca_release_key.py")
crk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(crk)

KEY = "multi_nozzle_diameter_mode"
CONFIG = "src/libslic3r/PrintConfig.cpp"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def commit_files(repo, files, message):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def tag(repo, name, annotated=False):
    if annotated:
        git(repo, "tag", "-a", name, "-m", name)
    else:
        git(repo, "tag", name)


@pytest.fixture
def orca(tmp_path):
    repo = tmp_path / "orca"
    repo.mkdir()
    git(repo, "init", "-q", "--object-format=sha1", "-b", "main")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "test")
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "tag.gpgsign", "false")
    commit_files(repo, {CONFIG: "def(\"layer_height\");\n"}, "2.5.3")
    tag(repo, "v2.5.3")
    commit_files(repo, {CONFIG: "def(\"layer_height\");\ndef(\"nozzle_diameter\");\n"}, "2.5.4")
    tag(repo, "v2.5.4", annotated=True)
    return repo


def add_release_with_key(repo, name):
    commit_files(repo, {CONFIG: f"def(\"layer_height\");\ndef(\"{KEY}\");\n"}, name)
    tag(repo, name, annotated=True)
    return git(repo, "rev-parse", "HEAD").strip()


def add_release_without_key(repo, name):
    commit_files(repo, {
        CONFIG: f"def(\"layer_height\");\ndef(\"{KEY}_extra\");\n",
        "doc/notes.md": f"{KEY} lands later\n",
    }, name)
    tag(repo, name)
    return git(repo, "rev-parse", "HEAD").strip()


def by_tag(report):
    return {check.tag: check for check in report.tags}


def test_no_new_stable_tag_is_no_change(orca):
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "no_new_tag" and report.tags == []
    assert crk.main(["--repo", str(orca), "--since", "v2.5.4"]) == 0


def test_exact_match_in_src_is_found_with_file_and_line(orca):
    commit = add_release_with_key(orca, "v2.6.0")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    check = by_tag(report)["v2.6.0"]
    assert report.result == "checked"
    assert (check.commit, check.result) == (commit, "found")
    assert check.evidence == [f"{CONFIG}:2:def(\"{KEY}\");"]


def test_key_only_outside_src_or_as_part_of_a_longer_name_is_absent(orca):
    commit = add_release_without_key(orca, "v2.6.0")
    check = by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.6.0"]
    assert (check.commit, check.result) == (commit, "absent")
    assert commit[:10] in check.evidence[0]


def test_old_versions_release_candidates_and_own_builds_are_left_out(orca):
    add_release_with_key(orca, "v2.6.0-rc")
    tag(orca, "erik-v2.6.0-mcp.1")
    tag(orca, "v2.5.4-beta")
    add_release_without_key(orca, "v2.6.0")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert [check.tag for check in report.tags] == ["v2.6.0"]
    assert report.ignored == [{"tag": "v2.6.0-rc", "reason": "not a stable release tag"}]
    assert by_tag(report)["v2.6.0"].result == "absent"


def test_every_newer_stable_tag_is_read_in_version_order(orca):
    add_release_without_key(orca, "v2.6.0")
    add_release_with_key(orca, "v2.10.0")
    report = crk.check_release_key(orca, "2.5.4", KEY)
    assert [(c.tag, c.result) for c in report.tags] == [("v2.6.0", "absent"), ("v2.10.0", "found")]
    assert report.reference == "v2.5.4" and crk.reference_argument("2.5.4") == "v2.5.4"


def test_tag_name_shared_with_a_branch_is_ambiguous_and_skipped(orca):
    add_release_with_key(orca, "v2.6.0")
    git(orca, "branch", "v2.6.0")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "ambiguous_tags" and report.tags == []
    assert report.ignored == [{"tag": "v2.6.0", "reason": "ambiguous: a branch has the same name"}]
    assert "v2.6.0" in report.evidence[0]
    assert crk.main(["--repo", str(orca)]) == 1


def test_tag_pointing_at_a_tree_is_ambiguous_and_skipped(orca):
    tree = git(orca, "rev-parse", "HEAD^{tree}").strip()
    git(orca, "tag", "v2.6.0", tree)
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "ambiguous_tags" and report.tags == []
    assert report.ignored == [{"tag": "v2.6.0", "reason": "ambiguous: points to a tree, not a commit"}]


def test_tag_without_src_is_a_git_error(orca):
    git(orca, "rm", "-q", "-r", "src")
    commit_files(orca, {"README.md": "moved\n"}, "no src")
    tag(orca, "v2.6.0")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "git_error"
    assert by_tag(report)["v2.6.0"].result == "git_error"
    assert crk.main(["--repo", str(orca)]) == 1


def test_path_that_is_not_a_repository_is_a_git_error(tmp_path):
    report = crk.check_release_key(tmp_path, "v2.5.4", KEY)
    assert report.result == "git_error" and report.evidence
    missing = crk.check_release_key(tmp_path / "nowhere", "v2.5.4", KEY)
    assert missing.result == "git_error" and "not a directory" in missing.evidence[0]


def test_clone_without_the_reference_tag_is_incomplete(tmp_path, orca):
    clone = tmp_path / "notags"
    subprocess.run(["git", "clone", "-q", "--no-tags", f"file://{orca}", str(clone)], check=True)
    report = crk.check_release_key(clone, "v2.5.4", KEY)
    assert report.result == "incomplete_clone" and "v2.5.4" in report.evidence[0]


def test_shallow_clone_is_incomplete(tmp_path, orca):
    clone = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{orca}", str(clone)], check=True)
    report = crk.check_release_key(clone, "v2.5.4", KEY)
    assert report.result == "incomplete_clone" and "shallow" in report.evidence[0]


def test_partial_clone_missing_blobs_is_incomplete_and_fetches_nothing(tmp_path, orca):
    add_release_with_key(orca, "v2.6.0")
    clone = tmp_path / "partial"
    subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{orca}", str(clone)],
                   check=True)
    objects_before = git(clone, "count-objects", "-v")
    report = crk.check_release_key(clone, "v2.5.4", KEY)
    assert report.result == "incomplete_clone"
    assert by_tag(report)["v2.6.0"].result == "incomplete_clone"
    assert git(clone, "count-objects", "-v") == objects_before


def test_checkout_and_working_tree_stay_untouched(orca):
    add_release_without_key(orca, "v2.6.0")
    (orca / CONFIG).write_text(f"def(\"{KEY}\");\n")
    head, status = git(orca, "rev-parse", "HEAD"), git(orca, "status", "--porcelain")
    check = by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.6.0"]
    assert check.result == "absent"
    assert (git(orca, "rev-parse", "HEAD"), git(orca, "status", "--porcelain")) == (head, status)


def test_json_report_carries_tag_commit_result_and_evidence(orca, capsys):
    commit = add_release_with_key(orca, "v2.6.0")
    assert crk.main(["--repo", str(orca), "--since", "v2.5.4", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert (doc["result"], doc["reference"], doc["key"]) == ("checked", "v2.5.4", KEY)
    assert doc["tags"] == [{"tag": "v2.6.0", "commit": commit, "result": "found",
                            "evidence": [f"{CONFIG}:2:def(\"{KEY}\");"]}]


def test_text_report_names_each_tag_and_its_result(orca, capsys):
    commit = add_release_without_key(orca, "v2.6.0")
    add_release_with_key(orca, "v2.6.1-rc")
    crk.main(["--repo", str(orca)])
    out = capsys.readouterr().out
    assert f"v2.6.0  {commit[:10]}  absent" in out
    assert "Ignored v2.6.1-rc: not a stable release tag" in out


@pytest.mark.parametrize("args", [["--since", "v2.6"], ["--since", "v2.6.0-rc"], ["--key", "a b"]])
def test_bad_reference_or_key_is_refused(args):
    with pytest.raises(SystemExit) as exc:
        crk.build_parser().parse_args(args)
    assert exc.value.code == 2


def test_missing_reference_tag_is_incomplete_even_with_newer_tags(orca):
    git(orca, "tag", "-d", "v2.5.4")
    add_release_with_key(orca, "v2.7.0")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "incomplete_clone" and "v2.5.4" in report.evidence[0]
    assert by_tag(report)["v2.7.0"].result == "found"
    assert crk.main(["--repo", str(orca)]) == 1


def test_matching_line_that_is_not_utf8_still_gives_a_report(orca):
    (orca / CONFIG).write_bytes(f"def(\"{KEY}\"); // tama\xf1o\n".encode("latin-1"))
    git(orca, "commit", "-q", "-am", "latin-1")
    tag(orca, "v2.6.0")
    check = by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.6.0"]
    assert check.result == "found" and check.evidence[0].startswith(f"{CONFIG}:1:def(")


def test_inherited_git_dir_does_not_replace_the_given_clone(tmp_path, orca, monkeypatch):
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    add_release_with_key(orca, "v2.6.0")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert [(c.tag, c.result) for c in report.tags] == [("v2.6.0", "found")]


def test_match_with_another_blob_missing_is_still_incomplete(tmp_path, orca):
    commit_files(orca, {"src/a.cpp": f"{KEY}\n", "src/b.cpp": "other\n"}, "split")
    tag(orca, "v2.6.0")
    clone = tmp_path / "partial"
    subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{orca}", str(clone)],
                   check=True)
    git(clone, "cat-file", "-p", "v2.6.0:src/a.cpp")
    check = by_tag(crk.check_release_key(clone, "v2.5.4", KEY))["v2.6.0"]
    assert check.result == "incomplete_clone"
    assert check.evidence[0].startswith(("error:", "fatal:"))


def remove_loose_object(repo, name):
    sha = git(repo, "rev-parse", name).strip()
    (repo / ".git" / "objects" / sha[:2] / sha[2:]).unlink()
    return sha


def test_broken_release_candidate_does_not_stop_the_stable_tags(orca):
    add_release_with_key(orca, "v2.6.0-rc")
    remove_loose_object(orca, "refs/tags/v2.6.0-rc")
    add_release_without_key(orca, "v2.6.0")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "checked"
    assert by_tag(report)["v2.6.0"].result == "absent"


def test_stable_tag_whose_object_is_missing_is_incomplete(orca):
    add_release_with_key(orca, "v2.6.0")
    sha = remove_loose_object(orca, "refs/tags/v2.6.0")
    add_release_without_key(orca, "v2.6.1")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "incomplete_clone"
    assert by_tag(report)["v2.6.0"].evidence == [f"object {sha[:10]} of v2.6.0 is not in the clone"]
    assert by_tag(report)["v2.6.1"].result == "absent"


def test_broken_ref_file_of_a_newer_tag_is_a_git_error(orca):
    add_release_without_key(orca, "v2.6.0")
    git(orca, "pack-refs", "--all")
    (orca / ".git/refs/tags").mkdir(parents=True, exist_ok=True)
    (orca / ".git/refs/tags/v2.7.0").write_text("not a sha\n")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "git_error"
    assert any("refs/tags/v2.7.0" in line for line in report.evidence)


def test_broken_ref_file_of_an_old_tag_does_not_matter(orca):
    (orca / ".git/refs/tags/v2.4.0").write_text("not a sha\n")
    assert crk.check_release_key(orca, "v2.5.4", KEY).result == "no_new_tag"


def test_benign_grep_warnings_keep_the_result():
    problems, warnings = crk.split_diagnostics(
        "warning: Negative patterns are ignored in git attributes\nerror: unable to read 1234\n")
    assert problems == ["error: unable to read 1234"]
    assert warnings == ["warning: Negative patterns are ignored in git attributes"]


def test_text_report_survives_a_console_that_cannot_encode_it(orca, monkeypatch):
    (orca / CONFIG).write_bytes(f"def(\"{KEY}\"); // \u4e2d\u6587\n".encode("utf-8"))
    git(orca, "commit", "-q", "-am", "cjk")
    tag(orca, "v2.6.0")
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    assert crk.main(["--repo", str(orca)]) == 0
    sys.stdout.flush()
    assert b"v2.6.0" in raw.getvalue()


def test_no_lazy_download_even_when_the_clone_allows_its_protocol(tmp_path, orca):
    add_release_with_key(orca, "v2.6.0")
    clone = tmp_path / "partial"
    subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{orca}", str(clone)],
                   check=True)
    git(clone, "config", "protocol.file.allow", "always")
    objects_before = git(clone, "count-objects", "-v")
    reader = crk.ReadOnlyGit(clone)
    del reader.env["GIT_NO_LAZY_FETCH"]
    commit = git(clone, "rev-parse", "v2.6.0^{commit}").strip()
    assert crk.check_tag(reader, "v2.6.0", commit, KEY).result == "incomplete_clone"
    assert git(clone, "count-objects", "-v") == objects_before


def test_replace_refs_do_not_change_what_a_tag_holds(orca):
    tagged = add_release_without_key(orca, "v2.6.0")
    other = add_release_with_key(orca, "v2.6.1-rc")
    git(orca, "replace", tagged, other)
    assert by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.6.0"].result == "absent"


def test_reference_is_matched_by_its_exact_tag_name(orca):
    git(orca, "tag", "-d", "v2.5.4")
    git(orca, "tag", "v2.05.4")
    assert crk.check_release_key(orca, "v2.5.4", KEY).result == "incomplete_clone"


def test_long_matching_line_keeps_its_file_and_line_number():
    long_path = "src/" + "d" * 200 + "/PrintConfig.cpp"
    line = crk.shorten_match(f"{long_path}:7:" + "x" * 300)
    assert line.startswith(f"{long_path}:7:") and line.endswith("...")
    assert len(line) == len(f"{long_path}:7:") + crk.MAX_LINE_CHARS + 3


@pytest.mark.parametrize("broken", ["refs/heads/feature", "refs/remotes/origin/feature"])
def test_broken_branch_ref_does_not_stop_the_check(orca, broken):
    add_release_with_key(orca, "v2.6.0")
    (orca / ".git" / broken).parent.mkdir(parents=True, exist_ok=True)
    (orca / ".git" / broken).write_text("not a sha\n")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "checked"
    assert by_tag(report)["v2.6.0"].result == "found"


@pytest.mark.parametrize("broken", ["refs/heads/v2.6.0", "refs/remotes/origin/v2.7.0"])
def test_broken_branch_named_like_a_newer_version_does_not_stop_the_check(orca, broken):
    add_release_with_key(orca, "v2.6.0")
    (orca / ".git" / broken).parent.mkdir(parents=True, exist_ok=True)
    (orca / ".git" / broken).write_text("not a sha\n")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "checked"
    assert by_tag(report)["v2.6.0"].result == "found"


@pytest.mark.parametrize("name", ["v2.6.0\u2028notes", "v2.6.0'notes", "v2.6.0'"])
def test_broken_tag_whose_name_only_starts_with_a_version_does_not_matter(orca, name):
    (orca / ".git/refs/tags" / name).write_text("not a sha\n")
    assert crk.check_release_key(orca, "v2.5.4", KEY).result == "no_new_tag"


@pytest.mark.parametrize("folder", [
    pytest.param("orca ", marks=pytest.mark.skipif(sys.platform == "win32", reason="trailing spaces are dropped")),
    pytest.param(b"orca\xff", marks=pytest.mark.skipif(sys.platform != "linux", reason="byte names")),
])
def test_clone_whose_folder_name_is_unusual_is_read(tmp_path, orca, folder):
    add_release_with_key(orca, "v2.6.0")
    clone = tmp_path / os.fsdecode(folder)
    subprocess.run(["git", "clone", "-q", str(orca), str(clone)], check=True)
    assert crk.check_release_key(clone, "v2.5.4", KEY).result == "checked"


def test_reference_tag_that_git_cannot_read_is_a_git_error(orca):
    sha = git(orca, "rev-parse", "refs/tags/v2.5.4").strip()
    loose = orca / ".git" / "objects" / sha[:2] / sha[2:]
    loose.chmod(0o644)
    loose.write_bytes(b"corrupt")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "git_error" and "v2.5.4" in report.evidence[0]


def test_tag_name_shared_with_a_remote_branch_is_ambiguous_and_skipped(orca):
    add_release_with_key(orca, "v2.6.0")
    git(orca, "update-ref", "refs/remotes/origin/v2.6.0", "HEAD")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "ambiguous_tags" and report.tags == []
    assert report.ignored == [{"tag": "v2.6.0", "reason": "ambiguous: a branch has the same name"}]


def test_subdirectory_of_a_clone_is_refused_and_a_bare_repository_is_read(tmp_path, orca):
    add_release_with_key(orca, "v2.6.0")
    inside = crk.check_release_key(orca / "src", "v2.5.4", KEY)
    assert inside.result == "git_error" and "not its root" in inside.evidence[0] and inside.tags == []
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(orca), str(bare)], check=True)
    assert crk.check_release_key(bare, "v2.5.4", KEY).result == "checked"
    assert crk.check_release_key(bare / "refs", "v2.5.4", KEY).result == "git_error"


def test_tag_whose_root_tree_is_missing_is_incomplete(orca):
    add_release_with_key(orca, "v2.6.0")
    tree = remove_loose_object(orca, "v2.6.0^{tree}")
    check = by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.6.0"]
    assert check.result == "incomplete_clone"
    assert check.evidence == [f"tree {tree[:10]} of v2.6.0 is not in the clone"]


def test_reference_tag_whose_object_is_missing_is_incomplete(orca):
    add_release_with_key(orca, "v2.6.0")
    sha = remove_loose_object(orca, "refs/tags/v2.5.4")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "incomplete_clone"
    assert "v2.5.4" in report.evidence[0] and sha[:10] in report.evidence[0]
    assert by_tag(report)["v2.6.0"].result == "found"


def write_raw_object(repo, kind, content):
    written = subprocess.run(["git", "-C", str(repo), "hash-object", "--literally", "-t", kind, "-w", "--stdin"],
                             input=content.encode(), check=True, capture_output=True)
    return written.stdout.decode().strip()


def point_tag_at(repo, name, sha):
    (repo / ".git/refs/tags" / name).write_text(f"{sha}\n")


def tag_object_pointing_at(repo, name, target):
    return write_raw_object(repo, "tag", f"object {target}\ntype commit\ntag {name}\n"
                                         "tagger test <test@example.invalid> 0 +0000\n\nbroken\n")


@pytest.mark.parametrize("target", ["HEAD", "main", "c0ffee", "g" * 40, "a" * 64, "a" * 39])
def test_tag_whose_object_header_is_not_a_full_id_is_a_git_error(orca, target):
    add_release_with_key(orca, "v2.6.0")
    broken = tag_object_pointing_at(orca, "v2.7.0", target)
    point_tag_at(orca, "v2.7.0", broken)
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "git_error"
    assert by_tag(report)["v2.7.0"].evidence == [f"tag {broken[:10]} of v2.7.0 has a malformed object header"]
    assert by_tag(report)["v2.6.0"].result == "found"


def test_reference_tag_whose_object_header_is_not_a_full_id_is_a_git_error(orca):
    add_release_with_key(orca, "v2.6.0")
    broken = tag_object_pointing_at(orca, "v2.5.4", "HEAD")
    point_tag_at(orca, "v2.5.4", broken)
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "git_error"
    assert report.evidence[0] == f"tag v2.5.4 could not be read: tag {broken[:10]} of v2.5.4 has a malformed object header"


@pytest.mark.parametrize("header", [
    "tree nothex", f"tree {EMPTY_TREE}0", f"tree {EMPTY_TREE}" + "0" * 24, f"tree {EMPTY_TREE}\rjunk", "parent " + "a" * 40,
])
def test_commit_whose_tree_header_is_malformed_is_a_git_error_not_an_incomplete_clone(orca, header):
    broken = write_raw_object(orca, "commit", f"{header}\nauthor test <test@example.invalid> 0 +0000\n"
                                              "committer test <test@example.invalid> 0 +0000\n\nbroken\n")
    point_tag_at(orca, "v2.6.0", broken)
    check = by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.6.0"]
    assert check.result == "git_error"
    assert check.evidence == [f"commit {broken[:10]} of v2.6.0 has a malformed tree header"]


def test_tag_whose_object_header_hides_a_carriage_return_is_a_git_error(orca):
    commit = add_release_with_key(orca, "v2.6.0")
    broken = tag_object_pointing_at(orca, "v2.7.0", f"{commit}\rjunk")
    point_tag_at(orca, "v2.7.0", broken)
    assert by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.7.0"].result == "git_error"


@pytest.mark.parametrize("kind, header", [("tag", "object"), ("commit", "tree")])
def test_object_that_ends_right_after_its_first_header_is_a_git_error(orca, kind, header):
    commit = add_release_with_key(orca, "v2.6.0")
    tree = git(orca, "rev-parse", "HEAD^{tree}").strip()
    broken = write_raw_object(orca, kind, f"{header} {commit if kind == 'tag' else tree}")
    point_tag_at(orca, "v2.7.0", broken)
    check = by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.7.0"]
    assert check.result == "git_error"
    assert check.evidence == [f"{kind} {broken[:10]} of v2.7.0 has a malformed {header} header"]


def test_tag_whose_object_header_is_in_upper_case_hex_is_followed(orca):
    commit = add_release_with_key(orca, "v2.6.0")
    point_tag_at(orca, "v2.7.0", tag_object_pointing_at(orca, "v2.7.0", commit.upper()))
    check = by_tag(crk.check_release_key(orca, "v2.5.4", KEY))["v2.7.0"]
    assert (check.commit, check.result) == (commit, "found")


def test_sha256_tag_whose_object_header_is_a_sha1_length_prefix_is_a_git_error(tmp_path):
    repo = tmp_path / "orca256"
    repo.mkdir()
    git(repo, "init", "-q", "--object-format=sha256", "-b", "main")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "test")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "tag.gpgsign", "false")
    commit_files(repo, {CONFIG: "def(\"layer_height\");\n"}, "2.5.4")
    tag(repo, "v2.5.4", annotated=True)
    commit = add_release_with_key(repo, "v2.6.0")
    broken = tag_object_pointing_at(repo, "v2.7.0", commit[:40])
    point_tag_at(repo, "v2.7.0", broken)
    report = crk.check_release_key(repo, "v2.5.4", KEY)
    assert by_tag(report)["v2.6.0"].result == "found"
    assert by_tag(report)["v2.7.0"].evidence == [f"tag {broken[:10]} of v2.7.0 has a malformed object header"]


def test_branch_name_with_a_line_separator_is_read_as_one_ref(orca):
    add_release_with_key(orca, "v2.6.0")
    git(orca, "branch", "v2.6.0\u2028notes")
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "checked"
    assert by_tag(report)["v2.6.0"].result == "found"


def test_chain_of_ten_annotated_tags_is_followed_to_its_commit(orca):
    commit = commit_files(orca, {CONFIG: f"def(\"{KEY}\");\n"}, "2.6.0")
    target = "HEAD"
    for link in range(1, 10):
        git(orca, "tag", "-a", f"chain-{link}", "-m", f"chain {link}", target)
        target = f"chain-{link}"
    git(orca, "tag", "-a", "v2.6.0", "-m", "v2.6.0", target)
    report = crk.check_release_key(orca, "v2.5.4", KEY)
    assert report.result == "checked" and report.ignored == []
    assert (by_tag(report)["v2.6.0"].commit, by_tag(report)["v2.6.0"].result) == (commit, "found")


FIRST_TAG, SECOND_TAG = "a" * 40, "b" * 40


class LoopingTags:
    def has_object(self, name):
        return True

    def output(self, *args):
        return "tag\n"

    def run(self, *args, raw=False):
        linked = SECOND_TAG if args[-1] == FIRST_TAG else FIRST_TAG
        return subprocess.CompletedProcess(args, 0, f"object {linked}\ntype tag\n".encode(), b"")


def test_chain_of_tags_that_loops_is_ambiguous():
    with pytest.raises(crk.UnreadableTag) as unreadable:
        crk.resolve_commit(LoopingTags(), "v2.6.0", FIRST_TAG)
    assert unreadable.value.ignored == {"tag": "v2.6.0", "reason": "ambiguous: its chain of tags loops"}


MATCHED_COMMIT = "c0ffee" * 6 + "c0ff"


class GrepWithAMissingBlob:
    def __init__(self, returncode):
        self.returncode = returncode

    def has_object(self, name):
        return True

    def output(self, *args):
        return "src\n"

    def run(self, *args, allowed_codes=(0,), raw=False):
        if args[0] == "cat-file":
            return subprocess.CompletedProcess(args, 0, f"tree {EMPTY_TREE}\nauthor test\n".encode(), b"")
        if self.returncode not in allowed_codes:
            raise crk.GitFailure(list(args), self.returncode, "error: unable to read 1234abcd\n")
        return subprocess.CompletedProcess(args, self.returncode, f"{MATCHED_COMMIT}:src/a.cpp:3:{KEY}\n",
                                           "error: unable to read 1234abcd\n")


@pytest.mark.parametrize("returncode", [0, 128])
def test_match_next_to_a_missing_object_keeps_the_diagnostic_and_the_line(returncode):
    check = crk.check_tag(GrepWithAMissingBlob(returncode), "v2.6.0", MATCHED_COMMIT, KEY)
    assert check.result == "incomplete_clone"
    assert check.evidence == ["error: unable to read 1234abcd", f"src/a.cpp:3:{KEY}"]
