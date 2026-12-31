"""expander.py -- Stage-2 (expand) port of shaders/src/runtime/expander.js.

Expands the Logical Graph (``plans`` from ``compile()``) into a Render Graph
(``passes``). This is a faithful port of the reference ``expand()``; it consumes
the output of :func:`noisemaker_blender.compiler.compile.compile` and the effect
definitions from :mod:`noisemaker_blender.compiler.registry`.

    expand(compilation_result, options=None) -> {
        passes,         # list of pass dicts (the render graph)
        errors,         # list of {message, ...} (empty when clean)
        programs,       # program-name -> shader/program descriptor
        textureSpecs,   # virtual-texture-id -> {width, height, format, is3D?, depth?}
        renderSurface,  # surface name to present (e.g. 'o1'), or None
    }

Parity notes (intentional, do NOT "fix"):

* The reference ``Effect`` constructor silently drops ``outputXyz``/``outputVel``/
  ``outputRgba``/``outputTex``/``externalTexture`` for ``new Effect({...})``
  effects, so the registry's ``points/*`` agent defs OMIT those fields. The
  ``effectDef.outputXyz`` branches below are therefore DEAD for those effects;
  agent/particle state propagates via the pass ``outputs`` (e.g. ``global_xyz``)
  plus the ``createsParticleTextures = effectDef.textures.global_xyz`` scoping
  path (the ``_node_<n>`` / ``_chain_<n>`` suffixing). This is reproduced exactly
  given the omitted fields -- the dead branches are kept verbatim for fidelity.

* In this addon, the normalized effect-definition JSON files carry NO ``shaders``
  key (the GLSL/WGSL source lives in the transpiled shaders, not in the compiler
  metadata). The ``shadersSource`` program-collection branch is therefore inert
  for every catalog effect: ``programs`` ends up containing only the ``blit``
  copy program (registered by inline/final ``write`` blits). Each pass still
  references its variant program name (``node_<n>_<prog>[__DEFINE_value...]``) so
  the downstream assembler can wire the real shader. This matches the goldens.

* Palette ``COLOR`` data is NOT needed here. The expander only wires the
  classicNoisedeck palette *uniforms* (paletteOffset/Amp/Freq/Phase/Mode) via
  :func:`palette_expansion.expand_palette`, which carries the small uniform table
  verbatim from the reference. The actual palette color tables live in the
  shaders, not in the compiler -- the expander never touches them.

stdlib-only and self-contained: imports only sibling compiler modules + stdlib.
"""

from __future__ import annotations

import math
import re

from .registry import get_effect
from .lang_data import STD_ENUMS
from .palette_expansion import expand_palette
from .shaders_pragma import is_legacy_1x_edition

# /^(?:o|vol|geo|xyz|vel|rgba)[0-7]$/
_SURFACE_REF_PATTERN = re.compile(r"^(?:o|vol|geo|xyz|vel|rgba)[0-7]$")
# State/pipeline words that are never a concrete ``write``/``render`` surface.
_RESERVED_SURFACE_NAMES = frozenset(["feedback", "read", "write", "output", "selfTex", "inputTex"])
# /^global_(xyz|vel|rgba|points_trail|life_data|[a-z]+_base_color)$/
_PARTICLE_TEX_PATTERN = re.compile(r"^global_(xyz|vel|rgba|points_trail|life_data|[a-z]+_base_color)$")

# Sentinel distinguishing JS ``undefined`` (missing key) from JS ``null`` (None).
_UNDEFINED = object()


# Surface-arg "kinds" that name a texture rather than carry a scalar value. Used
# in three places to decide whether an arg is a texture binding vs a uniform.
# 'pipeline' is the validator's default-value fallback for a surface global
# whose default (e.g. "inputTex") isn't itself a resolvable surface reference
# (see filter/lighting's heightMap) -- it must be skipped here too, or its
# {"kind":"pipeline",...} dict leaks into pass_obj["uniforms"] as a bogus value.
_TEXTURE_ARG_KINDS = ("temp", "output", "source", "feedback", "vol", "geo", "xyz", "vel", "rgba", "pipeline")

# Compiled control-flow plan type -> DSL keyword (upstream 79c7f089)
_CONTROL_FLOW_KEYWORDS = {
    "Branch": "if",
    "Break": "break",
    "Continue": "continue",
    "Return": "return",
}

_GROUP_OWNER_ROLES = frozenset(["owner", "writer", "host-filled"])

# Built-in cooperating-group fallback for pre-2.x normalized catalog JSONs that
# do not yet carry an explicit `cooperatingGroups` array. Private state names
# such as `global_ca_state` and `global_rd_state` are deliberately excluded so
# unrelated effects never share state by name match alone.
_BUILTIN_COOPERATING_GROUPS = {
    "render.loopBegin": [{"group": "loopAccum", "role": "owner", "resources": {"global_accum": "rw"}}],
    "render.loopEnd": [{"group": "loopAccum", "role": "consumer", "resources": {"global_accum": "rw"}}],
    "render.meshLoader": [{
        "group": "mesh0",
        "role": "host-filled",
        "resources": {
            "global_mesh0_positions": "write",
            "global_mesh0_normals": "write",
            "global_mesh0_uvs": "write",
        },
    }],
    "render.meshRender": [{
        "group": "mesh0",
        "role": "consumer",
        "resources": {
            "global_mesh0_positions": "read",
            "global_mesh0_normals": "read",
            "global_mesh0_uvs": "read",
        },
    }],
    "render.pointsEmit": [{
        "group": "particles",
        "role": "owner",
        "resources": {
            "global_xyz": "rw",
            "global_vel": "rw",
            "global_rgba": "rw",
            "global_points_trail": "rw",
            "global_life_data": "rw",
        },
    }],
    "render.pointsRender": [{
        "group": "particles",
        "role": "consumer",
        "resources": {
            "global_xyz": "read",
            "global_vel": "read",
            "global_rgba": "read",
            "global_points_trail": "rw",
        },
    }],
    "render.pointsBillboardRender": [{
        "group": "particles",
        "role": "consumer",
        "resources": {
            "global_xyz": "read",
            "global_vel": "read",
            "global_rgba": "read",
            "global_points_trail": "rw",
        },
    }],
}


def element_state_key(element_id: str, op: str) -> str:
    """State key for an element with ``_id:``: ``id_<identity>@<op>``."""
    return "id_%s@%s" % (element_id, op)


def element_identity(step: dict) -> str | None:
    """Instance identity of a step with ``_id:`` (or None when absent/duplicate)."""
    if not isinstance(step, dict) or step.get("idDuplicate"):
        return None
    args = step.get("args")
    if not isinstance(args, dict):
        return None
    raw_id = args.get("_id")
    if not isinstance(raw_id, str) or not raw_id:
        return None
    scope = step.get("idScope")
    if isinstance(scope, str) and scope:
        return "%s/%s" % (scope, raw_id)
    return raw_id


def _effective_cooperating_groups(effect_def: dict, op_name: str):
    groups = effect_def.get("cooperatingGroups")
    if isinstance(groups, list):
        return groups
    if isinstance(op_name, str):
        if op_name in _BUILTIN_COOPERATING_GROUPS:
            return _BUILTIN_COOPERATING_GROUPS[op_name]
        if op_name.startswith("points."):
            func_name = op_name.split(".", 1)[1]
            resources = {
                "global_xyz": "rw",
                "global_vel": "rw",
                "global_rgba": "rw",
                "global_points_trail": "rw",
                "global_life_data": "rw",
                "global_%s_base_color" % func_name: "rw",
            }
            return [{
                "group": "particles",
                "role": "modifier",
                "resources": resources,
            }]
    return None


def _find_cooperating_group_resource(effect_def: dict, tex_name: str, op_name: str):
    groups = _effective_cooperating_groups(effect_def, op_name)
    if not isinstance(groups, list):
        return None
    for entry in groups:
        if not isinstance(entry, dict):
            continue
        resources = entry.get("resources")
        if isinstance(resources, dict) and tex_name in resources:
            return {
                "group": entry.get("group"),
                "role": entry.get("role"),
                "resourceRole": resources[tex_name],
            }
    return None


def _collect_chain_cooperating_groups(chain, chain_scope_id):
    groups = {}
    for step in (chain or []):
        if step.get("builtin") or (isinstance(step.get("args"), dict) and step["args"].get("_skip") is True):
            continue
        op_name = step.get("op")
        effect_def = get_effect(op_name) if op_name else None
        if not effect_def:
            continue
        declared = _effective_cooperating_groups(effect_def, op_name)
        if not declared:
            continue
        identity = element_identity(step)
        state_key = element_state_key(identity, op_name) if identity is not None else None
        for entry in declared:
            if not isinstance(entry, dict) or entry.get("group") == "particles":
                continue
            gname = entry.get("group")
            is_owner = entry.get("role") in _GROUP_OWNER_ROLES
            existing = groups.get(gname)
            if existing is None:
                groups[gname] = {
                    "group": gname,
                    "scopeId": state_key if (is_owner and state_key) else chain_scope_id,
                    "ownerStep": step.get("temp") if is_owner else None,
                    "ownerOp": op_name if is_owner else None,
                    "ownerIdentity": identity if is_owner else None,
                    "ownerKey": state_key if is_owner else None,
                }
            elif is_owner and existing["ownerStep"] is None:
                if state_key:
                    existing["scopeId"] = state_key
                existing["ownerStep"] = step.get("temp")
                existing["ownerOp"] = op_name
                existing["ownerIdentity"] = identity
                existing["ownerKey"] = state_key
    return groups


def _is_texture_arg(arg):
    """Port of ``isTextureArg``."""
    return arg is not None and isinstance(arg, dict) and arg.get("kind") in _TEXTURE_ARG_KINDS


def _truthy(value):
    """JS truthiness: ``{}`` and ``[]`` are TRUTHY (non-null objects).

    Differs from Python's bool() for empty containers. Falsy values mirror JS:
    ``None``/``undefined`` sentinel, ``False``, ``0``/``0.0``, and ``""``.
    Notably an empty dict/list is truthy, so ``if (effectDef.globals)`` enters
    even when globals is ``{}`` -- which is observable via the ``uniformSpecs``
    initialization (the reference sets ``pass.uniformSpecs = {}`` for an effect
    whose globals is an empty object).
    """
    if value is _UNDEFINED or value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value != ""
    return True  # dicts, lists, and other objects are truthy (even when empty)


