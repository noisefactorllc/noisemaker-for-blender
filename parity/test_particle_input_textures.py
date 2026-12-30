"""Explicit particle texture inputs (upstream test_particle_input_textures.mjs
at 27a2b58f4a17df2ab700bfc427cc16e27ba38ae4).

Each point behavior exposes explicit texture-input surfaces:
- flow/dla/physarum heightTex (renamed from fieldTex at 27a2b58f; fieldTex
  stays accepted as a deprecated alias), hydraulic heightTex: the movement
  field (fieldActive), falling back to the chained input when "none" or
  omitted
- every behavior's diffuseTex: the particle color source (diffuseActive),
  keeping the existing color when "none" or omitted
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402


def agent_pass(effect, params=""):
    prefix = "noise(seed: 1).write(o1)\n" if params else ""
    if effect == "pointsEmit":
        body = f"noise(seed: 2).pointsEmit({params}).write(o0)"
    else:
        body = f"noise(seed: 2).pointsEmit().{effect}({params}).write(o0)"
    dsl = "search synth, render, points\n" + prefix + body + "\nrender(o0)"
    graph = compile_graph(dsl)
    program = "_agentField" if effect == "lenia" else "_agent"
    agents = [p for p in graph["passes"]
              if str(p.get("effectKey") or "").endswith("." + effect)
              and p["program"].endswith(program)]
    assert agents, f"{effect}: agent pass exists"
    return graph, agents[0]


FIELD_EFFECTS = [("flow", "heightTex"), ("hydraulic", "heightTex"),
                 ("dla", "heightTex"), ("physarum", "heightTex")]
DIFFUSE_EFFECTS = ["flow", "hydraulic", "dla", "physarum", "life",
                   "flock", "physical", "attractor", "buddhabrot", "lenia"]


class ParticleInputTextureTests(unittest.TestCase):
    def test_movement_field_defaults_to_the_chained_input(self):
        for effect, surface in FIELD_EFFECTS:
            with self.subTest(effect=effect):
                _, agent = agent_pass(effect)
                self.assertEqual(agent["inputs"]["inputTex"], "node_1_out")
                self.assertEqual(agent["uniforms"]["fieldActive"], 0)

    def test_movement_field_takes_an_independent_surface(self):
        for effect, surface in FIELD_EFFECTS:
            with self.subTest(effect=effect):
                _, agent = agent_pass(effect, f"{surface}: read(o1)")
                self.assertEqual(agent["inputs"]["inputTex"], "node_3_out")
                self.assertEqual(agent["inputs"][surface], "global_o1")
                self.assertEqual(agent["uniforms"]["fieldActive"], 1)
                _, agent = agent_pass(effect, f"{surface}: none")
                self.assertEqual(agent["inputs"]["inputTex"], "node_3_out")
                self.assertEqual(agent["uniforms"]["fieldActive"], 0)

    def test_heightGrid_resolves_each_optional_surface_independently(self):
        _, height_only = agent_pass("heightGrid", "heightTex: read(o1)")
        self.assertEqual(height_only["inputs"]["heightTex"], "global_o1")
        self.assertEqual(height_only["inputs"]["diffuseTex"], "node_3_out")
        _, diffuse_only = agent_pass("heightGrid", "diffuseTex: read(o1)")
        self.assertEqual(diffuse_only["inputs"]["heightTex"], "node_3_out")
        self.assertEqual(diffuse_only["inputs"]["diffuseTex"], "global_o1")

    def test_particle_color_keeps_the_existing_color_omitted_or_none(self):
        for effect in DIFFUSE_EFFECTS:
            with self.subTest(effect=effect):
                _, omitted = agent_pass(effect)
                _, none = agent_pass(effect, "diffuseTex: none")
                self.assertEqual(omitted["uniforms"]["diffuseActive"], 0)
                self.assertEqual(none["uniforms"]["diffuseActive"], 0)

    def test_particle_color_accepts_an_independent_diffuse_surface(self):
        for effect in DIFFUSE_EFFECTS:
            with self.subTest(effect=effect):
                _, agent = agent_pass(effect, "diffuseTex: read(o1)")
                self.assertEqual(agent["inputs"]["diffuseTex"], "global_o1")
                self.assertEqual(agent["uniforms"]["diffuseActive"], 1)

    def test_life_defaults_particle_color_to_the_chained_input(self):
        graph, agent = agent_pass("life")
        base = next(p for p in graph["passes"] if p["program"].endswith("_baseColor"))
        self.assertEqual(base["inputs"]["inputTex"], "node_1_out")
        self.assertEqual(agent["inputs"]["baseColorTex"], base["outputs"]["fragColor"])
        self.assertEqual(agent["uniforms"]["diffuseActive"], 0)

    def test_surface_globals_carry_no_uniform_spec_entry(self):
        _, agent = agent_pass("flow")
        self.assertNotIn("heightTex", agent.get("uniformSpecs", {}))
        self.assertNotIn("diffuseTex", agent.get("uniformSpecs", {}))

    def test_fieldTex_alias_compiles_with_s007_to_the_same_graph(self):
        # Upstream 27a2b58f + 2.x ALIAS_EOL_DATE: fieldTex stays accepted as a
        # deprecated alias for heightTex until 2028-06-01; the validator
        # rewrites it and warns S007.
        for effect in ("flow", "dla", "physarum"):
            with self.subTest(effect=effect):
                aliased = compile(
                    f"search synth, render, points\n"
                    f"noise(seed: 1).write(o1)\n"
                    f"noise(seed: 2).pointsEmit().{effect}(fieldTex: read(o1)).write(o0)\n"
                    f"render(o0)"
                )
                self.assertEqual(
                    [(d.get("code"), d.get("severity")) for d in aliased["diagnostics"]],
                    [("S007", "warning")],
                    aliased["diagnostics"],
                )
                self.assertIn("'fieldTex'", aliased["diagnostics"][0]["message"])
                self.assertIn("'heightTex'", aliased["diagnostics"][0]["message"])
                canonical = compile(
                    f"search synth, render, points\n"
                    f"noise(seed: 1).write(o1)\n"
                    f"noise(seed: 2).pointsEmit().{effect}(heightTex: read(o1)).write(o0)\n"
                    f"render(o0)"
                )
                self.assertFalse(
                    any(d.get("severity") == "error" for d in canonical["diagnostics"]),
                    canonical["diagnostics"],
                )
                aliased_graph = compile_graph(
                    f"search synth, render, points\n"
                    f"noise(seed: 1).write(o1)\n"
                    f"noise(seed: 2).pointsEmit().{effect}(fieldTex: read(o1)).write(o0)\n"
                    f"render(o0)"
                )
                canonical_graph = compile_graph(
                    f"search synth, render, points\n"
                    f"noise(seed: 1).write(o1)\n"
                    f"noise(seed: 2).pointsEmit().{effect}(heightTex: read(o1)).write(o0)\n"
                    f"render(o0)"
                )
                self.assertEqual(
                    {k: v for k, v in aliased_graph.items() if k not in ("id", "source")},
                    {k: v for k, v in canonical_graph.items() if k not in ("id", "source")},
                )
                agents = [p for p in aliased_graph["passes"]
                          if str(p.get("effectKey") or "").endswith("." + effect)
                          and p["program"].endswith("_agent")]
                self.assertEqual(agents[0]["inputs"]["heightTex"], "global_o1")

    def test_alias_resolution_rewrites_and_warns(self):
        # The registry-side resolver (paramAliases.resolveParamAliases) renames
        # in place, lets the canonical key win, and warns once per alias.
        from noisemaker_blender.compiler import ops as ops_mod
        ops_mod.rebuild()
        ops_mod._PARAM_ALIASES["points.flow"] = {"fieldTex": "heightTex"}
        try:
            kwargs = {"fieldTex": 1}
            warnings = ops_mod.resolve_param_aliases("points.flow", kwargs)
            self.assertEqual(kwargs, {"heightTex": 1})
            self.assertEqual(len(warnings), 1)
            self.assertIn("param 'fieldTex' is deprecated, use 'heightTex' instead", warnings[0])
            self.assertIn("2028-06-01", warnings[0])
            both = {"fieldTex": 1, "heightTex": 2}
            warnings = ops_mod.resolve_param_aliases("points.flow", both)
            self.assertEqual(both, {"heightTex": 2})
            self.assertEqual(len(warnings), 1)
        finally:
            ops_mod.rebuild()

    def test_height_map_is_listed_before_diffuse_map(self):
        # Upstream 663e7ab..12751c78: every particle behavior lists its height
        # map before its diffuse map, as heightGrid does.
        import json
        for name in ("flow", "dla", "physarum", "hydraulic", "heightGrid"):
            with self.subTest(effect=name):
                defn = json.loads((ROOT / "blender/noisemaker_blender/effects/points" / f"{name}.json").read_text())
                keys = list(defn["globals"].keys())
                self.assertIn("heightTex", keys)
                self.assertLess(keys.index("heightTex"), keys.index("diffuseTex"))

    def test_agent_base_color_contract(self):
        # Upstream 663e7ab..12751c78 adds a per-behavior base-color texture,
        # a fourth MRT slot, and keeps the agent's own color there while a
        # diffuse map recolors it. life keeps its data output and is excluded.
        import json
        effects = ("flow", "dla", "physarum", "hydraulic", "attractor",
                   "buddhabrot", "flock", "physical", "lenia")
        for name in effects:
            with self.subTest(effect=name):
                defn = json.loads((ROOT / "blender/noisemaker_blender/effects/points" / f"{name}.json").read_text())
                texture = defn["textures"]["global_%s_base_color" % name]
                self.assertEqual(texture["format"], "rgba8")
                self.assertEqual(texture["width"],
                                 {"param": "stateSize", "default": 256})
                self.assertEqual(texture["height"],
                                 {"param": "stateSize", "default": 256})
                agent = next(p for p in defn["passes"] if p["program"] in ("agent", "agentField"))
                self.assertEqual(agent["drawBuffers"], 4)
                self.assertEqual(agent["inputs"]["baseColorTex"], "global_%s_base_color" % name)
                self.assertEqual(agent["outputs"]["outBaseColor"], "global_%s_base_color" % name)
                frag_name = "agentField.frag" if name == "lenia" else "agent.frag"
                path = ROOT / "blender/noisemaker_blender/shaders/effects/points" / name / frag_name
                frag = path.read_text()
                descriptor = json.loads(path.with_suffix(".createinfo.json").read_text())
                self.assertIn(["FLOAT_2D", "baseColorTex"], [s[1:] for s in descriptor["samplers"]])
                self.assertIn([3, "VEC4", "outBaseColor"], descriptor["fragmentOut"])
                self.assertIn("outBaseColor = keptBaseColor(", frag)

    def test_agent_base_color_graph_scope(self):
        # On 2.x definitions (carrying explicit cooperatingGroups), each
        # behavior's base-color texture is private (chain-scoped) while still
        # inheriting the emitter's particle stateSize dimension. Pre-2.x
        # catalog JSONs without cooperatingGroups keep particle-pipeline scope.
        import json
        defn = json.load(open(ROOT / "blender/noisemaker_blender/effects/points/flow.json"))
        expected_scope = "chain_1" if "cooperatingGroups" in defn else "node_3"
        graph = compile_graph(
            "search synth, render, points\n"
            "noise(seed: 1).write(o1)\n"
            "noise(seed: 2).pointsEmit().flow(heightTex: read(o1)).write(o0)\n"
            "render(o0)"
        )
        passes = [p for p in graph["passes"] if p["program"].endswith("_agent")]
        self.assertEqual(passes[0]["outputs"]["outBaseColor"], f"global_flow_base_color_{expected_scope}")
        self.assertEqual(passes[0]["inputs"]["baseColorTex"], passes[0]["outputs"]["outBaseColor"])
        self.assertEqual(graph["textures"][f"global_flow_base_color_{expected_scope}"]["width"]["param"], "stateSize_node_3")

    def test_emitter_surface_is_inherited_by_omitting_steps_only(self):
        # A surface named on the emitter is inherited by later steps of the
        # same particle pipeline, per surface: an inherited heightTex leaves
        # diffuseTex at its own default. Inheritance applies only to a step
        # that omits the surface. A step that names it takes only its own
        # value, and a later omitting step inherits the emitter's value again:
        # an explicit "none" scopes to the step that names it and does not
        # latch, so it must not be read as "off from then on".
        def surfaces(dsl, keys=("flow", "dla", "physarum")):
            graph = compile_graph(
                "search synth, render, points\n"
                "noise(seed: 1).write(o1)\n"
                "noise(seed: 4).write(o2)\n" + dsl + "\nrender(o0)"
            )
            suffixes = tuple("." + key for key in keys)
            return [(p["effectKey"], p["inputs"]["heightTex"],
                     p["uniforms"]["fieldActive"], p["inputs"]["diffuseTex"],
                     p["uniforms"]["diffuseActive"])
                    for p in graph["passes"]
                    if p["program"].endswith("_agent")
                    and str(p.get("effectKey") or "").endswith(suffixes)]

        # Only heightTex is named on the emitter: both later steps inherit it,
        # while diffuseTex stays at its inactive default.
        self.assertEqual(
            surfaces("noise(seed: 2).pointsEmit(heightTex: read(o1))"
                     ".flow().dla().write(o0)"),
            [("points.flow", "global_o1", 1, "none", 0),
             ("points.dla", "global_o1", 1, "none", 0)])

        # Only diffuseTex is named: the other surface is untouched.
        self.assertEqual(
            surfaces("noise(seed: 2).pointsEmit(diffuseTex: read(o1))"
                     ".dla().flow().write(o0)"),
            [("points.dla", "none", 0, "global_o1", 1),
             ("points.flow", "none", 0, "global_o1", 1)])

        # Emitter names both surfaces, a middle step turns heightTex off with
        # an explicit "none", and the last step omits it again. The none is
        # scoped to its own step; inheritance resumes after it. diffuseActive
        # stays 1 throughout, so the last step's fieldActive=1 cannot pass
        # just because the pipeline never carried a surface at all.
        self.assertEqual(
            surfaces("noise(seed: 2)"
                     ".pointsEmit(heightTex: read(o1), diffuseTex: read(o1))"
                     ".flow().dla(heightTex: none).physarum().write(o0)"),
            [("points.flow", "global_o1", 1, "global_o1", 1),
             ("points.dla", "none", 0, "global_o1", 1),
             ("points.physarum", "global_o1", 1, "global_o1", 1)])

        # Differential control for the case above: swapping that mid-chain
        # ``none`` for an omitted surface changes only the step that named
        # it. Every later step keeps the same surface and the same active
        # flag, so ``none`` is scoped to its own step and never latches for
        # the rest of the chain.
        base = ("noise(seed: 2)"
                ".pointsEmit(heightTex: read(o1), diffuseTex: read(o1))")
        stopped = surfaces(base + ".flow().dla(heightTex: none).physarum().write(o0)")
        omitted = surfaces(base + ".flow().dla().physarum().write(o0)")
        self.assertEqual([row[0] for row in stopped],
                         ["points.flow", "points.dla", "points.physarum"])
        self.assertEqual(stopped[0], omitted[0])
        self.assertEqual(stopped[2], omitted[2])
        self.assertEqual(stopped[1][1:3], ("none", 0))
        self.assertEqual(omitted[1][1:3], ("global_o1", 1))

        # A middle step's explicit read covers only the step that names it:
        # the next omitting step goes back to the emitter's "none". This is
        # not vacuous through the active flag: the emitter really carried no
        # surface, and the middle step's read must not become the inherited
        # source for the step after it.
        self.assertEqual(
            surfaces("noise(seed: 2).pointsEmit(heightTex: none)"
                     ".flow(heightTex: read(o1)).dla().write(o0)"),
            [("points.flow", "global_o1", 1, "none", 0),
             ("points.dla", "none", 0, "none", 0)])

        # Same rule with an emitter surface present: a middle step's own read
        # is not promoted into the chain's inherited value, so the step after
        # it falls back to the emitter's surface. o1 and o2 differ here, so
        # the two outcomes cannot be confused.
        self.assertEqual(
            surfaces("noise(seed: 2).pointsEmit(heightTex: read(o1))"
                     ".flow(heightTex: read(o2)).dla().write(o0)"),
            [("points.flow", "global_o2", 1, "none", 0),
             ("points.dla", "global_o1", 1, "none", 0)])

        # A second particle pipeline starts fresh instead of inheriting the
        # first pipeline's surfaces.
        self.assertEqual(
            surfaces("noise(seed: 2).pointsEmit(heightTex: read(o1))"
                     ".flow().write(o0)\n"
                     "noise(seed: 3).pointsEmit(diffuseTex: read(o1))"
                     ".dla().write(o0)"),
            [("points.flow", "global_o1", 1, "none", 0),
             ("points.dla", "none", 0, "global_o1", 1)])

    def test_oversized_integer_in_an_oscillator_range_resolves_to_its_fallback(self):
        # ``math.isfinite`` raises OverflowError, not TypeError, for an int too
        # large to convert to a float. A resolved uniform must not leak that
        # error out of the public resolver: a non-finite bound is ignored, so
        # the oscillator keeps its unscaled value instead of being scaled to
        # the bad range.
        from noisemaker_blender.runtime.pipeline import resolve_uniform_value
        huge = 10 ** 400
        base = {"type": "Oscillator", "oscType": 0, "speed": 1, "offset": 0, "seed": 0}

        def resolve(**bounds):
            return resolve_uniform_value(dict(base, **bounds), 0.5, {})

        # Scaled control: a finite range really moves the value, so the
        # assertions below cannot pass by the resolver ignoring ranges.
        self.assertEqual(resolve(min=0, max=10), 10.0)
        self.assertEqual(resolve(min=5, max=9), 9.0)
        for bounds in ({"min": huge, "max": 1},
                       {"min": 0, "max": huge},
                       {"min": float("-inf"), "max": 1},
                       {"min": 0, "max": float("nan")},
                       {"min": 0, "max": float("inf")}):
            with self.subTest(bounds=bounds):
                self.assertEqual(resolve(**bounds), 1.0)
        # The range carried on the parameter spec takes the same path: a
        # non-finite bound leaves the already-scaled value alone, while a
        # finite one still applies.
        self.assertEqual(resolve_uniform_value(dict(base, min=0, max=100), 0.5,
                                               {"min": huge, "max": 1}), 100.0)
        self.assertEqual(resolve_uniform_value(dict(base, min=0, max=100), 0.5,
                                               {"min": 0, "max": float("nan")}), 100.0)
        self.assertEqual(resolve_uniform_value(dict(base, min=0, max=100), 0.5,
                                               {"min": 0, "max": 10}), 1000.0)

    def test_base_color_memory_sizes_like_pointsEmit_when_stateSize_is_a_function(self):
        from noisemaker_blender.runtime.graph_loader import Graph
        from noisemaker_blender.runtime.pipeline import (
            _resolve_graph_texture_size_functions, collect_default_uniforms, resolve_dimension)
        for name in ("flow", "dla", "physarum", "hydraulic", "attractor",
                     "buddhabrot", "flock", "physical", "lenia"):
            with self.subTest(effect=name):
                dsl = (
                    "search synth, render, points\n"
                    "noise().pointsEmit(stateSize: () => 128).%s().write(o0)\n"
                    "render(o0)" % name
                )
                graph = compile_graph(dsl)
                specs = graph["textures"]
                state = specs["global_xyz_node_1"]
                mem_key = (
                    f"global_{name}_base_color_chain_0"
                    if f"global_{name}_base_color_chain_0" in specs
                    else f"global_{name}_base_color_node_1"
                )
                memory = specs[mem_key]
                runtime_graph = Graph(graph)
                _resolve_graph_texture_size_functions(runtime_graph)
                uniforms = collect_default_uniforms(runtime_graph)
                for axis in ("width", "height"):
                    self.assertEqual(resolve_dimension(state[axis], 512, uniforms), 128)
                    self.assertEqual(resolve_dimension(memory[axis], 512, uniforms), 128)


if __name__ == "__main__":
    unittest.main()
