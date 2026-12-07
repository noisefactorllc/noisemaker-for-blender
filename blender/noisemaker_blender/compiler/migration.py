"""migration.py -- 2.x forward-migration entries, alias EOL date, and draw-key helpers.

Ports ``shaders/src/lang/migration-entries.js`` and ``ALIAS_EOL_DATE`` from
``shaders/src/lang/paramAliases.js``:

  * ``ALIAS_EOL_DATE``       -- ``'2028-06-01'``
  * ``MIGRATION_ENTRIES``    -- ordered tuple of revision 1..5 entries
  * ``MIGRATION_REVISION``   -- highest revision among ``MIGRATION_ENTRIES`` (5)
  * ``draw_key_effect_name`` -- first name of an op through rename/merge chains
  * ``draw_key_param_name``  -- first name of an input through its op chain
  * ``moved_effect_target``  -- forward target of a renamed/merged effect
  * ``renamed_input_aliases_for`` -- ``{old: new}`` map of renamed inputs for an op
"""

from __future__ import annotations

ALIAS_EOL_DATE = "2028-06-01"

MIGRATION_ENTRIES: tuple[dict, ...] = (
    {"revision": 1, "kind": "rule", "name": "camera"},
    {"revision": 2, "kind": "rule", "name": "moveEffects"},
    {"revision": 2, "kind": "renameEffect", "from": "classicNoisedeck.cellRefract", "to": "filter.cellRefract"},
    {"revision": 2, "kind": "renameEffect", "from": "classicNoisedeck.coalesce", "to": "mixer.coalesce"},
    {"revision": 2, "kind": "renameEffect", "from": "classicNoisedeck.composite", "to": "mixer.composite"},
    {"revision": 2, "kind": "renameEffect", "from": "classicNoisedeck.kaleido", "to": "filter.kaleido"},
    {"revision": 2, "kind": "renameEffect", "from": "classicNoisedeck.refract", "to": "filter.refract"},
    {"revision": 3, "kind": "rule", "name": "discreteInts"},
    {"revision": 4, "kind": "rule", "name": "inputTextures"},
    {"revision": 4, "kind": "renameParam", "op": "filter.lighting", "from": "heightMap", "to": "heightTex"},
    {"revision": 4, "kind": "renameParam", "op": "filter.parallax", "from": "heightMap", "to": "heightTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.alphaMask", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.applyMode", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.blendMode", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.cellSplit", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.centerMask", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.coalesce", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.composite", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.distortion", "from": "tex", "to": "displacementTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.focusBlur", "from": "tex", "to": "depthTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "source", "to": "baseTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "layer0_tex", "to": "layer0Tex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "layer1_tex", "to": "layer1Tex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "layer2_tex", "to": "layer2Tex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "layer3_tex", "to": "layer3Tex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "layer4_tex", "to": "layer4Tex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "layer5_tex", "to": "layer5Tex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "layer6_tex", "to": "layer6Tex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.mashup", "from": "layer7_tex", "to": "layer7Tex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.patternMix", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.shadow", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.shapeMask", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.split", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.thresholdMix", "from": "tex", "to": "blendTex"},
    {"revision": 4, "kind": "renameParam", "op": "mixer.uvRemap", "from": "tex", "to": "uvTex"},
    {"revision": 4, "kind": "renameParam", "op": "render.pointsBillboardRender", "from": "tex", "to": "spriteTex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.cellularAutomata", "from": "tex", "to": "seedTex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.mnca", "from": "tex", "to": "seedTex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.navierStokes", "from": "tex", "to": "forceTex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.reactionDiffusion", "from": "tex", "to": "seedTex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.remap", "from": "zone0_tex", "to": "zone0Tex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.remap", "from": "zone1_tex", "to": "zone1Tex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.remap", "from": "zone2_tex", "to": "zone2Tex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.remap", "from": "zone3_tex", "to": "zone3Tex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.remap", "from": "zone4_tex", "to": "zone4Tex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.remap", "from": "zone5_tex", "to": "zone5Tex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.remap", "from": "zone6_tex", "to": "zone6Tex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.remap", "from": "zone7_tex", "to": "zone7Tex"},
    {"revision": 4, "kind": "renameParam", "op": "synth.subdivide", "from": "tex", "to": "colorTex"},
    {"revision": 4, "kind": "renameParam", "op": "synth3d.cellularAutomata3d", "from": "source", "to": "seedVol"},
    {"revision": 4, "kind": "renameParam", "op": "synth3d.cellularAutomata3d", "from": "geoSource", "to": "seedGeo"},
    {"revision": 4, "kind": "renameParam", "op": "synth3d.heightmap3d", "from": "tex", "to": "colorTex"},
    {"revision": 4, "kind": "renameParam", "op": "synth3d.reactionDiffusion3d", "from": "source", "to": "seedVol"},
    {"revision": 4, "kind": "renameParam", "op": "synth3d.reactionDiffusion3d", "from": "geoSource", "to": "seedGeo"},
    {"revision": 5, "kind": "rule", "name": "meshAndLitCamera"},
)


def revision_of(entries) -> int:
    """The highest revision among a set of entries, or 0 for none."""
    return max((int(entry["revision"]) for entry in entries), default=0)


MIGRATION_REVISION = revision_of(MIGRATION_ENTRIES)


def _renames_effect(entry: dict) -> bool:
    return entry.get("kind") in ("renameEffect", "mergeEffect")


def _only(entries, predicate):
    found = [entry for entry in entries if predicate(entry)]
    return found[0] if len(found) == 1 else None


def _op_chain(op: str, entries) -> list[str]:
    chain = [op]
    while True:
        name = chain[-1]
        entry = _only(entries, lambda e: _renames_effect(e) and e.get("to") == name)
        if entry is None or entry["from"] in chain:
            return chain
        chain.append(entry["from"])


def draw_key_effect_name(op: str, entries=MIGRATION_ENTRIES) -> str:
    """The first name of an op through rename and merge entries."""
    return _op_chain(op, entries)[-1]


def draw_key_param_name(op: str, param: str, entries=MIGRATION_ENTRIES) -> str:
    """The first name of an input through the rename entries of its op's chain."""
    ops = set(_op_chain(op, entries))
    name = param
    seen = {name}
    while True:
        entry = _only(
            entries,
            lambda e: e.get("kind") == "renameParam" and e.get("op") in ops and e.get("to") == name,
        )
        if entry is None or entry["from"] in seen:
            return name
        name = entry["from"]
        seen.add(name)


def moved_effect_target(op: str, entries=MIGRATION_ENTRIES) -> str | None:
    """Resolve the current op name if ``op`` was renamed or merged forward."""
    current = op
    seen = {current}
    moved = False
    while True:
        entry = _only(entries, lambda e: _renames_effect(e) and e.get("from") == current)
        if entry is None or entry["to"] in seen:
            return current if moved else None
        current = entry["to"]
        seen.add(current)
        moved = True


def renamed_input_aliases_for(op: str, entries=MIGRATION_ENTRIES) -> dict[str, str]:
    """Return ``{old_name: new_name}`` for all renamed inputs on ``op`` (or its chain)."""
    ops = set(_op_chain(op, entries))
    aliases: dict[str, str] = {}
    for entry in entries:
        if entry.get("kind") == "renameParam" and entry.get("op") in ops:
            aliases[entry["from"]] = entry["to"]
    return aliases
