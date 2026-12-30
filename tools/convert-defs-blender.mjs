#!/usr/bin/env node
// convert-defs-blender.mjs — NORMALIZED effect-definition extractor for the
// in-Blender DSL->graph compiler port (stages 3-5: validator, expander, resources).
//
// Walks <ref>/shaders/effects/<ns>/<name>/definition.js, instantiates each
// reference Effect, and emits a NORMALIZED JSON port artifact to
//   blender/noisemaker_blender/effects/<namespace>/<func>.json
//
// This is a DERIVED artifact (exactly like the transpiled .frag shaders): it
// contains ONLY the fields the ported validator + expander + resource allocator
// read from an effect definition, re-serialized into the port's own stable shape.
// It is NOT a verbatim copy of definition.js — UI metadata, lifecycle hooks, and
// shader source are all dropped, and field order is fixed by this tool.
//
// The set of captured fields was derived by reading the reference:
//   * shaders/src/runtime/expander.js  — expand(): every effectDef.<X> access
//   * shaders/src/lang/validator.js     — validate(): consumes the `ops` registry,
//                                          which the bootstrap builds from globals
//   * shaders/src/runtime/effect.js     — the Effect class (assignable config keys)
//   * shaders/src/runtime/compiler.js   — extractTextureSpecs(): texture dims/format
// See SCHEMA below for the contract.
//
// Usage:
//   node convert-defs-blender.mjs            # extract ALL effects
//   node convert-defs-blender.mjs --dry-run  # count only, write nothing
//   node convert-defs-blender.mjs synth/noise  # one effect (ns/dirname)
//
// Env:
//   NM_REFERENCE_ROOT   reference engine source root (REQUIRED; no `..` default)

import { readFileSync, writeFileSync, readdirSync, statSync, mkdirSync, rmSync, existsSync } from 'node:fs'
import { join, dirname, resolve, basename } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))

if (!process.env.NM_REFERENCE_ROOT) {
  console.error('NM_REFERENCE_ROOT must point at the Noisemaker reference engine source root')
  process.exit(1)
}
const REFERENCE_ROOT = resolve(process.env.NM_REFERENCE_ROOT)
const SRC_INDEX = join(REFERENCE_ROOT, 'shaders', 'src', 'index.js')
const EFFECTS_DIR = join(REFERENCE_ROOT, 'shaders', 'effects')

// Output: the addon's effects/ package dir. The Python registry loads from here.
const OUT_DIR = process.env.NM_OUT_DIR
  ? resolve(process.env.NM_OUT_DIR)
  : resolve(__dirname, '..', 'blender', 'noisemaker_blender', 'effects')

