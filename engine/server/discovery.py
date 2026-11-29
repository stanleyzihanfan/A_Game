"""
Mod and modpack discovery.

Walks the mods directory recursively and returns the mods that should actually
load. Both the server mod loader and the client asset server use this module —
the server to import mod backends, the client asset server to find
``client_preload_js`` scripts. Sharing one walk is deliberate: a second,
independently written discovery pass is exactly how preload scripts inside a
modpack silently stop being injected.

Layout rules
------------
The mods directory contains *entries*. An entry is a folder with a
``manifest.json`` whose contents decide what it is:

- a **modpack** — the manifest has a ``modpackID`` field and a ``recurse`` list.
  It is a container only: it never loads, it is never returned, and it is
  never streamed to a client. ``recurse`` lists subdirectories (relative to the
  pack folder) whose contents are themselves entries — mods or further packs.
- a **mod** — the manifest has a ``modID``. It is what ``load_mods`` imports
  and what the client evaluates.

``recurse`` defaults to ``["."]`` when omitted, i.e. every immediate child
directory of the pack, which is the common case and keeps the field optional.
An explicit list is for packs that want to hide some subdirectories. ``"."``
in an explicit list means "this pack's own folder, one level down".

Disabling
---------
``"enabled": false`` on a **modpack** ends that branch of the recursion
immediately: nothing beneath it is discovered, and no error is reported for
contents that are present but deliberately switched off. There is no cascade
to compute and no ancestry bookkeeping — recursion simply never descends.

On a single **mod**, ``enabled: false`` is handled after discovery by the
caller (the server loader and the preload scanner both inspect it), because a
disabled mod still has to be known to the duplicate check.

Errors
------
A ``modID`` declared twice is a hard error: sharing a modID between two packs
or between a pack and a loose folder is almost always an accident, and a
modpack should be reproducible. Later entries do not silently win. Cyclic
``recurse`` paths (a pack listing an ancestor) are detected and reported rather
than recursed into.
"""
import os, json

# Manifest fields that identify an entry.
MODPACK_ID_FIELD = "modpackID"
MOD_ID_FIELD = "modID"


class ModpackError(Exception):
    """Raised when the mods directory cannot be resolved into a valid mod set.

    Covers duplicate modIDs and cyclic ``recurse`` paths. Discovery is fatal
    rather than warn-and-skip because a broken pack tree means the set of
    loaded mods is not what the author intended, and silently loading *some*
    of a pack is worse than refusing to start.
    """


def read_manifest(folder):
    """Read and parse ``<folder>/manifest.json``.

    :param folder: Absolute path to a candidate entry folder
    :return: (manifest dict, None) on success, or (None, reason string)
    """
    manifest_path = os.path.join(folder, "manifest.json")
    if not os.path.isfile(manifest_path):
        return None, "no manifest.json"
    try:
        with open(manifest_path, "r") as f:
            manifest = json.load(f)
    except json.JSONDecodeError as e:
        return None, f"manifest.json is not valid JSON ({e})"
    except OSError as e:
        return None, f"manifest.json could not be read ({e})"
    if not isinstance(manifest, dict):
        return None, "manifest.json must contain a JSON object"
    return manifest, None


def is_modpack(manifest):
    """Return True if a manifest describes a modpack rather than a mod.

    The discriminator is the presence of ``modpackID``. A manifest with both
    ``modpackID`` and ``modID`` is malformed — a container cannot also be a
    mod — and callers reject it rather than guessing which was meant.
    """
    return bool(manifest) and MODPACK_ID_FIELD in manifest


def _entry_label(manifest, folder):
    """Human-readable label for messages: the entry's id, else its folder name."""
    eid = manifest.get(MODPACK_ID_FIELD) or manifest.get(MOD_ID_FIELD) or os.path.basename(folder)
    return eid


def _normalize_recurse(pack, folder, warnings):
    """Return the list of subdirectory names a pack recurses into.

    Omitted/empty ``recurse`` defaults to ``["."]``. Entries are validated to be
    plain relative directory names — no absolute paths, no ``..`` escapes.

    :param pack: The pack's manifest dict
    :param folder: The pack's absolute folder (for messages)
    :param warnings: List to append non-fatal warnings to
    :return: list of validated relative names
    """
    raw = pack.get("recurse")
    label = _entry_label(pack, folder)
    if raw is None:
        return ["."]
    if not isinstance(raw, list):
        warnings.append(f"modpack '{label}': 'recurse' must be a list, treating it as the default [\".\"]")
        return ["."]
    if not raw:
        # An explicitly empty list means the pack contributes nothing; that is
        # a legitimate way to ship a pack with everything temporarily removed.
        return []
    result = []
    for name in raw:
        if not isinstance(name, str) or not name.strip():
            warnings.append(f"modpack '{label}': ignoring invalid 'recurse' entry {name!r}")
            continue
        name = name.strip()
        # Reject escapes: recurse entries are relative names, never paths out of
        # the pack. "." is allowed and means the pack folder's own children.
        if os.path.isabs(name) or os.path.normpath(name).startswith(".."):
            warnings.append(f"modpack '{label}': ignoring 'recurse' entry {name!r} (must stay inside the pack)")
            continue
        result.append(name)
    return result