def _is_object_arg(arg):
    """JS ``arg !== null && typeof arg === 'object'`` -> a dict (incl. list)."""
    return arg is not None and isinstance(arg, (dict, list))


def _has_own(obj, key):
    """JS ``Object.prototype.hasOwnProperty.call(obj, key)``."""
    return isinstance(obj, dict) and key in obj


def _get(obj, key, default=_UNDEFINED):
    """JS property read returning the sentinel for a missing key (``undefined``)."""
    if isinstance(obj, dict) and key in obj:
        return obj[key]
    return default


def _defined(value):
    """JS ``value !== undefined`` for our sentinel convention."""
    return value is not _UNDEFINED


def _ensure_blit_program(programs):
    """Register the blit copy program if not already present (verbatim source)."""
    if "blit" in programs:
        return
    programs["blit"] = {
        "fragment": (
            "#version 300 es\n"
            "            precision highp float;\n"
            "            in vec2 v_texCoord;\n"
            "            uniform sampler2D src;\n"
            "            out vec4 fragColor;\n"
            "            void main() {\n"
            "                fragColor = texture(src, v_texCoord);\n"
            "            }"
        ),
        "wgsl": (
            "\n"
            "            struct FragmentInput {\n"
            "                @builtin(position) position: vec4<f32>,\n"
            "                @location(0) uv: vec2<f32>,\n"
            "            }\n"
            "\n"
            "            @group(0) @binding(0) var src: texture_2d<f32>;\n"
            "            @group(0) @binding(1) var srcSampler: sampler;\n"
            "\n"
            "            @fragment\n"
            "            fn main(in: FragmentInput) -> @location(0) vec4<f32> {\n"
            "                let uv = vec2<f32>(in.uv.x, 1.0 - in.uv.y);\n"
            "                return textureSample(src, srcSampler, uv);\n"
            "            }\n"
            "        "
        ),
        "fragmentEntryPoint": "main",
    }


def _register_passthrough(node_id, texture_map, cur, cur3d, cur_geo, cur_xyz, cur_vel, cur_rgba):
    """Register passthrough outputs for a node that doesn't generate passes."""
    if cur:
        texture_map["%s_out" % node_id] = cur
    if cur3d:
        texture_map["%s_out3d" % node_id] = cur3d
    if cur_geo:
        texture_map["%s_outGeo" % node_id] = cur_geo
    if cur_xyz:
        texture_map["%s_outXyz" % node_id] = cur_xyz
    if cur_vel:
        texture_map["%s_outVel" % node_id] = cur_vel
    if cur_rgba:
        texture_map["%s_outRgba" % node_id] = cur_rgba


def _resolve_global_surface_ref(name):
    """Resolve a surface-ref string to a ``global_`` prefixed name."""
    if name == "none":
        return "none"
    if name.startswith("global_"):
        return name
    if _SURFACE_REF_PATTERN.match(name):
        return "global_%s" % name
    return name


def _write_target(plan):
    """Return ``(name, prefix)`` for ``plan.write``, or ``None`` if unusable.

    ``plan.write`` is a bare surface string or a ``{name, kind}`` descriptor.
    Anything else (non-strings, empty/missing names, reserved state words such
    as ``feedback``/``read``/``write``/``output``) is not a concrete surface
    and must not be turned into a ``global_``/``feedback_`` texture.
    """
    write = plan.get("write")
    if isinstance(write, dict):
        name = write.get("name")
        kind = write.get("kind") or "output"
    else:
        name, kind = write, "output"
    if not isinstance(name, str) or not name:
        return None
    if name in _RESERVED_SURFACE_NAMES:
        return None
    return name, ("feedback" if kind == "feedback" else "global")


def _collect_global_texture_users(chain):
    """Find globals deliberately shared by different effects in a chain.

    Port of ``collectGlobalTextureUsers`` (upstream cf95f49c): collects, for
    every ``global_`` texture name any non-builtin, non-skipped step's effect
    references (declared textures, global defaults, output properties and pass
    input/output bindings), the set of distinct effects that name it. A
    texture only one effect in the chain names, and that the effect writes, is
    private per-instance state; textures named by several effects stay
    chain-scoped shared state. Values are sets of ``id(effect_def)`` (JS
    ``Set`` of effect objects).
    """
    users = {}
    effects = {}
    for step in chain or []:
        if not isinstance(step, dict) or step.get("builtin"):
            continue
        step_args = step.get("args")
        if isinstance(step_args, dict) and step_args.get("_skip") is True:
            continue
        effect = get_effect(step.get("op"))
        if not effect:
            continue
        effects.setdefault(id(effect), effect)
    for effect in effects.values():
        refs = list((effect.get("textures") or {}).keys())
        refs.extend((effect.get("textures3d") or {}).keys())
        refs.extend(d.get("default") for d in (effect.get("globals") or {}).values())
        refs.extend(effect.get(key) for key in
                    ("outputTex", "outputTex3d", "outputGeo",
                     "outputXyz", "outputVel", "outputRgba"))
        for pass_def in effect.get("passes") or []:
            refs.extend((pass_def.get("inputs") or {}).values())
            refs.extend((pass_def.get("outputs") or {}).values())
        for ref in refs:
            if not isinstance(ref, str) or not ref.startswith("global_"):
                continue
            users.setdefault(ref, set()).add(id(effect))
    return users


def _resolve_enum(path):
    """Resolve a dotted enum path (e.g. ``channel.r``) to its numeric value.

    Mirrors the reference ``resolveEnum``: walk ``stdEnums`` by dotted parts and
    return the terminal node's ``value`` (or ``None`` if not resolvable). The
    ported ``STD_ENUMS`` stores leaves as ``{"type": "Number", "value": N}``.
    """
    parts = path.split(".")
    node = STD_ENUMS
    for part in parts:
        if isinstance(node, dict) and node.get(part):
            node = node[part]
        else:
            return None
    if isinstance(node, dict) and node.get("value") is not None:
        return node["value"]
    return None


