# Pinned OTA source cache

The optional OTA profile uses Monocypher for Ed25519 and SHA-512 and
amosnier/sha-2 for the firmware's SHA-256 checks. The [source lock](sources.json)
pins six C source/header files and both upstream license files. The eight
original files total 160,022 bytes. Keep this public cache separate from
private seeds, signing material, release files and Git checkouts.

## Check an existing cache

Run from the board checkout with Python 3.12. Use a physical directory
outside any checkout, with no symlinks, junctions or hard-linked files.
The default operation only reads the cache and requires no network.

```bash
SOURCES="$HOME/sheng-ota-sources"
python3.12 -I -B scripts/sheng_ota_sources.py "$SOURCES"
```

For an offline transfer, preserve each file's original bytes and place it
under `$SOURCES/<repository>/<revision>/<path>` using the exact case and
paths in the source lock. Keep LF line endings. A lock in the cache has
no effect. The [overlay reader](../scripts/sheng_ota_overlay.py) takes the
same `SOURCES` directory as the final argument of the optional
`--ota-owner PUBLIC_KEY PIN FLOOR SOURCES` build option.

## Optional manual download

Only use this command when public HTTPS access is permitted. The parent
directory must exist. Choose an owner-controlled cache and run the command
as a regular user.

```bash
python3.12 -I -B scripts/sheng_ota_sources.py "$SOURCES" --fetch
```

The tool checks existing files first. For missing files it makes anonymous
GET requests to `https://raw.githubusercontent.com/<repository>/<revision>/<path>`.
It rejects redirects, content transformations and unexpected lengths.
Each file must pass its byte-count and SHA-256 checks before it can appear
under its final name. Existing files are never overwritten. After an
interruption, repeat the same command to recheck completed files and fetch
only the missing ones. If an existing file differs, preserve it for review
and use a fresh cache. Use an offline transfer if the network requires a
proxy or a custom trust configuration.

Neither operation starts a build, invokes a workflow or contacts a tablet.
The offline test `python3.12 -I -B scripts/check-sheng-ota-sources.py`
uses synthetic response bodies. Changes to the reviewed lock also require
review of the inventory and canonical JSON digest in
[the cache checker](../scripts/sheng_ota_sources.py).

## Upstream notices

| Library | License file under `$SOURCES` | Upstream choices |
| --- | --- | --- |
| [Monocypher](https://github.com/LoupVaillant/Monocypher/blob/ab2b16dd619ad5f6979a4fbe69cfa324a6fcc35f/LICENCE.md) | `LoupVaillant/Monocypher/ab2b16dd619ad5f6979a4fbe69cfa324a6fcc35f/LICENCE.md` | BSD-2-Clause or CC0-1.0 |
| [sha-2](https://github.com/amosnier/sha-2/blob/565f65009bdd98267361b17d50cddd7c9beb3e6c/LICENSE.md) | `amosnier/sha-2/565f65009bdd98267361b17d50cddd7c9beb3e6c/LICENSE.md` | Unlicense or 0BSD |

Keep the original notices and both license texts with the distribution
materials. Monocypher's BSD option requires its copyright notices,
conditions and disclaimer in redistributed source and in the documentation
or other materials accompanying binary distributions. Check individual
file notices as well. In particular, `sha-256.c` credits comments and
pseudocode from the Wikipedia SHA-2 article. Preserve that attribution and
review the source notices before distribution.

The overlay adapts includes, type declarations and symbol names for the
target. It does not publish third-party notices automatically. Supply the
notices separately without adding unexpected files to the signed update
catalogue or the three-file bootstrap directory.