def discover_entries(mods_dir):
    """Walk `mods_dir` recursively and classify every entry found.

    Returns ``(mods, packs, warnings)`` where ``mods`` is a list of
    ``(manifest, abs_path)`` pairs — only actual mods, never modpack manifests
    — and ``packs`` is the list of pack folders that contributed.

    Duplicate modIDs raise :class:`ModpackError`. A cyclic ``recurse`` path is
    reported as a warning and skipped; it is a config mistake, not a reason to
    refuse the whole mod set.

    :param mods_dir: Absolute path to the mods directory
    :return: (list of (manifest, path), list of pack paths, list of warnings)
    :raises ModpackError: on duplicate modID or a malformed entry
    """
    mods = []
    packs = []
    warnings = []
    # modID -> absolute folder that first declared it, for the duplicate report.
    seen = {}

    def add_mod(manifest, folder):
        mod_id = manifest.get(MOD_ID_FIELD)
        if not isinstance(mod_id, str) or not mod_id.strip():
            raise ModpackError(f"'{folder}' has no valid '{MOD_ID_FIELD}' in its manifest")
        mod_id = mod_id.strip()
        if mod_id in seen:
            raise ModpackError(
                f"modID '{mod_id}' is declared twice:\n"
                f"    {seen[mod_id]}\n"
                f"    {folder}\n"
                f"  A modID must be unique across the whole mods tree, including "
                f"across modpacks. Rename one of them, or disable one."
            )
        seen[mod_id] = folder
        mods.append((manifest, folder))

    def walk(folder, visited, depth):
        """Discover the entries directly inside `folder`."""
        if depth > 32:
            warnings.append(f"modpack nesting exceeded 32 levels at '{folder}', stopping")
            return
        try:
            names = sorted(os.listdir(folder))
        except OSError as e:
            warnings.append(f"could not list '{folder}' ({e})")
            return
        for name in names:
            entry = os.path.join(folder, name)
            if not os.path.isdir(entry):
                continue
            collect_entry(entry, visited, depth)

    def collect_entry(entry, visited, depth):
        """Classify one candidate entry folder: mod, modpack, or nothing."""
        manifest, reason = read_manifest(entry)
        if manifest is None:
            # Folders without a manifest are not entries and are skipped
            # silently — a mods directory is allowed to hold stray files.
            return
        if not manifest.get("enabled", True):
            # A disabled mod is still subject to the duplicate check, so it is
            # recorded and returned; the caller filters it from loading.
            if is_modpack(manifest):
                # Disabled pack: end this branch of the recursion right here.
                return
            add_mod(manifest, entry)
            return
        if is_modpack(manifest):
            if MOD_ID_FIELD in manifest:
                raise ModpackError(
                    f"'{entry}' declares both '{MODPACK_ID_FIELD}' and '{MOD_ID_FIELD}'; "
                    f"a folder is either a modpack (container) or a mod, not both."
                )
            recurse_into_pack(manifest, entry, visited, depth)
            return
        add_mod(manifest, entry)

    def recurse_into_pack(pack, folder, visited, depth):
        """Descend into a modpack's `recurse` directories."""
        real = os.path.realpath(folder)
        if real in visited:
            warnings.append(f"modpack '{_entry_label(pack, folder)}': cyclic 'recurse' path at '{folder}', skipping")
            return
        visited.add(real)
        packs.append(folder)
        for name in _normalize_recurse(pack, folder, warnings):
            target = os.path.join(folder, name)
            if not os.path.isdir(target):
                warnings.append(f"modpack '{_entry_label(pack, folder)}': 'recurse' entry '{name}' is not a directory")
                continue
            if name == ".":
                # "." means the pack's own children, one level down.
                walk(target, visited, depth + 1)
            else:
                # A named recurse entry is itself an entry (mod or nested pack).
                collect_entry(target, visited, depth + 1)
        visited.discard(real)

    if not os.path.isdir(mods_dir):
        return mods, packs, warnings

    root_visited = set()
    walk(mods_dir, root_visited, 0)
    return mods, packs, warnings