// ---------------------------------------------------------------------------
// Reference engine bootstrap — LIFTED from tools/export-graph.mjs bootstrapReference().
//
// Effects do NOT self-register on import (definition.js only `export default new
// Effect(...)`). We mirror the registration the demo/tests perform: walk every
// effects/<ns>/<name>/definition.js, instantiate the Effect, infer the namespace
// from the directory when omitted, and register under all lookup-key forms.
//
// We DO NOT need compileGraph/registerOp/enums here (this tool emits data, not a
// graph), but we keep the same walk + namespace-inference + instantiation so the
// extracted set is identical to what the golden graph tooling registers.
// ---------------------------------------------------------------------------
async function collectEffects (filter) {
  // Import the index so the reference's module graph initializes identically to
  // export-graph.mjs (some effects pull shared helpers transitively). We don't
  // call into it, but importing keeps init side effects in lockstep.
  await import(pathToFileURL(SRC_INDEX).href)

  let validateEffectDefinition = null
  const validatorPath = join(REFERENCE_ROOT, 'shaders', 'src', 'runtime', 'effect-validator.js')
  if (existsSync(validatorPath)) {
    try {
      const validatorMod = await import(pathToFileURL(validatorPath).href)
      validateEffectDefinition = validatorMod.validateEffectDefinition || null
    } catch (err) {
      process.stderr.write(`[convert-defs] WARNING: failed to load effect-validator.js: ${err?.message || err}\n`)
    }
  }

  const out = []
  const namespaces = readdirSync(EFFECTS_DIR, { withFileTypes: true })
    .filter(d => d.isDirectory())
    .map(d => d.name)
    .sort()

  for (const namespace of namespaces) {
    const nsDir = join(EFFECTS_DIR, namespace)
    let effectNames
    try {
      effectNames = readdirSync(nsDir, { withFileTypes: true })
        .filter(d => d.isDirectory())
        .map(d => d.name)
        .sort()
    } catch {
      continue
    }
    for (const name of effectNames) {
      if (filter && `${namespace}/${name}` !== filter) continue
      const defPath = join(nsDir, name, 'definition.js')
      try { statSync(defPath) } catch { continue }
      let effectMod
      try {
        effectMod = await import(pathToFileURL(defPath).href)
      } catch (err) {
        process.stderr.write(`[convert-defs] import failure ${namespace}/${name}: ${err?.message || err}\n`)
        process.exitCode = 1
        continue
      }
      const def = effectMod.default
      const instance = (typeof def === 'function') ? new def() : def
      if (!instance) continue
      // 17 effect definitions omit an explicit `namespace:` field; the reference
      // infers it from the directory at registration. Mirror that here so the
      // normalized def (and its registry keys) carry the authoritative namespace.
      if (!instance.namespace) instance.namespace = namespace
      if (validateEffectDefinition) {
        const valErrors = validateEffectDefinition(instance)
        if (valErrors.length > 0) {
          process.stderr.write(`[convert-defs] validation failure for ${namespace}/${name}: ${valErrors.join('; ')}\n`)
          process.exitCode = 1
        }
      }
      out.push({ namespace, name, instance })
    }
  }
  return out
}

// ---------------------------------------------------------------------------
// NORMALIZED SCHEMA. Each emitted JSON object has this shape (fields omitted when
// the source effect doesn't define them, EXCEPT name/namespace/func/globals/
// passes/textures which are always present so consumers can rely on them):
//
// {
//   name, namespace, func,            // identity
//   tags,                             // [string] (optional)
//   externalTexture,                  // string (expander: media/text/meshLoader external input)
//   defaultProgram,                   // string (optional, informational)
//   hidden, deprecatedBy,             // optional flags
//   // Pipeline passthrough declarations (expander reads all of these):
//   outputTex, outputTex3d, outputGeo, outputXyz, outputVel, outputRgba,
//   // Per-program / single uniform layouts (expander attaches to programs):
//   uniformLayout, uniformLayouts,
//   globals: {                        // name -> spec, DECLARATION ORDER PRESERVED
//     <name>: {
//       type,                         // float|int|boolean|vec2|vec3|vec4|color|surface|member|palette|string|volume|geometry
//       default, uniform, define,
//       min, max, zero,
//       choices,                      // { memberName: number|null }  (null = group header)
//       enum, enumPath,               // external enum table ref
//       colorModeUniform,             // surface params: which uniform tracks none/not-none
//       defaultFrom                   // numeric params: inherit default from sibling arg
//     }
//   },
//   passes: [ {                       // ORDER PRESERVED
//     name, program,
//     inputs, outputs, uniforms,      // {} when absent
//     drawMode, drawBuffers,
//     count, countUniform,
//     repeat, blend, clear,
//     type, entryPoint,               // pass execution type / compute entry (defensive)
//     workgroups, storageBuffers, storageTextures  // WebGPU (defensive; unused today)
//   } ],
//   textures: {                       // name -> spec  (2D + 3D merged; 3D carry is3D)
//     <name>: { width, height, depth, is3D, format }
//   }
// }
//
// Dimension specs (width/height/depth) are passed through verbatim: a number, the
// string 'screen', or an object { param: <name>, default: <n> } / { screenDivide: <n> }.
// ---------------------------------------------------------------------------

