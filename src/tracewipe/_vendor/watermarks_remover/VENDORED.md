# watermarks-remover (bundled)

This folder contains unmodified files from
[watermarks-remover](https://github.com/guillaumemeyer/watermarks-remover),
distributed under the MIT License. The license text is in `LICENSE`.

| Field | Value |
|-------|-------|
| Release | v0.7.0 |
| Commit | `321d93d2efd6a8b26915c5eb5193d9d1701e2c4b` |

| File | Upstream path | SHA-256 |
|------|---------------|---------|
| `image_meta.py` | `service/scripts/image_meta.py` | `bd5d9f19f370749f91f4058851ace4e5e9cfc6da721a821d0f002e23154113a2` |
| `common.py` | `service/scripts/common.py` | `8af6dbea2e1f4bfa6cc5e3ff527305a3fb5a8186d45ad432207887b4dd5df75e` |
| `container_meta.py` | `service/scripts/container_meta.py` | `749cb3216a98b673ea8744fdb52231f3d7c18089f5448a1ef08e4ae44252bcc5` |
| `LICENSE` | `LICENSE` | `7b238ac3774945dae85fad6e83819b43f7d5f48c181ecb4d005e5e91fe7e0ec1` |

`tracewipe.detect.load_repo()` imports `image_meta`, which imports `common`.
`tracewipe.svg` imports `container_meta` for SVG files, and `container_meta`
imports `common` and `image_meta`. All three modules depend only on the
Python standard library. The bundled copy is used unless another
installation is given with `--repo` or the `WATERMARKS_REMOVER_DIR`
environment variable.

The files are kept identical to the upstream release so they can be replaced
directly when updating.

## Updating

1. Select an upstream release and review the changes to
   `service/scripts/image_meta.py`, `service/scripts/common.py` and
   `service/scripts/container_meta.py` since the commit listed above.
2. Copy the three modules and `LICENSE` from the release tag into this
   folder.
3. Check the imports in `image_meta.py` and `container_meta.py`. If either
   imports any other upstream module, copy that module into this folder as
   well.
4. Update the release, commit and SHA-256 values in the tables above and in
   `THIRD_PARTY_NOTICES.md`.
5. Run the test suite from the project root: `python -m pytest`.
