# Source and attribution

This collection draws on the [LLVM Project](https://github.com/llvm/llvm-project). The original LLVM contributors and PR authors retain credit for their work. Each case records the PR, file paths, commit IDs, test blob IDs and source URLs in its `metadata.json`. The [manifest](https://github.com/hunterhhunter/LLVM-Opt-Mini/blob/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030/manifest.json) maps IDs to those directories.

- `patch.diff` contains the upstream unified diff for the case's primary C++ file. Other files in the PR have been omitted. Use the pinned comparison URL for the full change.
- `head.checks.txt` and `earlier.checks.txt` retain selected upstream test directives and the relevant function. Other definitions and surrounding material have been omitted. An explanatory header has been added.
- `source.ll` is an adaptation of the upstream test. The function and local names have been normalized, comments removed, and relevant declarations, layout, metadata or attributes retained. The smaller probe functions were reconstructed to illustrate a proposed rule and a boundary condition.
- The [license text](LICENSE) was copied from [llvm/LICENSE.TXT](https://github.com/llvm/llvm-project/blob/7564cffdad802e80a595b2b3ce032fab7656df35/llvm/LICENSE.TXT). It includes the Apache License 2.0 with LLVM Exceptions and LLVM's historical notices. The source references above identify the upstream materials covered by that text.

LLVM-Opt-Mini is independently maintained. Inclusion of a proposed patch does not imply approval or endorsement by its authors or the LLVM Project.

## Release comparisons and derived examples

The release backports modify files from [llvmorg-23.1.8](https://github.com/llvm/llvm-project/tree/llvmorg-23.1.8). Each case identifies its upstream PR. The `release.diff` and `prerequisite.diff` files contain local ports of those changes and surrounding LLVM code. IC-005 also draws on the remainder tracking in [LLVM PR 221509](https://github.com/llvm/llvm-project/pull/221509). The specific edits and scope are described in [the methodology](https://github.com/hunterhhunter/LLVM-Opt-Mini/blob/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030/docs/methodology.md).

Reference and control IR, Alive2 translations, search inputs, machine-readable exports and compiler output derive from the identified LLVM examples. These files include changes to names, operands, function bodies, target settings or IR syntax for the experiments. Keep this notice and the accompanying [license](LICENSE) when redistributing the data.
