# The ErikAnswer fork

This repository is a fork of [MaxEllis/orcaslicer-mcp](https://github.com/MaxEllis/orcaslicer-mcp). It is
installed from its git tags (`vX.Y.Z-erik.N`) and publishes nowhere: not to PyPI, the MCP registry, OrcaCloud,
LobeHub, Glama or GitHub releases.

## What still names upstream, and why

The package on PyPI, the OrcaSlicer MCP plugin on OrcaCloud and the listings are MaxEllis's, so the text that
points at them is correct and stays as upstream wrote it:

- `README.md`, `pyproject.toml`, `.claude-plugin/`, `.github/FUNDING.yml`, `plugin/` and `docs/` (except this
  file, which exists only in the fork).
- `packaging/lhm.plugin.json` and `packaging/mcpb/manifest.json`. Nothing here publishes them; tests read both,
  and `scripts/gen_lhm_tools.py` keeps the `tools` list of the first in step with this fork's tools.
- The notices for the plugin on stock OrcaSlicer (`src/orcaslicer_mcp/plugin_update.py`, `plugin_text.py`,
  `errors.py`). The plugin is released only upstream, and these notices never appear with the fork build.

  `LATEST_PLUGIN_VERSION` follows the plugin file in this fork, so it can run ahead of what upstream has
  released (0.2.4 here while upstream and OrcaCloud still ship 0.2.3). Until upstream releases that version, a
  stock-OrcaSlicer user of this fork would be told about a plugin the link does not offer yet. This is accepted
  (#1023): nobody runs this fork with the stock plugin, and the gap closes on the next merge from upstream.

Rewriting any of these to name the fork would conflict with every upstream release and point at releases that
do not exist.

## What the fork removes

Everything that publishes: `scripts/cut-release.sh`, `scripts/cut-plugin-release.sh`, the upstream workflows
in `.github/workflows/` (ours, `fork-tests.yml`, only runs the tests), `packaging/server.json`,
`plugin/orcacloud/` and `glama.json`. A merge from upstream brings them back as
conflicts or new files; delete them again. `tests/test_fork_not_published.py` fails while any of them exists.
The test knows these paths by name: when a merge brings a publishing script or manifest under a new name, delete
it and add its path to the list in that test.

## Checking a new OrcaSlicer release for a setting

Before moving the slicer to a new OrcaSlicer version, check whether the stable tags after the version we last
checked bring a setting we are waiting for. Today that is `multi_nozzle_diameter_mode`, the layer height per
nozzle with mixed nozzle diameters (#3205): v2.5.4 (`74449c731f`) does not have it under `src/`.

```bash
git -C ~/source/OrcaSlicer-mcp fetch --tags upstream
python scripts/check_orca_release_key.py --repo ~/source/OrcaSlicer-mcp --since v2.5.4 --json
```

`--key` (default `multi_nozzle_diameter_mode`) looks for another setting, and without `--json` the report is
text.

The script only reads what the clone already holds: no fetch, no checkout, no download of missing objects, so
fetch the tags first. `--repo` must be the root of the clone (or a bare repository), not a folder inside it. It
reads every stable tag `vX.Y.Z` newer than `--since`, following annotated tags down to their commit. The other
tags are skipped in two ways:

- Left out without a mention: tags of versions up to `--since` (stable or not), our `erik-*` builds and any tag
  that does not start with `v` and a version.
- Listed under `ignored`, with the reason: newer `v*` tags that are not a stable release (release candidates,
  betas and the like), and newer stable tags that are not read because they are ambiguous (a local or remote
  branch has the same name, or the tag does not point to a commit).

For each tag it reads it gives the commit, a result and the evidence:

- `found`: an exact match of the key under `src/`, with file and line.
- `absent`: no exact match under `src/` at that commit.
- `git_error`: git failed, or the tag has no `src/`.
- `incomplete_clone`: objects of that tag are missing, as in a partial clone.

The overall result is `incomplete_clone` when any tag is, when the clone is shallow or when the reference tag is
not in it or does not lead to a commit in it (tags between it and the newer ones may be missing too); then
`git_error`, also when a ref that could hide a newer stable tag is broken (a broken branch with another name does
not count); then `ambiguous_tags` when a newer stable tag was not read because a branch has the same name or it
does not point to a commit; otherwise `checked`, or `no_new_tag` when there is no newer stable tag and nothing changes. The exit status is 0 for
`checked` and `no_new_tag` and 1 for the rest.

When the key is `found`, follow #3205: record the tag, commit and evidence on that same task and open a single
isolated validation with made-up 0.4 and 0.6 nozzle profiles (look for an existing one first). When the result
is `checked` and the key is `absent` in every tag, update #3205 with the newest tag as the reference instead of
opening another task, and pass that tag as `--since` next time. With any other result keep the reference as it
is, even if some tags say `absent`: moving it past a tag that was not read would leave that tag out of every
later check. Fix the clone (fetch the tags, the missing objects or the broken ref) and run it again.