def expand(compilation_result, options=None):
    """Expand the logical graph (``plans``) into render passes. See module docs."""
    if options is None:
        options = {}
    shader_overrides = options.get("shaderOverrides") or {}
    legacy_1x = is_legacy_1x_edition(compilation_result)
    passes = []
    errors = []
    programs = {}
    texture_specs = {}      # nodeId_texName -> {width, height, format, is3D?, depth?}
    element_keys = {}       # id -> {op, key, state}
    step_state_keys = {}    # step.temp -> {op, state, shared?}
    cooperating_bindings = []
    texture_map = {}        # logical_id -> virtual_texture_id
    written_volumes = {}    # exported volume -> source sizing uniform
    read_volumes = {}       # reader sizing scope -> volume and preceding writer
    exported_textures = {}  # exported atlas -> source texture
    last_written_surface = None  # Track the last surface written to

    plans = compilation_result.get("plans") or []

    # 1. Expand each plan into passes
    for plan in plans:
        # Branch, Break, Continue and Return plans have no chain. The parser
        # and validator accept them, but the runtime does not execute them.
        if not isinstance(plan.get("chain"), list):
            keyword = _CONTROL_FLOW_KEYWORDS.get(plan.get("type"), plan.get("type"))
            errors.append({"message": "The runtime does not yet execute control flow ('%s')" % keyword})
            continue
        # Each plan is a chain of effects. Track the "current" output texture as
        # we traverse the chain.
        current_input = None       # 2D pipeline texture
        current_input3d = None     # 3D pipeline texture (for volumetric effects)
        current_input_geo = None   # Geometry buffer texture (normals + depth)
        current_input_xyz = None   # Agent position texture (for particle effects)
        current_input_vel = None   # Agent velocity texture (for particle effects)
        current_input_rgba = None  # Agent color texture (for particle effects)
        last_inline_write_target = None  # Last inline write target (skip redundant final blit)

        # Current particle pipeline scope. When an effect creates particle
        # textures (declares global_xyz), it becomes the scope owner; all global_
        # particle textures get suffixed with this id for isolation.
        current_particle_pipeline_id = None
        current_particle_owner = None
        current_particle_height_tex = None
        current_particle_diffuse_tex = None
        current_particle_field_active = 0
        current_particle_diffuse_active = 0

        # Pipeline uniforms accumulate from upstream effects for downstream use.
        pipeline_uniforms = {}
        chain_scope_id = "chain_%d" % plans.index(plan)
        volume_size_param = "volumeSize_%s" % chain_scope_id
        current_volume_size_param = volume_size_param
        global_texture_users = _collect_global_texture_users(plan.get("chain")) if legacy_1x else {}
        chain_cooperating_groups = {} if legacy_1x else _collect_chain_cooperating_groups(plan.get("chain"), chain_scope_id)
        seen_effects = set()
        seen_private_globals = {}
        size_param_owners = {}  # chain-scoped sizing param -> first node that sizes from it

        chain = plan.get("chain") or []
        for step in chain:
            step_args = step.get("args")  # may be None
            step_builtin = step.get("builtin")
            step_op = step.get("op")
            step_temp = step.get("temp")
            step_from = step.get("from")

            # --- builtin _read: just sets the current input -----------------
            if step_builtin and step_op == "_read":
                tex = _get(step_args, "tex") if isinstance(step_args, dict) else _UNDEFINED
                if _defined(tex) and tex and tex.get("kind") == "output":
                    current_input = "global_%s" % tex.get("name")  # e.g. 'global_o0'
                node_id = "node_%s" % step_temp
                texture_map["%s_out" % node_id] = current_input
                continue

            if step_builtin and step_op == "_read3d":
                tex3d = _get(step_args, "tex3d") if isinstance(step_args, dict) else _UNDEFINED
                geo = _get(step_args, "geo") if isinstance(step_args, dict) else _UNDEFINED
                if _defined(tex3d) and tex3d:
                    if isinstance(tex3d, dict) and (tex3d.get("kind") == "vol" or tex3d.get("type") == "VolRef"):
                        current_input3d = "global_%s" % tex3d.get("name")  # e.g. 'global_vol0'
                    else:
                        current_input3d = (tex3d.get("name") if isinstance(tex3d, dict) else None) or tex3d
                if _defined(geo) and geo:
                    if isinstance(geo, dict) and (geo.get("kind") == "geo" or geo.get("type") == "GeoRef"):
                        current_input_geo = "global_%s" % geo.get("name")  # e.g. 'global_geo0'
                    else:
                        current_input_geo = (geo.get("name") if isinstance(geo, dict) else None) or geo
                # Resolve the producer scope after all plans have been expanded:
                # readers may precede writers to consume the previous frame.
                volume = written_volumes.get(current_input3d)
                if current_input3d:
                    # Preserve the writer visible at this read. A later filter
                    # may rewrite the same surface without becoming its size owner.
                    read_volumes[volume_size_param] = {"surface": current_input3d, "writer": volume}
                    value = volume.get("value") if volume else None
                    pipeline_uniforms["volumeSize"] = 64 if value is None else value
                    pipeline_uniforms[volume_size_param] = pipeline_uniforms["volumeSize"]
                node_id = "node_%s" % step_temp
                if current_input3d:
                    texture_map["%s_out3d" % node_id] = current_input3d
                if current_input_geo:
                    texture_map["%s_outGeo" % node_id] = current_input_geo
                continue

            # --- builtin _write: output to a surface AND pass through --------
            if step_builtin and step_op == "_write":
                tex = _get(step_args, "tex") if isinstance(step_args, dict) else _UNDEFINED
                if _defined(tex) and tex and current_input:
                    if tex.get("name") != "none":
                        target_surface = "global_%s" % tex.get("name")
                        if current_input != target_surface:
                            node_id = "node_%s" % step_temp
                            blit_pass = {
                                "id": "%s_write_blit" % node_id,
                                "program": "blit",
                                "type": "render",
                                "inputs": {"src": current_input},
                                "outputs": {"color": target_surface},
                                "uniforms": {},
                                "nodeId": node_id,
                                "stepIndex": step_temp,
                            }
                            passes.append(blit_pass)
                            _ensure_blit_program(programs)
                            last_written_surface = tex.get("name")
                            last_inline_write_target = {"kind": tex.get("kind"), "name": tex.get("name")}
                    node_id = "node_%s" % step_temp
                    texture_map["%s_out" % node_id] = current_input
                continue

            # --- builtin _write3d: write 3D volume + geometry to surfaces ----
            if step_builtin and step_op == "_write3d":
                tex3d = _get(step_args, "tex3d") if isinstance(step_args, dict) else _UNDEFINED
                geo = _get(step_args, "geo") if isinstance(step_args, dict) else _UNDEFINED
                node_id = "node_%s" % step_temp

                if _defined(tex3d) and tex3d and tex3d.get("name") != "none" and current_input3d:
                    target_vol = "global_%s" % tex3d.get("name")
                    # The export is a copy: freeze the producer's spec now, so a
                    # later re-write of the source surface cannot resize it.
                    if texture_specs.get(current_input3d) is not None:
                        exported_textures.pop(target_vol, None)
                        texture_specs[target_vol] = dict(texture_specs[current_input3d])
                    else:
                        exported_textures[target_vol] = current_input3d
                    if pipeline_uniforms.get("volumeSize", _UNDEFINED) is not _UNDEFINED:
                        written_volumes[target_vol] = {"param": current_volume_size_param,
                                                       "value": pipeline_uniforms["volumeSize"]}
                    if current_input3d != target_vol:
                        blit_pass = {
                            "id": "%s_write3d_vol_blit" % node_id,
                            "program": "blit",
                            "type": "render",
                            "inputs": {"src": current_input3d},
                            "outputs": {"color": target_vol},
                            "uniforms": {},
                            "nodeId": node_id,
                            "stepIndex": step_temp,
                        }
                        passes.append(blit_pass)
                        _ensure_blit_program(programs)

                if _defined(geo) and geo and geo.get("name") != "none" and current_input_geo:
                    target_geo = "global_%s" % geo.get("name")
                    # Same copy semantics as the volume lane above.
                    if texture_specs.get(current_input_geo) is not None:
                        exported_textures.pop(target_geo, None)
                        texture_specs[target_geo] = dict(texture_specs[current_input_geo])
                    else:
                        exported_textures[target_geo] = current_input_geo
                    if current_input_geo != target_geo:
                        geo_blit_pass = {
                            "id": "%s_write3d_geo_blit" % node_id,
                            "program": "blit",
                            "type": "render",
                            "inputs": {"src": current_input_geo},
                            "outputs": {"color": target_geo},
                            "uniforms": {},
                            "nodeId": node_id,
                            "stepIndex": step_temp,
                        }
                        passes.append(geo_blit_pass)

                texture_map["%s_out" % node_id] = current_input
                texture_map["%s_out3d" % node_id] = current_input3d
                texture_map["%s_outGeo" % node_id] = current_input_geo
                continue

            # --- subchain begin/end markers: passthrough metadata nodes ------
            if step_builtin and step_op == "_subchain_begin":
                _register_passthrough("node_%s" % step_temp, texture_map, current_input, current_input3d,
                                      current_input_geo, current_input_xyz, current_input_vel, current_input_rgba)
                continue
            if step_builtin and step_op == "_subchain_end":
                _register_passthrough("node_%s" % step_temp, texture_map, current_input, current_input3d,
                                      current_input_geo, current_input_xyz, current_input_vel, current_input_rgba)
                continue

            # Clear lastInlineWriteTarget when we process any non-write step.
            last_inline_write_target = None

            # --- _skip flag: pass through current input unchanged ------------
            if isinstance(step_args, dict) and step_args.get("_skip") is True:
                _register_passthrough("node_%s" % step_temp, texture_map, current_input, current_input3d,
                                      current_input_geo, current_input_xyz, current_input_vel, current_input_rgba)
                continue

            effect_name = step_op
            effect_def = get_effect(effect_name)

            if not effect_def:
                errors.append({"message": "Effect '%s' not found" % effect_name, "step": step})
                continue

            effect_textures = effect_def.get("textures")
            effect_textures3d = effect_def.get("textures3d")
            effect_globals = effect_def.get("globals")
            effect_passes = effect_def.get("passes") or []

            # Uniforms any pass's conditions.runIf/skipIf test (pointsRender/
            # pointsBillboardRender's viewMode/blendMode view-mode selectors,
            # reference 0ed489ec): these need an int-typed uniformSpecs entry
            # below even though they carry `choices` (see the loop past the
            # regular float/int-without-choices case).
            conditional_uniforms = set()
            for pass_def_scan in effect_passes:
                conds_scan = pass_def_scan.get("conditions") or {}
                for condition in list(conds_scan.get("runIf") or []) + list(conds_scan.get("skipIf") or []):
                    conditional_uniforms.add(condition.get("uniform"))

            node_id = "node_%s" % step_temp
            identity = element_identity(step)
            state_key = element_state_key(identity, effect_name) if identity is not None else None
            state_id = state_key if state_key is not None else node_id
            element_state = None
            if state_key is not None:
                element_keys[identity] = {"op": effect_name, "key": state_key, "state": {}}
                element_state = element_keys[identity]["state"]
            step_record = {"op": effect_name, "state": {}}
            step_state_keys[step_temp] = step_record
            own_state = step_record["state"]

            def record_state(name, keyed, own):
                if own:
                    own_state[name] = keyed
                if element_state is not None and state_key in keyed:
                    element_state[name] = keyed

            def record_shared_binding(tex_name, group_meta, virtual_tex_id):
                shared = step_record.setdefault("shared", {})
                if tex_name not in shared:
                    entry = {
                        "step": step_temp,
                        "op": effect_name,
                        "identity": identity,
                        "group": group_meta.get("group"),
                        "role": group_meta.get("role"),
                        "resource": tex_name,
                        "resourceRole": group_meta.get("resourceRole"),
                        "ownerStep": group_meta.get("ownerStep"),
                        "ownerOp": group_meta.get("ownerOp"),
                        "ownerIdentity": group_meta.get("ownerIdentity"),
                        "ownerKey": group_meta.get("ownerKey"),
                        "key": virtual_tex_id,
                    }
                    shared[tex_name] = entry
                    cooperating_bindings.append(entry)

            # Does this effect CREATE particle textures (declares global_xyz in
            # textures)? Only the creator starts a new pipeline scope.
            creates_particle_textures = bool(effect_textures and effect_textures.get("global_xyz"))
            if creates_particle_textures:
                current_particle_pipeline_id = state_id
                current_particle_owner = {
                    "ownerStep": step_temp,
                    "ownerOp": effect_name,
                    "ownerIdentity": identity,
                    "ownerKey": state_key,
                }
                current_input_xyz = None
                current_input_vel = None
                current_input_rgba = None

            node_private_scopes = {}

            def private_global_scope(tex_name):
                if state_key is not None:
                    return state_key
                if tex_name in node_private_scopes:
                    return node_private_scopes[tex_name]
                claimant = seen_private_globals.get(tex_name)
                if claimant is None or claimant == node_id:
                    seen_private_globals[tex_name] = node_id
                    scope = chain_scope_id
                else:
                    scope = "%s_%s" % (chain_scope_id, node_id)
                node_private_scopes[tex_name] = scope
                return scope

            # Legacy 1.x instance scope & ownership (used only under `shaders 1*`).
            if legacy_1x:
                legacy_instance_scope_id = (
                    state_key if state_key is not None
                    else ("%s_%s" % (chain_scope_id, node_id)
                          if id(effect_def) in seen_effects else chain_scope_id)
                )
                seen_effects.add(id(effect_def))
                owned_textures = set((effect_textures or {}).keys())
                owned_textures.update((effect_textures3d or {}).keys())
                for pass_def in effect_passes:
                    owned_textures.update((pass_def.get("outputs") or {}).values())
            else:
                legacy_instance_scope_id = None
                owned_textures = set()

            def is_private_global(tex_name):
                if legacy_1x:
                    return (tex_name in owned_textures and
                            len(global_texture_users.get(tex_name, ())) == 1)
                return _find_cooperating_group_resource(effect_def, tex_name, effect_name) is None

            # The first node to size private state from a param keeps the legacy
            # chain-scoped name; any other node, of the same or another effect, gets its own.
            def claim_size_param(scoped_param, is_private):
                owner = size_param_owners.get(scoped_param, _UNDEFINED)
                if owner is _UNDEFINED:
                    size_param_owners[scoped_param] = node_id
                if is_private and owner is not _UNDEFINED and owner != node_id:
                    return "%s_%s" % (scoped_param, node_id)
                return scoped_param

            def resolve_global_tex(tex_name):
                if legacy_1x:
                    if current_particle_pipeline_id and _PARTICLE_TEX_PATTERN.match(tex_name):
                        return "%s_%s" % (tex_name, current_particle_pipeline_id)
                    scope = legacy_instance_scope_id if is_private_global(tex_name) else chain_scope_id
                    return "%s_%s" % (tex_name, scope)
                group_decl = _find_cooperating_group_resource(effect_def, tex_name, effect_name)
                if group_decl is not None:
                    if group_decl["group"] == "particles":
                        scope_id = current_particle_pipeline_id or private_global_scope(tex_name)
                        virtual_tex_id = "%s_%s" % (tex_name, scope_id)
                        is_owner = (
                            group_decl["role"] == "owner"
                            or creates_particle_textures
                            or not current_particle_pipeline_id
                        )
                        record_state(tex_name, virtual_tex_id, is_owner)
                        if not is_owner and current_particle_owner is not None:
                            merged = dict(group_decl)
                            merged.update(current_particle_owner)
                            record_shared_binding(tex_name, merged, virtual_tex_id)
                        return virtual_tex_id
                    group_info = chain_cooperating_groups.get(group_decl["group"])
                    scope_id = group_info["scopeId"] if group_info else chain_scope_id
                    virtual_tex_id = "%s_%s" % (tex_name, scope_id)
                    is_owner = group_decl["role"] in _GROUP_OWNER_ROLES
                    record_state(tex_name, virtual_tex_id, is_owner)
                    if not is_owner:
                        merged = dict(group_decl)
                        if group_info:
                            merged["ownerStep"] = group_info["ownerStep"]
                            merged["ownerOp"] = group_info["ownerOp"]
                            merged["ownerIdentity"] = group_info["ownerIdentity"]
                            merged["ownerKey"] = group_info["ownerKey"]
                        record_shared_binding(tex_name, merged, virtual_tex_id)
                    return virtual_tex_id
                virtual_tex_id = "%s_%s" % (tex_name, private_global_scope(tex_name))
                record_state(tex_name, virtual_tex_id, True)
                return virtual_tex_id

            def scope_chain_tex(tex_name):
                if tex_name.startswith("global_"):
                    return resolve_global_tex(tex_name)
                return tex_name

            # Determine whether this step owns its own volumeSize scope.
            declares_volume_size = bool(isinstance(effect_globals, dict) and effect_globals.get("volumeSize"))
            inherits_upstream_volume_size = bool(
                declares_volume_size
                and current_input3d
                and not step.get("inlineStarter")
                and pipeline_uniforms.get("volumeSize", _UNDEFINED) is not _UNDEFINED
            )
            owns_volume_size = bool(declares_volume_size and not inherits_upstream_volume_size)
            step_volume_size_param = current_volume_size_param
            if owns_volume_size:
                if state_key is not None:
                    step_volume_size_param = "volumeSize_%s" % state_key
                else:
                    step_volume_size_param = claim_size_param(volume_size_param, True)
                current_volume_size_param = step_volume_size_param

            # Track scoped params for this node's particle/chain textures, in
            # insertion order (mirrors JS Map). orig -> scoped.
            scoped_param_map = {}

            # Compile-time defines: globals with ``define: 'MACRO'`` become
            # #defines baked into the shader; their value feeds the program cache
            # key so each variant gets its own compiled program.
            compile_time_defines = {}
            if _truthy(effect_globals):
                sorted_global_names = sorted(effect_globals.keys())
                for global_name in sorted_global_names:
                    d = effect_globals[global_name]
                    if not d or not d.get("define"):
                        continue
                    value = _get(d, "default")
                    if isinstance(step_args, dict) and _has_own(step_args, global_name):
                        arg_val = step_args[global_name]
                        if arg_val is not None and isinstance(arg_val, dict) and "value" in arg_val:
                            value = arg_val["value"]
                        else:
                            value = arg_val
                    if d.get("type") == "member" and isinstance(value, str):
                        resolved = _resolve_enum(value)
                        if resolved is not None:
                            value = resolved
                    if _defined(value) and value is not None:
                        compile_time_defines[d["define"]] = value

            # Deterministic suffix for the program cache key (Object.entries order).
            program_define_suffix = "".join(
                "__%s_%s" % (k, _js_value_str(v)) for k, v in compile_time_defines.items()
            )

            # Collect programs -- check per-step shader overrides first (keyed by
            # step.temp). Effect JSONs carry no ``shaders``, so this is normally
            # inert; only blit (from write) ends up in ``programs``.
            step_overrides = _get(shader_overrides, step_temp)
            shaders_source = step_overrides if _defined(step_overrides) and step_overrides else effect_def.get("shaders")

            if shaders_source:
                uniform_layouts = effect_def.get("uniformLayouts")
                for prog_name, shaders in shaders_source.items():
                    unique_prog_name = "%s_%s%s" % (node_id, prog_name, program_define_suffix)
                    if unique_prog_name not in programs:
                        program_layout = None
                        if uniform_layouts and prog_name in uniform_layouts:
                            program_layout = uniform_layouts[prog_name]
                        else:
                            program_layout = effect_def.get("uniformLayout")
                        entry = dict(shaders)
                        entry["uniformLayout"] = program_layout
                        entry["defines"] = dict(compile_time_defines)
                        programs[unique_prog_name] = entry

            # --- Collect 2D texture specs -----------------------------------
            if _truthy(effect_textures):
                for tex_name, spec in effect_textures.items():
                    group_decl = (
                        _find_cooperating_group_resource(effect_def, tex_name, effect_name)
                        if (not legacy_1x and tex_name.startswith("global_")) else None
                    )
                    is_particle_tex = (
                        bool(_PARTICLE_TEX_PATTERN.match(tex_name))
                        if legacy_1x else bool(group_decl and group_decl["group"] == "particles")
                    )
                    should_scope_as_particle = is_particle_tex and current_particle_pipeline_id
                    should_scope_as_chain = tex_name.startswith("global_") and not is_particle_tex

                    if tex_name.startswith("global_"):
                        virtual_tex_id = scope_chain_tex(tex_name)
                        if legacy_1x:
                            record_state(
                                tex_name, virtual_tex_id,
                                creates_particle_textures if should_scope_as_particle else is_private_global(tex_name),
                            )
                    else:
                        virtual_tex_id = "%s_%s" % (state_id, tex_name)
                        record_state(tex_name, virtual_tex_id, True)

                    def dim_references_param(dim):
                        return (isinstance(dim, dict) and dim is not None and
                                ("param" in dim or "screenDivide" in dim))

                    spec_width = spec.get("width") if isinstance(spec, dict) else None
                    spec_height = spec.get("height") if isinstance(spec, dict) else None
                    has_param_ref = dim_references_param(spec_width) or dim_references_param(spec_height)
                    resolved_spec = dict(spec) if isinstance(spec, dict) else spec
                    should_scope_params = (
                        should_scope_as_particle or should_scope_as_chain or
                        (current_particle_pipeline_id and not tex_name.startswith("global_")) or
                        has_param_ref
                    )
                    if should_scope_params:
                        scope_suffix = current_particle_pipeline_id if should_scope_as_particle else chain_scope_id
                        is_private_tex = (not tex_name.startswith("global_")) or is_private_global(tex_name)

                        def chain_size_param(scoped_param, inherit):
                            if should_scope_as_particle or inherit:
                                return scoped_param
                            return claim_size_param(scoped_param, is_private_tex)

                        def scope_dim_spec(dim_spec):
                            if isinstance(dim_spec, dict) and "param" in dim_spec:
                                original_param = dim_spec["param"]
                                inherit_flag = bool(dim_spec.get("inherit"))
                                inherits_emitter_state_size = (
                                    original_param == "stateSize" and current_particle_pipeline_id
                                    and not creates_particle_textures
                                )
                                if original_param == "volumeSize":
                                    scoped_param = step_volume_size_param
                                elif inherits_emitter_state_size:
                                    scoped_param = "%s_%s" % (original_param, current_particle_pipeline_id)
                                elif state_key is not None and is_private_tex and not inherit_flag and not should_scope_as_particle:
                                    scoped_param = "%s_%s" % (original_param, state_key)
                                else:
                                    scoped_param = chain_size_param(
                                        "%s_%s" % (original_param, scope_suffix),
                                        inherit_flag,
                                    )
                                particle_scoped = should_scope_as_particle or inherits_emitter_state_size
                                owns_this = (
                                    owns_volume_size if original_param == "volumeSize"
                                    else (not inherit_flag and (creates_particle_textures if particle_scoped else is_private_tex))
                                )
                                record_state(original_param, scoped_param, owns_this)
                                if not inherits_emitter_state_size:
                                    scoped_param_map[original_param] = scoped_param
                                new_dim = dict(dim_spec)
                                new_dim["param"] = scoped_param
                                return new_dim
                            if isinstance(dim_spec, dict) and "screenDivide" in dim_spec:
                                original_param = dim_spec["screenDivide"]
                                if state_key is not None and is_private_tex and not should_scope_as_particle:
                                    scoped_param = "%s_%s" % (original_param, state_key)
                                else:
                                    scoped_param = chain_size_param(
                                        "%s_%s" % (original_param, scope_suffix), False)
                                record_state(
                                    original_param, scoped_param,
                                    creates_particle_textures if should_scope_as_particle else is_private_tex,
                                )
                                scoped_param_map[original_param] = scoped_param
                                new_dim = dict(dim_spec)
                                new_dim["screenDivide"] = scoped_param
                                return new_dim
                            return dim_spec

                        resolved_spec["width"] = scope_dim_spec(spec_width)
                        resolved_spec["height"] = scope_dim_spec(spec_height)
                    texture_specs[virtual_tex_id] = resolved_spec

            # --- Collect 3D texture specs -----------------------------------
            if _truthy(effect_textures3d):
                for tex_name, spec in effect_textures3d.items():
                    if tex_name.startswith("global_"):
                        virtual_tex_id = scope_chain_tex(tex_name)
                        if legacy_1x:
                            record_state(tex_name, virtual_tex_id, is_private_global(tex_name))
                    else:
                        virtual_tex_id = "%s_%s" % (state_id, tex_name)
                        record_state(tex_name, virtual_tex_id, True)
                    new_spec = dict(spec) if isinstance(spec, dict) else {}
                    new_spec["is3D"] = True
                    texture_specs[virtual_tex_id] = new_spec

            # --- Inline starter automatic input binding (2.x) ----------------
            inline_bound_inputs = {}
            bound_3d = False
            inline_bound_geo = False
            if not legacy_1x and step.get("inlineStarter") and step_from is not None:
                prev_node_id = "node_%s" % step_from
                upstream_2d = texture_map.get("%s_out" % prev_node_id) or current_input
                upstream_3d = texture_map.get("%s_out3d" % prev_node_id) or current_input3d
                upstream_geo = texture_map.get("%s_outGeo" % prev_node_id) or current_input_geo
                authored_set = set(step.get("authoredInputs") or [])
                bound_2d = False
                bound_3d = False
                bound_geo = False
                if _truthy(effect_globals):
                    for global_name, d in effect_globals.items():
                        if not d or global_name in authored_set:
                            continue
                        dtype = d.get("type")
                        if dtype == "surface" and not bound_2d and upstream_2d:
                            inline_bound_inputs[global_name] = upstream_2d
                            bound_2d = True
                        elif dtype == "volume" and not bound_3d and upstream_3d:
                            inline_bound_inputs[global_name] = upstream_3d
                            bound_3d = True
                        elif dtype == "geometry" and not bound_geo and upstream_geo:
                            inline_bound_inputs[global_name] = upstream_geo
                            bound_geo = True
                inline_bound_geo = bound_geo

            # --- Resolve inputs from step.from ------------------------------
            if step_from is not None:
                prev_node_id = "node_%s" % step_from
                current_input = texture_map.get("%s_out" % prev_node_id)

            def _resolve_surface_arg(arg):
                if arg is None:
                    return None
                if isinstance(arg, dict):
                    kind = arg.get("kind")
                    name = arg.get("name")
                    if kind == "temp":
                        return texture_map.get("node_%s_out" % arg.get("index"))
                    if kind == "pipeline" and name in ("inputTex", "inputColor"):
                        return current_input or name
                    if kind in ("output", "source", "vol", "geo", "xyz", "vel", "rgba"):
                        return None if name == "none" else "global_%s" % name
                    return None
                if isinstance(arg, str):
                    return None if arg == "none" else _resolve_global_surface_ref(arg)
                return None

            if creates_particle_textures:
                current_particle_height_tex = None
                current_particle_diffuse_tex = None
                current_particle_field_active = 0
                current_particle_diffuse_active = 0
                pipeline_uniforms.pop("fieldActive", None)
                pipeline_uniforms.pop("diffuseActive", None)
                if not legacy_1x:
                    height_resolved = inline_bound_inputs.get("heightTex")
                    if height_resolved is None and isinstance(step_args, dict) and _has_own(step_args, "heightTex"):
                        height_resolved = _resolve_surface_arg(step_args["heightTex"])
                    if height_resolved:
                        current_particle_height_tex = height_resolved
                        current_particle_field_active = 1
                    diffuse_resolved = inline_bound_inputs.get("diffuseTex")
                    if diffuse_resolved is None and isinstance(step_args, dict) and _has_own(step_args, "diffuseTex"):
                        diffuse_resolved = _resolve_surface_arg(step_args["diffuseTex"])
                    if diffuse_resolved:
                        current_particle_diffuse_tex = diffuse_resolved
                        current_particle_diffuse_active = 1

            color_mode_controlled_uniforms = set()
            step_color_mode_uniforms = {}

            def is_particle_forwarded_flag(gname, uname):
                return bool(
                    current_particle_pipeline_id
                    and ((gname == "heightTex" and uname == "fieldActive")
                         or (gname == "diffuseTex" and uname == "diffuseActive"))
                )

            def is_explicit_surface_arg(param_name):
                if param_name in inline_bound_inputs:
                    return True
                if not isinstance(step_args, dict) or not _has_own(step_args, param_name):
                    return False
                raw_kw = step.get("rawKwargs")
                if isinstance(raw_kw, dict) and _has_own(raw_kw, param_name):
                    return True
                aliases = effect_def.get("paramAliases")
                if isinstance(raw_kw, dict) and isinstance(aliases, dict):
                    for alias, canonical in aliases.items():
                        if canonical == param_name and _has_own(raw_kw, alias):
                            return True
                gdef = effect_globals.get(param_name) if isinstance(effect_globals, dict) else None
                arg = step_args[param_name]
                def_val = gdef.get("default") if isinstance(gdef, dict) else None
                if def_val == "none":
                    return not (arg == "none" or (isinstance(arg, dict) and arg.get("name") == "none"))
                if def_val in ("inputTex", "inputColor"):
                    return not (
                        arg == def_val
                        or (isinstance(arg, dict) and arg.get("kind") == "pipeline" and arg.get("name") == def_val)
                    )
                return True

            def should_inherit_particle_surface(param_name):
                return bool(
                    not legacy_1x
                    and current_particle_pipeline_id
                    and not creates_particle_textures
                    and param_name in ("heightTex", "diffuseTex")
                    and isinstance(effect_globals, dict)
                    and isinstance(effect_globals.get(param_name), dict)
                    and effect_globals[param_name].get("type") == "surface"
                    and not is_explicit_surface_arg(param_name)
                )

            inherited_particle_surfaces = {}
            if should_inherit_particle_surface("heightTex") and current_particle_height_tex:
                inherited_particle_surfaces["heightTex"] = current_particle_height_tex
            if should_inherit_particle_surface("diffuseTex") and current_particle_diffuse_tex:
                inherited_particle_surfaces["diffuseTex"] = current_particle_diffuse_tex

            inherits_state_size = (not legacy_1x and current_particle_pipeline_id and not creates_particle_textures
                                   and pipeline_uniforms.get("stateSize", _UNDEFINED) is not _UNDEFINED)

            # --- Process globals BEFORE passes (downstream inheritance) ------
            if _truthy(effect_globals):
                for global_name, d in effect_globals.items():
                    if d.get("uniform") and _defined(_get(d, "default")):
                        reset_own_size = ((d["uniform"] == "volumeSize" and owns_volume_size) or
                                          (d["uniform"] == "stateSize" and creates_particle_textures))
                        # Skip if already set from upstream (preserve inheritance).
                        # JS: ``if (pipelineUniforms[def.uniform] !== undefined)``.
                        if not reset_own_size and pipeline_uniforms.get(d["uniform"], _UNDEFINED) is not _UNDEFINED:
                            continue
                        val = d["default"]
                        if d.get("type") == "member" and isinstance(val, str):
                            resolved = _resolve_enum(val)
                            if resolved is not None:
                                val = resolved
                        pipeline_uniforms[d["uniform"]] = val

                    # surface-type globals with colorModeUniform: set colorMode
                    # from inline binding, forwarded particle flags, or default.
                    if d.get("type") == "surface" and d.get("colorModeUniform"):
                        cm_u = d["colorModeUniform"]
                        if global_name in inline_bound_inputs:
                            step_color_mode_uniforms[cm_u] = 1
                            if not is_particle_forwarded_flag(global_name, cm_u):
                                pipeline_uniforms[cm_u] = 1
                            color_mode_controlled_uniforms.add(cm_u)
                        elif should_inherit_particle_surface(global_name):
                            if global_name == "heightTex" and cm_u == "fieldActive":
                                step_color_mode_uniforms["fieldActive"] = current_particle_field_active
                            elif global_name == "diffuseTex" and cm_u == "diffuseActive":
                                step_color_mode_uniforms["diffuseActive"] = current_particle_diffuse_active
                            color_mode_controlled_uniforms.add(cm_u)
                        elif not (isinstance(step_args, dict) and _has_own(step_args, global_name)):
                            is_none = d.get("default") == "none"
                            active_val = 0 if is_none else 1
                            step_color_mode_uniforms[cm_u] = active_val
                            if not is_particle_forwarded_flag(global_name, cm_u):
                                pipeline_uniforms[cm_u] = active_val

            # FIRST PASS: surface args -> colorModeControlledUniforms
            if isinstance(step_args, dict):
                for arg_name, arg in step_args.items():
                    if should_inherit_particle_surface(arg_name):
                        global_def = effect_globals.get(arg_name) if effect_globals else None
                        if global_def and global_def.get("colorModeUniform"):
                            color_mode_controlled_uniforms.add(global_def["colorModeUniform"])
                        continue
                    is_surf_str = (
                        isinstance(arg, str)
                        and isinstance(effect_globals, dict)
                        and isinstance(effect_globals.get(arg_name), dict)
                        and effect_globals[arg_name].get("type") == "surface"
                    )
                    if _is_texture_arg(arg) or is_surf_str:
                        global_def = effect_globals.get(arg_name) if effect_globals else None
                        if global_def and global_def.get("colorModeUniform"):
                            cm_u = global_def["colorModeUniform"]
                            is_none = (
                                arg_name not in inline_bound_inputs
                                and (arg == "none" or (isinstance(arg, dict) and arg.get("name") == "none"))
                            )
                            active_val = 0 if is_none else 1
                            step_color_mode_uniforms[cm_u] = active_val
                            if not is_particle_forwarded_flag(arg_name, cm_u):
                                pipeline_uniforms[cm_u] = active_val
                            color_mode_controlled_uniforms.add(cm_u)

            # SECOND PASS: non-surface args
            if isinstance(step_args, dict):
                for arg_name, arg in step_args.items():
                    if arg_name in ("_id", "_seed"):
                        continue
                    is_object_arg = _is_object_arg(arg)
                    if _is_texture_arg(arg):
                        continue

                    uniform_name = arg_name
                    if effect_globals and effect_globals.get(arg_name) and effect_globals[arg_name].get("uniform"):
                        uniform_name = effect_globals[arg_name]["uniform"]

                    if uniform_name in color_mode_controlled_uniforms:
                        continue

                    if ((uniform_name == "volumeSize" and inherits_upstream_volume_size) or
                            (uniform_name == "stateSize" and inherits_state_size)):
                        continue

                    if is_object_arg and isinstance(arg, dict) and _get(arg, "value") is not _UNDEFINED:
                        resolved_value = arg["value"]
                    else:
                        resolved_value = arg
                    pipeline_uniforms[uniform_name] = resolved_value

            # --- Expand passes ----------------------------------------------
            for i in range(len(effect_passes)):
                pass_def = effect_passes[i]
                pass_id = "%s_pass_%d" % (node_id, i)
                program_name = "%s_%s%s" % (node_id, pass_def.get("program"), program_define_suffix)

                # Pass-level defines (e.g. pointsRender/pointsBillboardRender's per-viewMode
                # deposit variants, reference 0ed489ec) get their own `__KEY_value` run appended
                # to the program name, mirroring expander.js's `programName += passDefineSuffix`.
                # We do NOT also set an explicit `pass.defines` field: the reference doesn't
                # either (only `programs[programName].defines` would carry it, a registration
                # that's dead in this port -- see the module docstring -- so the suffix on
                # `pass.program` is the only place the value survives; compiler.py's
                # `_defines_from_program_name` recovers it from there for the actual GPU compile).
                pass_def_defines = pass_def.get("defines")
                if _truthy(pass_def_defines):
                    pass_define_suffix = "".join(
                        "__%s_%s" % (k, _js_value_str(pass_def_defines[k]))
                        for k in sorted(pass_def_defines.keys())
                    )
                    program_name += pass_define_suffix

                pass_obj = {
                    "id": pass_id,
                    "program": program_name,
                    "conditions": pass_def.get("conditions", _UNDEFINED),
                    "entryPoint": pass_def.get("entryPoint", _UNDEFINED),
                    "drawMode": pass_def.get("drawMode", _UNDEFINED),
                    "drawBuffers": pass_def.get("drawBuffers", _UNDEFINED),
                    "count": pass_def.get("count", _UNDEFINED),
                    "countUniform": pass_def.get("countUniform", _UNDEFINED),
                    "repeat": pass_def.get("repeat", _UNDEFINED),
                    "blend": pass_def.get("blend", _UNDEFINED),
                    "workgroups": pass_def.get("workgroups", _UNDEFINED),
                    "storageBuffers": pass_def.get("storageBuffers", _UNDEFINED),
                    "storageTextures": pass_def.get("storageTextures", _UNDEFINED),
                    # Pass labels and per-pass execution controls are
                    # copied verbatim. `name`/`type` stay queryable metadata
                    # (backend shader-kind dispatch remains source-derived);
                    # `viewport` is resolved to backend x/y/w/h numbers by
                    # Pipeline.resolve_pass_viewport(); `clear` drives the
                    # WebGPU render-pass loadOp; `samplerTypes` selects
                    # per-binding samplers in the WebGPU backend.
                    "name": pass_def.get("name", _UNDEFINED),
                    "type": pass_def.get("type", _UNDEFINED),
                    "clear": pass_def.get("clear", _UNDEFINED),
                    "viewport": pass_def.get("viewport", _UNDEFINED),
                    "samplerTypes": pass_def.get("samplerTypes", _UNDEFINED),
                    "inputs": {},
                    "outputs": {},
                    "uniforms": {},
                }

                # Metadata so downstream consumers can map passes -> effect defs.
                pass_obj["effectKey"] = effect_name
                pass_obj["effectFunc"] = effect_def.get("func") or effect_name
                pass_obj["effectNamespace"] = effect_def.get("namespace") if effect_def.get("namespace") is not None else None
                pass_obj["nodeId"] = node_id
                if state_key is not None:
                    pass_obj["stateId"] = state_key
                pass_obj["stepIndex"] = step_temp

                if inherits_upstream_volume_size:
                    pass_obj["inheritsVolumeSize"] = True
                if inherits_state_size:
                    pass_obj["inheritsStateSize"] = True

                # Start with pipeline uniforms inherited from upstream effects plus per-step colorMode overrides.
                pass_obj["uniforms"] = dict(pipeline_uniforms)
                pass_obj["uniforms"].update(step_color_mode_uniforms)

                # Initialize uniforms with defaults only if not already set.
                if _truthy(effect_globals):
                    for d in effect_globals.values():
                        if d.get("uniform") and _defined(_get(d, "default")):
                            if pass_obj["uniforms"].get(d["uniform"], _UNDEFINED) is not _UNDEFINED:
                                continue
                            val = d["default"]
                            if d.get("type") == "member" and isinstance(val, str):
                                resolved = _resolve_enum(val)
                                if resolved is not None:
                                    val = resolved
                            pass_obj["uniforms"][d["uniform"]] = val
                            pipeline_uniforms[d["uniform"]] = val

                # uniformSpecs for percentage-based automation scaling.
                if _truthy(effect_globals):
                    pass_obj["uniformSpecs"] = {}
                    for arg_name, d in effect_globals.items():
                        uniform_name = d.get("uniform") or arg_name
                        if d.get("type") in ("float", "int") and not d.get("choices"):
                            pass_obj["uniformSpecs"][uniform_name] = {
                                "type": d["type"],
                                "min": d["min"] if d.get("min") is not None else 0,
                                "max": d["max"] if d.get("max") is not None else 100,
                            }
                        elif (d.get("type") == "int" and d.get("choices") and
                                (not legacy_1x or uniform_name in conditional_uniforms)):
                            # A conditional selector must use the same integer in every
                            # shader pass and in CPU-side pass selection.
                            spec = {"type": "int"}
                            if uniform_name in conditional_uniforms:
                                spec["legacyRound"] = True
                            dmin, dmax = d.get("min"), d.get("max")
                            if isinstance(dmin, (int, float)) and not isinstance(dmin, bool) and \
                                    isinstance(dmax, (int, float)) and not isinstance(dmax, bool):
                                spec["min"] = dmin
                                spec["max"] = dmax
                            pass_obj["uniformSpecs"][uniform_name] = spec
                        elif d.get("type") == "vec3":
                            bounds = {}
                            for key in ("min", "max"):
                                value = d.get(key)
                                components = value if isinstance(value, list) else [value] * 3
                                if len(components) == 3 and all(type(x) in (int, float) and math.isfinite(x)
                                                               for x in components):
                                    bounds[key] = list(components)
                            if len(bounds) == 2:
                                pass_obj["uniformSpecs"][uniform_name] = {"type": "vec3", **bounds}

                # Map Uniforms from step.args.
                if isinstance(step_args, dict):
                    for arg_name, arg in step_args.items():
                        if arg_name in ("_id", "_seed"):
                            continue
                        is_object_arg = _is_object_arg(arg)
                        if _is_texture_arg(arg):
                            continue

                        uniform_name = arg_name
                        if effect_globals and effect_globals.get(arg_name) and effect_globals[arg_name].get("uniform"):
                            uniform_name = effect_globals[arg_name]["uniform"]

                        if _truthy(effect_globals):
                            is_controlled = False
                            for global_def in effect_globals.values():
                                if global_def.get("colorModeUniform") == uniform_name:
                                    is_controlled = True
                                    break
                            if is_controlled:
                                continue

                        if ((uniform_name == "volumeSize" and inherits_upstream_volume_size) or
                                (uniform_name == "stateSize" and inherits_state_size)):
                            continue

                        if is_object_arg and isinstance(arg, dict) and _get(arg, "value") is not _UNDEFINED:
                            resolved_value = arg["value"]
                        else:
                            resolved_value = arg
                        pass_obj["uniforms"][uniform_name] = resolved_value
                        pipeline_uniforms[uniform_name] = resolved_value

                # Map pass-level uniforms from effect definition.
                pass_def_uniforms = pass_def.get("uniforms")
                if _truthy(pass_def_uniforms):
                    for uniform_name, global_ref in pass_def_uniforms.items():
                        # A literal constant (pointsBillboardRender's `blurLayer: 1`) specializes
                        # a draw that shares a program with others, without exposing internal pass
                        # selection as a DSL arg. Checked first, same as expander.js.
                        if isinstance(global_ref, (int, float)) and not isinstance(global_ref, bool):
                            pass_obj["uniforms"][uniform_name] = global_ref
                            continue
                        # global_ref is the name of the global parameter.
                        # Record a renamed mapping so runtime parameter
                        # updates reach this shader uniform too
                        # (upstream 29e76468/bd773801, runtime/uniform-aliases.js).
                        if global_ref != uniform_name:
                            if not isinstance(pass_obj.get("uniformAliases"), dict):
                                pass_obj["uniformAliases"] = {}
                            pass_obj["uniformAliases"][uniform_name] = global_ref
                            definition = (effect_globals or {}).get(global_ref) or {}
                            specs = pass_obj.get("uniformSpecs", {})
                            spec = specs.get(definition.get("uniform") or global_ref)
                            if spec and (definition.get("type") == "vec3" or
                                         (definition.get("type") == "int" and uniform_name not in specs)):
                                specs[uniform_name] = spec
                        if uniform_name in step_color_mode_uniforms:
                            pass_obj["uniforms"][uniform_name] = step_color_mode_uniforms[uniform_name]
                        elif global_ref in step_color_mode_uniforms:
                            pass_obj["uniforms"][uniform_name] = step_color_mode_uniforms[global_ref]
                        elif pipeline_uniforms.get(uniform_name, _UNDEFINED) is not _UNDEFINED:
                            pass_obj["uniforms"][uniform_name] = pipeline_uniforms[uniform_name]
                        elif pipeline_uniforms.get(global_ref, _UNDEFINED) is not _UNDEFINED:
                            pass_obj["uniforms"][uniform_name] = pipeline_uniforms[global_ref]
                        elif effect_globals and effect_globals.get(global_ref):
                            global_def = effect_globals[global_ref]
                            if _defined(_get(global_def, "default")):
                                val = global_def["default"]
                                if global_def.get("type") == "member" and isinstance(val, str):
                                    resolved = _resolve_enum(val)
                                    if resolved is not None:
                                        val = resolved
                                pass_obj["uniforms"][uniform_name] = val

                # Expand classicNoisedeck palette index into dependent uniforms.
                if _truthy(effect_globals):
                    for arg_name, global_def in effect_globals.items():
                        if global_def.get("type") != "palette":
                            continue
                        uniform_name = global_def.get("uniform") or arg_name
                        index = pass_obj["uniforms"].get(uniform_name, _UNDEFINED)
                        if not (isinstance(index, (int, float)) and not isinstance(index, bool)):
                            continue
                        expanded = expand_palette(index)
                        if not expanded:
                            continue
                        for u_name, u_value in expanded.items():
                            if u_name in pass_obj["uniforms"]:
                                pass_obj["uniforms"][u_name] = list(u_value) if isinstance(u_value, list) else u_value
                                pipeline_uniforms[u_name] = pass_obj["uniforms"][u_name]

                # Map Inputs.
                pass_def_inputs = pass_def.get("inputs")
                if _truthy(pass_def_inputs):
                    for uniform_name, tex_ref in pass_def_inputs.items():
                        is_pipeline_input = (
                            tex_ref == "inputTex" or
                            (tex_ref.startswith("o") and _is_int_str(tex_ref[1:]))
                        )
                        is_pipeline_input3d = tex_ref == "inputTex3d"
                        is_pipeline_input_geo = tex_ref == "inputGeo"
                        is_pipeline_input_xyz = tex_ref == "inputXyz"
                        is_pipeline_input_vel = tex_ref == "inputVel"
                        is_pipeline_input_rgba = tex_ref == "inputRgba"

                        if is_pipeline_input:
                            pass_obj["inputs"][uniform_name] = current_input or tex_ref
                        elif is_pipeline_input3d:
                            pass_obj["inputs"][uniform_name] = current_input3d or tex_ref
                        elif is_pipeline_input_geo:
                            pass_obj["inputs"][uniform_name] = current_input_geo or tex_ref
                        elif is_pipeline_input_xyz:
                            pass_obj["inputs"][uniform_name] = current_input_xyz or tex_ref
                        elif is_pipeline_input_vel:
                            pass_obj["inputs"][uniform_name] = current_input_vel or tex_ref
                        elif is_pipeline_input_rgba:
                            pass_obj["inputs"][uniform_name] = current_input_rgba or tex_ref
                        elif tex_ref == "noise":
                            pass_obj["inputs"][uniform_name] = "global_noise"
                        elif tex_ref == "midiNoteGrid":
                            pass_obj["inputs"][uniform_name] = "midiNoteGrid"
                        elif tex_ref == "feedback" or tex_ref == "selfTex":
                            target = _write_target(plan) if plan.get("write") else None
                            if target:
                                pass_obj["inputs"][uniform_name] = "%s_%s" % (target[1], target[0])
                            else:
                                pass_obj["inputs"][uniform_name] = current_input or "global_inputTex"
                        elif effect_def.get("externalTexture") and tex_ref == effect_def.get("externalTexture"):
                            ext_id = (
                                "%s_%s" % (state_key, tex_ref)
                                if state_key is not None
                                else "%s_step_%s" % (tex_ref, step_temp)
                            )
                            record_state(tex_ref, ext_id, True)
                            pass_obj["inputs"][uniform_name] = ext_id
                        elif tex_ref in inline_bound_inputs:
                            pass_obj["inputs"][uniform_name] = inline_bound_inputs[tex_ref]
                        elif tex_ref in inherited_particle_surfaces:
                            pass_obj["inputs"][uniform_name] = inherited_particle_surfaces[tex_ref]
                        elif isinstance(step_args, dict) and _has_own(step_args, tex_ref):
                            arg = step_args[tex_ref]
                            if arg is None:
                                continue
                            if isinstance(arg, dict) and arg.get("kind") == "temp":
                                pass_obj["inputs"][uniform_name] = texture_map.get("node_%s_out" % arg.get("index"))
                            elif isinstance(arg, dict) and arg.get("kind") == "pipeline" and arg.get("name") in ("inputTex", "inputColor"):
                                pass_obj["inputs"][uniform_name] = current_input or arg.get("name")
                            elif isinstance(arg, dict) and arg.get("kind") in ("output", "source", "vol", "geo", "xyz", "vel", "rgba"):
                                pass_obj["inputs"][uniform_name] = "none" if arg.get("name") == "none" else "global_%s" % arg.get("name")
                            elif isinstance(arg, str):
                                pass_obj["inputs"][uniform_name] = _resolve_global_surface_ref(arg)
                        elif effect_globals and effect_globals.get(tex_ref) and _defined(_get(effect_globals[tex_ref], "default")):
                            default_val = effect_globals[tex_ref]["default"]
                            if default_val == "none":
                                pass_obj["inputs"][uniform_name] = "none"
                            elif default_val == "inputTex" or default_val == "inputColor":
                                pass_obj["inputs"][uniform_name] = current_input or default_val
                            elif isinstance(default_val, str) and _SURFACE_REF_PATTERN.match(default_val):
                                pass_obj["inputs"][uniform_name] = "global_%s" % default_val
                            elif isinstance(default_val, str) and default_val.startswith("global_"):
                                pass_obj["inputs"][uniform_name] = scope_chain_tex(default_val)
                            else:
                                pass_obj["inputs"][uniform_name] = default_val
                        elif tex_ref.startswith("global_"):
                            pass_obj["inputs"][uniform_name] = scope_chain_tex(tex_ref)
                        elif tex_ref == "outputTex":
                            pass_obj["inputs"][uniform_name] = "%s_out" % node_id
                        else:
                            pass_obj["inputs"][uniform_name] = "%s_%s" % (state_id, tex_ref)

                # Map Outputs.
                pass_def_outputs = pass_def.get("outputs")
                if _truthy(pass_def_outputs):
                    for attachment, tex_ref in pass_def_outputs.items():
                        if tex_ref == "outputTex":
                            is_last_step = step is chain[len(chain) - 1]
                            is_last_pass = i == len(effect_passes) - 1
                            if is_last_step and is_last_pass and plan.get("write"):
                                target = _write_target(plan)
                                if target:
                                    virtual_tex = "%s_%s" % (target[1], target[0])
                                    last_written_surface = target[0]
                                else:
                                    virtual_tex = "%s_out" % node_id
                            else:
                                virtual_tex = "%s_out" % node_id
                            texture_map[virtual_tex] = virtual_tex
                            texture_map["%s_out" % node_id] = virtual_tex
                        elif tex_ref == "outputTex3d":
                            virtual_tex = "%s_out3d" % node_id
                            texture_map["%s_out3d" % node_id] = virtual_tex
                        elif tex_ref == "outputXyz":
                            virtual_tex = "%s_outXyz" % node_id
                            texture_map["%s_outXyz" % node_id] = virtual_tex
                        elif tex_ref == "outputVel":
                            virtual_tex = "%s_outVel" % node_id
                            texture_map["%s_outVel" % node_id] = virtual_tex
                        elif tex_ref == "outputRgba":
                            virtual_tex = "%s_outRgba" % node_id
                            texture_map["%s_outRgba" % node_id] = virtual_tex
                        elif tex_ref == "inputTex3d":
                            virtual_tex = current_input3d or "%s_inputTex3d" % node_id
                        elif tex_ref == "inputGeo":
                            virtual_tex = current_input_geo or "%s_inputGeo" % node_id
                        elif tex_ref == "inputXyz":
                            virtual_tex = current_input_xyz or "%s_inputXyz" % node_id
                        elif tex_ref == "inputVel":
                            virtual_tex = current_input_vel or "%s_inputVel" % node_id
                        elif tex_ref == "inputRgba":
                            virtual_tex = current_input_rgba or "%s_inputRgba" % node_id
                        elif tex_ref.startswith("global_"):
                            virtual_tex = scope_chain_tex(tex_ref)
                        elif tex_ref.startswith("feedback_"):
                            virtual_tex = tex_ref
                        else:
                            virtual_tex = "%s_%s" % (state_id, tex_ref)
                        pass_obj["outputs"][attachment] = virtual_tex

                # Propagate scoped param uniforms for texture sizing.
                for original_param, scoped_param in scoped_param_map.items():
                    if pass_obj["uniforms"].get(original_param, _UNDEFINED) is not _UNDEFINED:
                        pass_obj["uniforms"][scoped_param] = pass_obj["uniforms"][original_param]
                        pipeline_uniforms[scoped_param] = pass_obj["uniforms"][original_param]

                if len(scoped_param_map) > 0:
                    pass_obj["scopedParams"] = dict(scoped_param_map)

                # Drop sentinel (JS-undefined) keys so the emitted pass matches a
                # JSON.stringify of the reference object (undefined keys omitted).
                _strip_undefined(pass_obj)

                passes.append(pass_obj)

            # Update currentInput for the next step in the chain.
            # A 2.x inline starter begins a fresh chain: drop the implicit
            # pipeline volume it replaced, unless it bound one or produces its
            # own. Pipeline uniforms keep the accumulated size.
            if not legacy_1x and step.get("inlineStarter"):
                if not bound_3d and not effect_def.get("outputTex3d") \
                        and not texture_map.get("%s_out3d" % node_id):
                    current_input3d = None

            # Inline starter reset (2.x): a starter that neither bound an
            # upstream input nor produced its own output must not leave the
            # replaced generator's buffers as the chain state.
            # A stale geometry buffer (the replaced effect's geometry atlas)
            # would be read by a later ``inputGeo`` binding (e.g.
            # renderLandscape3d's analyticalGeo); a stale particle state
            # (positions/velocities/colors) would be read by a later
            # ``inputXyz`` binding. Volume is handled by the block above and is
            # left untouched. Without an inline starter the earlier state stands.
            if not legacy_1x and step.get("inlineStarter"):
                if not inline_bound_geo and not effect_def.get("outputGeo"):
                    current_input_geo = None
                if (
                    not creates_particle_textures
                    and not effect_def.get("outputXyz")
                    and not texture_map.get("%s_outXyz" % node_id)
                    and _find_cooperating_group_resource(effect_def, "global_xyz", effect_name) is None
                ):
                    current_input_xyz = None
                    current_input_vel = None
                    current_input_rgba = None
                    current_particle_pipeline_id = None
                    current_particle_owner = None

            current_input = texture_map.get("%s_out" % node_id)

            # Explicit outputTex passthrough property.
            if effect_def.get("outputTex") and not current_input:
                internal_tex_name = effect_def["outputTex"]
                if internal_tex_name == "inputTex":
                    if step_from is not None:
                        prev_node_id = "node_%s" % step_from
                        prev_output = texture_map.get("%s_out" % prev_node_id)
                        if prev_output:
                            texture_map["%s_out" % node_id] = prev_output
                            current_input = prev_output
                else:
                    virtual_tex_id = (scope_chain_tex(internal_tex_name)
                                      if internal_tex_name.startswith("global_")
                                      else "%s_%s" % (state_id, internal_tex_name))
                    texture_map["%s_out" % node_id] = virtual_tex_id
                    current_input = virtual_tex_id

            # Update currentInput3d/xyz/vel/rgba from produced outputs.
            out3d = texture_map.get("%s_out3d" % node_id)
            if out3d:
                current_input3d = out3d
            out_xyz = texture_map.get("%s_outXyz" % node_id)
            if out_xyz:
                current_input_xyz = out_xyz
            out_vel = texture_map.get("%s_outVel" % node_id)
            if out_vel:
                current_input_vel = out_vel
            out_rgba = texture_map.get("%s_outRgba" % node_id)
            if out_rgba:
                current_input_rgba = out_rgba

            # Explicit outputTex3d passthrough property.
            if effect_def.get("outputTex3d") and not out3d:
                internal_tex_name = effect_def["outputTex3d"]
                if internal_tex_name == "inputTex3d":
                    if current_input3d:
                        texture_map["%s_out3d" % node_id] = current_input3d
                else:
                    virtual_tex_id = (scope_chain_tex(internal_tex_name)
                                      if internal_tex_name.startswith("global_")
                                      else "%s_%s" % (state_id, internal_tex_name))
                    texture_map["%s_out3d" % node_id] = virtual_tex_id
                    current_input3d = virtual_tex_id

            # Explicit outputGeo property.
            if effect_def.get("outputGeo"):
                geo_tex_name = effect_def["outputGeo"]
                if geo_tex_name == "inputGeo":
                    if current_input_geo:
                        texture_map["%s_outGeo" % node_id] = current_input_geo
                else:
                    virtual_geo_id = "%s_%s" % (state_id, geo_tex_name)
                    # Adopt the declared geometry surface only when one of this
                    # effect's own passes writes it. A definition may declare
                    # ``outputGeo`` for a geometry lane it never emits (e.g.
                    # filter3d.flow3d's ``geoBuffer``); adopting it leaves a
                    # never-produced texture that a later ``inputGeo`` binding
                    # (renderLandscape3d's analyticalGeo) would read as empty.
                    geo_produced = any(
                        virtual_geo_id in (p.get("outputs") or {}).values()
                        for p in passes if p.get("nodeId") == node_id
                    )
                    if geo_produced:
                        texture_map["%s_outGeo" % node_id] = virtual_geo_id
                        current_input_geo = virtual_geo_id

            # Explicit agent-state output properties (DEAD for the agent effects;
            # see module docstring -- kept verbatim for fidelity).
            if effect_def.get("outputXyz") and not out_xyz:
                tex_name = effect_def["outputXyz"]
                if tex_name == "inputXyz":
                    if current_input_xyz:
                        texture_map["%s_outXyz" % node_id] = current_input_xyz
                else:
                    virtual_id = (scope_chain_tex(tex_name) if tex_name.startswith("global_")
                                  else "%s_%s" % (state_id, tex_name))
                    texture_map["%s_outXyz" % node_id] = virtual_id
                    current_input_xyz = virtual_id
            if effect_def.get("outputVel") and not out_vel:
                tex_name = effect_def["outputVel"]
                if tex_name == "inputVel":
                    if current_input_vel:
                        texture_map["%s_outVel" % node_id] = current_input_vel
                else:
                    virtual_id = (scope_chain_tex(tex_name) if tex_name.startswith("global_")
                                  else "%s_%s" % (state_id, tex_name))
                    texture_map["%s_outVel" % node_id] = virtual_id
                    current_input_vel = virtual_id
            if effect_def.get("outputRgba") and not out_rgba:
                tex_name = effect_def["outputRgba"]
                if tex_name == "inputRgba":
                    if current_input_rgba:
                        texture_map["%s_outRgba" % node_id] = current_input_rgba
                else:
                    virtual_id = (scope_chain_tex(tex_name) if tex_name.startswith("global_")
                                  else "%s_%s" % (state_id, tex_name))
                    texture_map["%s_outRgba" % node_id] = virtual_id
                    current_input_rgba = virtual_id

        # Handle the final output of the chain (.write(o0)).
        target = _write_target(plan) if plan.get("write") else None
        if target and current_input:
            out_name = target[0]
            last_written_surface = out_name

            already_written = (
                last_inline_write_target and
                last_inline_write_target.get("kind") == "output" and
                last_inline_write_target.get("name") == out_name
            )
            if already_written:
                continue

            target_surface = "global_%s" % out_name
            if current_input != target_surface:
                blit_pass = {
                    "id": "final_blit_%s" % out_name,
                    "program": "blit",
                    "type": "render",
                    "inputs": {"src": current_input},
                    "outputs": {"color": target_surface},
                    "uniforms": {},
                }
                passes.append(blit_pass)
                # NOTE: the reference does NOT call ensureBlitProgram() here. The
                # blit program is registered by the inline _write path; a chain
                # that reaches the final blit without an inline write still has a
                # 'blit'-program pass but no 'blit' program entry -- reproduced.

    # Follow volume handoffs after expansion so ordering and re-export do not
    # change atlas dimensions. Cycles without a producer retain their defaults.
    def resolve_volume(param, visited):
        if param in visited:
            return None
        visited.add(param)
        read = read_volumes.get(param)
        writer = None
        if read is not None:
            writer = read.get("writer")
            if writer is None:
                writer = written_volumes.get(read.get("surface"))
        if writer is None or writer["param"] == param:
            return None
        resolved = resolve_volume(writer["param"], visited)
        return writer if resolved is None else resolved

    resolved_volumes = {}
    for param in read_volumes:
        source = resolve_volume(param, set())
        if source is not None:
            resolved_volumes[param] = source

    def resolve_export(tex_id, visited):
        if tex_id in visited:
            return texture_specs.get(tex_id)
        visited.add(tex_id)
        source = exported_textures.get(tex_id)
        if not source or source == tex_id:
            return texture_specs.get(tex_id)
        spec = resolve_export(source, visited)
        if spec is not None:
            texture_specs[tex_id] = dict(spec)
        return texture_specs.get(tex_id)

    for tex_id in list(exported_textures):
        resolve_export(tex_id, set())
    for spec in texture_specs.values():
        if not isinstance(spec, dict):
            continue
        for axis in ("width", "height", "depth"):
            dim = spec.get(axis)
            source = resolved_volumes.get(dim.get("param")) if isinstance(dim, dict) else None
            if source is not None:
                new_dim = dict(dim)
                new_dim["param"] = source["param"]
                spec[axis] = new_dim
    for pass_obj in passes:
        uniforms = pass_obj.get("uniforms")
        if not isinstance(uniforms, dict):
            continue
        for param, source in resolved_volumes.items():
            if param not in uniforms:
                continue
            del uniforms[param]
            uniforms[source["param"]] = source["value"]
            uniforms["volumeSize"] = source["value"]
            scoped = pass_obj.get("scopedParams")
            if isinstance(scoped, dict) and scoped.get("volumeSize") == param:
                scoped["volumeSize"] = source["param"]

    # Determine the render surface.
    requested_render = compilation_result.get("render")
    if isinstance(requested_render, str) and requested_render:
        render_surface = requested_render
    elif last_written_surface:
        render_surface = last_written_surface
    else:
        errors.append({"message": "No render surface specified and no write() found - add render(oN) or write(oN)"})
        render_surface = None

    result = {
        "passes": passes,
        "errors": errors,
        "programs": programs,
        "textureSpecs": texture_specs,
        "renderSurface": render_surface,
        "elementKeys": element_keys,
        "stepStateKeys": step_state_keys,
        "cooperatingBindings": cooperating_bindings,
    }
    return result


def _is_int_str(s):
    """JS ``!isNaN(parseInt(s))`` for the ``oN`` pipeline-input check.

    ``parseInt`` reads a leading integer (any base-10 digits, optional sign) and
    ignores trailing junk; it returns NaN only when there is no leading integer.
    """
    if not isinstance(s, str) or s == "":
        return False
    i = 0
    if s[0] in "+-":
        i = 1
    return i < len(s) and s[i].isdigit()


def _js_value_str(v):
    """Stringify a define value the way JS template literals do (for cache keys).

    Booleans and non-finite floats use JavaScript tokens. Finite values keep
    the existing string representation.
    """
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and not math.isfinite(v):
        if math.isnan(v):
            return "NaN"
        return "Infinity" if v > 0 else "-Infinity"
    return str(v)


def _strip_undefined(obj):
    """Remove keys whose value is the JS-``undefined`` sentinel (in place).

    Mirrors ``JSON.stringify`` dropping ``undefined``-valued properties, so the
    emitted pass dict has exactly the keys the reference object serializes.
    """
    for key in [k for k, val in obj.items() if val is _UNDEFINED]:
        del obj[key]
