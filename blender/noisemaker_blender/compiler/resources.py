"""resources.py -- texture pooling / register allocation.

Faithful port of the reference ``shaders/src/runtime/resources.js``: liveness
analysis + a Linear Scan Register Allocation over the expanded render passes.

The expander assigns every node-local output its own *virtual* texture id
(``node_<n>_out`` and friends). Many of these are short-lived -- written by one
pass, read by the next, then dead. ``allocateResources`` walks the pass timeline
and maps each virtual id to a reusable *physical* slot id (``phys_0``,
``phys_1`` ...), so a downstream pass can write into the slot a now-dead upstream
texture vacated. Globals (``global_*``) are infinite/pre-allocated and never
pooled -- they are simply omitted from the allocation map (the runtime treats an
unmapped id as itself; see ``runtime/graph_loader.Graph.phys``).

This drives the ``allocations`` field of the compiled graph. The slot a virtual
id lands in is parity-critical (the C#/Unity, three.js, etc. ports must agree on
``phys_N``), so the algorithm is reproduced exactly:

  * outputs are *defined* (allocated) at their pass index, reusing the first free
    slot whose last user finished in a *strictly earlier* pass (``availableAfter
    < i``), else minting a fresh ``phys_<count++>``;
  * inputs and outputs are *released* at the pass index that is the END of their lifetime,
    becoming available *after* that pass.

``freeList`` is a plain list used as the reference's array of
``{id, availableAfter}`` records; ``findIndex``/``splice`` are mirrored so the
*first* eligible slot (insertion order) is the one reused -- this ordering is
what makes the emitted ``phys_N`` assignment deterministic and matches every
sibling port.

This module uses only the Python standard library.
"""

from __future__ import annotations

import re


_NODE_OUTPUT = re.compile(r"node_[0-9]+_out")


def _textures(pass_, *fields):
    if not isinstance(pass_, dict):
        return
    for key in fields:
        bindings = pass_.get(key)
        if isinstance(bindings, dict):
            yield from (t for t in bindings.values() if isinstance(t, str) and t)


def _outputs(pass_):
    return _textures(pass_, "outputs", "storageTextures")


def _build_input_aliases(passes):
    written = {tex for pass_ in passes for tex in _outputs(pass_)}
    aliases = {}
    for index, pass_ in enumerate(passes):
        node = pass_.get("nodeId") if isinstance(pass_, dict) else None
        if not node:
            continue
        names = (f"{node}_inputTex", f"{node}_inputColor")
        for tex in _textures(pass_, "inputs"):
            if tex not in names or tex in written or tex in aliases:
                continue
            # The unresolved color input reads the nearest earlier node output.
            for previous in range(index - 1, -1, -1):
                output = next((out for out in _outputs(passes[previous])
                               if isinstance(out, str) and out != f"{node}_out" and _NODE_OUTPUT.fullmatch(out)), None)
                if output is not None:
                    aliases[tex] = output
                    break
    return aliases


def analyze_liveness(passes, *, _aliases=None):
    """Lifetime ``{start, end}`` (pass indices) per virtual texture id.

    Port of ``analyzeLiveness``. Both inputs (read at index i) and outputs
    (written at index i) ``touch`` the texture, widening its [start, end]
    window. ``global_*`` ids are ignored -- they live forever.

    Returns
    -------
    dict
        ``{virtualId: {"start": int, "end": int}}`` in first-seen order.
    """
    aliases = _build_input_aliases(passes) if _aliases is None else _aliases
    lifetime = {}

    def touch(tex_id, index):
        if not tex_id:
            return
        # Ignore globals for liveness analysis (they are infinite).
        if tex_id.startswith("global_"):
            return
        if tex_id not in lifetime:
            lifetime[tex_id] = {"start": index, "end": index}
        else:
            entry = lifetime[tex_id]
            entry["start"] = min(entry["start"], index)
            entry["end"] = max(entry["end"], index)

    for index, pass_ in enumerate(passes):
        for tex in _textures(pass_, "inputs"):
            touch(aliases.get(tex, tex), index)
        for tex in _outputs(pass_):
            touch(tex, index)

    return lifetime


def allocate_resources(passes):
    """Map each virtual texture id to a physical pool slot (``phys_N``).

    Port of ``allocateResources`` -- a Linear Scan Register Allocation walking
    the pass timeline. ``global_*`` ids are never allocated (omitted from the
    result). Returns a plain ``dict`` (the reference returns a ``Map``; the
    caller serialises it to an object) preserving allocation order.

    Returns
    -------
    dict
        ``{virtualId: "phys_N"}`` in allocation (first-define) order.
    """
    aliases = _build_input_aliases(passes)
    lifetime = analyze_liveness(passes, _aliases=aliases)
    allocations = {}
    # freeList: list of {"id": str, "availableAfter": int}.
    free_list = []
    physical_count = 0

    # Simulate the timeline pass by pass.
    for i, pass_ in enumerate(passes):
        # 1. Allocate Outputs (Definitions).
        outputs = list(_outputs(pass_))
        for tex_id in outputs:
            if tex_id.startswith("global_"):
                continue  # Globals are pre-allocated.
            if tex_id in allocations:
                continue

            # Find the first free slot released in a strictly earlier pass.
            # We are currently AT step i, so anything that finished BEFORE i
            # (availableAfter < i) may be reused.
            free_idx = -1
            for idx, item in enumerate(free_list):
                if item["availableAfter"] < i:
                    free_idx = idx
                    break

            if free_idx != -1:
                # Reuse.
                item = free_list.pop(free_idx)
                allocations[tex_id] = item["id"]
            else:
                # Allocate new.
                phys_id = "phys_%d" % physical_count
                physical_count += 1
                allocations[tex_id] = phys_id

        # Release every final use once, including outputs with no later reader.
        touched = dict.fromkeys(aliases.get(t, t) for t in _textures(pass_, "inputs"))
        touched.update(dict.fromkeys(outputs))
        for tex_id in touched:
            if tex_id in allocations and lifetime[tex_id]["end"] == i:
                free_list.append({"id": allocations[tex_id], "availableAfter": i})

    return allocations