function projectGlobal (spec) {
  const out = {}
  if (spec.type !== undefined) out.type = spec.type
  if (spec.default !== undefined) out.default = spec.default
  if (spec.uniform !== undefined) out.uniform = spec.uniform
  if (spec.define !== undefined) out.define = spec.define
  if (spec.min !== undefined) out.min = spec.min
  if (spec.max !== undefined) out.max = spec.max
  if (spec.zero !== undefined) out.zero = spec.zero
  // choices: keep group-header (null-valued) entries too — the validator/expander
  // skip them, but preserving them keeps member-index ordering identical to source.
  if (spec.choices !== undefined) out.choices = spec.choices
  if (spec.enum !== undefined) out.enum = spec.enum
  if (spec.enumPath !== undefined) out.enumPath = spec.enumPath
  if (spec.colorModeUniform !== undefined) out.colorModeUniform = spec.colorModeUniform
  if (spec.defaultFrom !== undefined) out.defaultFrom = spec.defaultFrom
  if (spec.inheritsSeed !== undefined) out.inheritsSeed = spec.inheritsSeed
  if (spec.unset !== undefined) out.unset = spec.unset
  if (spec.displayOrder !== undefined) out.displayOrder = spec.displayOrder
  if (spec.ui !== undefined && spec.ui !== null && typeof spec.ui === 'object') {
    const uiOut = {}
    if (spec.ui.category !== undefined) uiOut.category = spec.ui.category
    if (spec.ui.control !== undefined) uiOut.control = spec.ui.control
    if (Object.keys(uiOut).length > 0) out.ui = uiOut
  }
  return out
}

function projectGlobals (globals) {
  const out = {}
  if (!globals) return out
  // Object.entries preserves declaration order — parity-critical (palette index =
  // positional key order; compile-time-define suffix sorts names but defaults
  // resolve in declaration order). DO NOT sort.
  for (const [key, spec] of Object.entries(globals)) {
    out[key] = projectGlobal(spec || {})
  }
  return out
}

function projectPass (pass) {
  const out = { name: pass.name, program: pass.program }
  out.inputs = pass.inputs || {}
  out.outputs = pass.outputs || {}
  // Pass-level uniform->global mapping ({ uniformName: 'globalParamName' }).
  if (pass.uniforms !== undefined) out.uniforms = pass.uniforms
  else out.uniforms = {}
  // Execution modifiers (agent/compute/MRT/iterated passes). Captured only when
  // present so absence stays distinguishable from a 0/false value.
  if (pass.drawMode !== undefined) out.drawMode = pass.drawMode
  if (pass.drawBuffers !== undefined) out.drawBuffers = pass.drawBuffers
  if (pass.count !== undefined) out.count = pass.count
  if (pass.countUniform !== undefined) out.countUniform = pass.countUniform
  if (pass.repeat !== undefined) out.repeat = pass.repeat
  if (pass.blend !== undefined) out.blend = pass.blend
  // Pass-gating conditions ({ runIf:[{uniform,equals}], skipIf:[...] }). Captured here from the
  // effect def AND baked into the expanded/final graph by the in-engine expander (matching
  // reference 0ed489ec's expander.js, which now sets `conditions: passDef.conditions` on the
  // graph pass too) — pipeline.should_skip reads `pass.conditions` straight off the graph pass
  // it's executing.
  if (pass.conditions !== undefined) out.conditions = pass.conditions
  // Pass-level compile-time defines (pointsRender/pointsBillboardRender's per-viewMode deposit
  // variants, reference 0ed489ec: `defines: {VIEW_MODE: viewMode, ...}` from the definition's own
  // `.flatMap()`). The reference expander never puts these on the GRAPH pass either (only on the
  // program-name suffix — see expander.js's `programName += passDefineSuffix`), so this is read
  // by the in-engine expander to build that same suffix, not forwarded to the graph verbatim.
  if (pass.defines !== undefined) out.defines = pass.defines
  if (pass.clear !== undefined) out.clear = pass.clear
  if (pass.type !== undefined) out.type = pass.type
  if (pass.entryPoint !== undefined) out.entryPoint = pass.entryPoint
  // WebGPU-only (no current effect uses these, but the expander forwards them).
  if (pass.workgroups !== undefined) out.workgroups = pass.workgroups
  if (pass.storageBuffers !== undefined) out.storageBuffers = pass.storageBuffers
  if (pass.storageTextures !== undefined) out.storageTextures = pass.storageTextures
  if (pass.viewport !== undefined) out.viewport = pass.viewport
  if (pass.samplerTypes !== undefined) out.samplerTypes = pass.samplerTypes
  return out
}

function projectTexture (spec, is3D) {
  const t = {}
  if (spec.width !== undefined) t.width = spec.width
  if (spec.height !== undefined) t.height = spec.height
  if (spec.depth !== undefined) t.depth = spec.depth
  if (is3D || spec.is3D) t.is3D = true
  // Copy format ONLY when the reference declares it — the expander emits texture
  // specs verbatim (`{...spec}`), and its parity golden is dumped BEFORE the
  // `format || 'rgba16f'` default is applied (that default lives in the next
  // stage, extractTextureSpecs()). Baking the default in here would inject a
  // `format` key the reference spec doesn't have (e.g. navierStokes'
  // global_ns_smoothed), breaking expander parity. Defaulting stays downstream.
  if (spec.format !== undefined) t.format = spec.format
  if (spec.persistent !== undefined) t.persistent = spec.persistent
  if (spec.mipmaps !== undefined) t.mipmaps = spec.mipmaps
  if (spec.filter !== undefined) t.filter = spec.filter
  return t
}

function projectTextures (instance) {
  const out = {}
  if (instance.textures) {
    for (const [id, spec] of Object.entries(instance.textures)) {
      out[id] = projectTexture(spec || {}, false)
    }
  }
  // textures3d (none present today, but the expander reads it and tags is3D).
  if (instance.textures3d) {
    for (const [id, spec] of Object.entries(instance.textures3d)) {
      out[id] = projectTexture(spec || {}, true)
    }
  }
  return out
}

function normalizeEffect (instance, namespace, name) {
  const func = instance.func || name
  const def = {
    name: instance.name || func,
    namespace: instance.namespace || namespace,
    func
  }
  if (instance.tags !== undefined) def.tags = instance.tags
  // paramAliases: upstream 27a2b58f restores the registry for built-in effects
  // only. Portable registration still rejects the field (ops.register_portable
  // effect keeps its failure path), so it is extracted for the catalog only.
  if (instance.paramAliases !== undefined) def.paramAliases = instance.paramAliases
  // externalTexture: expander binds `${texRef}_step_${i}` for media/text/meshLoader.
  if (instance.externalTexture !== undefined) def.externalTexture = instance.externalTexture
  if (instance.externalMesh !== undefined) def.externalMesh = instance.externalMesh
  if (instance.defaultProgram !== undefined) def.defaultProgram = instance.defaultProgram
  if (instance.hidden) def.hidden = true
  if (instance.deprecatedBy !== undefined) def.deprecatedBy = instance.deprecatedBy
  // 2.x declarative metadata (tiling, loop level, cooperating state, shader includes, package markers).
  if (instance.tiling !== undefined) def.tiling = instance.tiling
  if (instance.tilingReason !== undefined) def.tilingReason = instance.tilingReason
  if (instance.samplingRadius !== undefined) def.samplingRadius = instance.samplingRadius
  if (instance.loopLevel !== undefined) def.loopLevel = instance.loopLevel
  if (instance.cooperatingGroups !== undefined) def.cooperatingGroups = instance.cooperatingGroups
  if (instance.includes !== undefined) def.includes = instance.includes
  if (instance.format !== undefined) def.format = instance.format
  if (instance.version !== undefined) def.version = instance.version
  if (instance.formatVersion !== undefined) def.formatVersion = instance.formatVersion
  // Uniform layouts — the expander copies these onto each program entry.
  if (instance.uniformLayout !== undefined) def.uniformLayout = instance.uniformLayout
  if (instance.uniformLayouts !== undefined) def.uniformLayouts = instance.uniformLayouts
  // Pipeline passthrough declarations — expander updates 2D/3D/agent cursors.
  if (instance.outputTex !== undefined) def.outputTex = instance.outputTex
  if (instance.outputTex3d !== undefined) def.outputTex3d = instance.outputTex3d
  if (instance.outputGeo !== undefined) def.outputGeo = instance.outputGeo
  if (instance.outputXyz !== undefined) def.outputXyz = instance.outputXyz
  if (instance.outputVel !== undefined) def.outputVel = instance.outputVel
  if (instance.outputRgba !== undefined) def.outputRgba = instance.outputRgba
  def.globals = projectGlobals(instance.globals)
  def.passes = (instance.passes || []).map(projectPass)
  def.textures = projectTextures(instance)
  return def
}

async function main () {
  const argv = process.argv.slice(2)
  const usage = 'Usage: convert-defs-blender.mjs [--dry-run] [namespace/effect]'
  const invalidFlag = argv.find(a => a.startsWith('-') && a !== '--dry-run')
  // `''` is an (empty) filter, not "no filter". Treating it as absent fell
  // through to the full clean regen below, silently deleting every namespace.
  const emptyFilter = argv.some(a => !a.startsWith('-') && a.trim() === '')
  const filters = argv.filter(a => !a.startsWith('-'))
  if (invalidFlag || emptyFilter || filters.length > 1) {
    const why = invalidFlag ? `Unknown option: ${invalidFlag}`
      : emptyFilter ? 'Empty effect filter' : 'Too many effect filters'
    throw new Error(`${usage}\n${why}`)
  }
  const dryRun = argv.includes('--dry-run')
  const filter = filters[0] || null

  const collected = await collectEffects(filter)
  if (process.exitCode) {
    throw new Error('[convert-defs] Aborting: validation or import errors encountered during collection')
  }
  // A filter that selects nothing is a mistyped id, not a successful empty
  // run: a bare `0`/exit 0 is indistinguishable from success, so name the id.
  if (filter && collected.length === 0) {
    throw new Error(`${usage}\nNo effect matched filter: ${filter}`)
  }

  // Clean regen: remove stale per-namespace dirs so a renamed/removed effect
  // doesn't leave an orphan JSON behind. Only when doing a full (unfiltered) run.
  if (!dryRun && !filter && existsSync(OUT_DIR)) {
    for (const entry of readdirSync(OUT_DIR, { withFileTypes: true })) {
      if (entry.isDirectory()) rmSync(join(OUT_DIR, entry.name), { recursive: true, force: true })
    }
  }

  let written = 0
  for (const { namespace, name, instance } of collected) {
    const def = normalizeEffect(instance, namespace, name)
    const outNsDir = join(OUT_DIR, def.namespace)
    const outPath = join(outNsDir, `${def.func}.json`)
    if (!dryRun) {
      mkdirSync(outNsDir, { recursive: true })
      writeFileSync(outPath, JSON.stringify(def, null, 2) + '\n')
    }
    written++
  }

  process.stderr.write(
    `[convert-defs] ${dryRun ? 'would extract' : 'extracted'} ${written} effect(s) -> ${OUT_DIR}\n`
  )
  // Print the count to stdout for easy scripting/verification.
  process.stdout.write(`${written}\n`)
}

if (basename(process.argv[1] || '') === 'convert-defs-blender.mjs') {
  main().catch(err => {
    process.stderr.write(`[convert-defs] FAILED: ${err?.stack || err?.message || JSON.stringify(err)}\n`)
    process.exit(1)
  })
}
