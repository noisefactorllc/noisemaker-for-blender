// golden-provenance.mjs — the renderer authority and the provenance record for
// reference goldens, shared by parity/golden-cdp.mjs (minting) and checked by
// scripts/parity-summary (grading).
//
// parity/authority-renderer declares the renderer the authority goldens are
// minted on: a golden counts only when the WebGL2 renderer string it was
// minted on contains that declaration and is not SwiftShader. provenance.json
// binds each golden to its sha256, fixture DSL, reference revision, renderer,
// and capture protocol.
import fs from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'
import { fileURLToPath } from 'node:url'

const HARNESS_SHA256 = crypto.createHash('sha256')
  .update(fs.readFileSync(new URL('./golden-cdp.mjs', import.meta.url))).digest('hex')
const AUTHORITY_RENDERER = path.join(path.dirname(fileURLToPath(import.meta.url)), 'authority-renderer')

export function declaredRenderer () {
  const declared = fs.readFileSync(AUTHORITY_RENDERER, 'utf8').trim()
  if (!declared) throw new Error(`${AUTHORITY_RENDERER} declares no renderer`)
  return declared
}

export function isAuthorityRenderer (renderer, declared = declaredRenderer()) {
  return typeof renderer === 'string' && !/swiftshader/i.test(renderer) && renderer.includes(declared)
}

// Record <outDir>/<name>.golden.png in <outDir>/provenance.json. Refuses a
// renderer that is not the declared authority, so no golden from another
// renderer can be attributed to it.
export function recordGolden (outDir, name, { referenceRevision, renderer, protocol, dslSha256 }) {
  const declared = declaredRenderer()
  if (!isAuthorityRenderer(renderer, declared)) {
    throw new Error(`${name}: renderer ${JSON.stringify(renderer ?? null)} is not the declared authority ` +
      `"${declared}" (parity/authority-renderer)`)
  }
  const square = protocol && Number.isInteger(protocol.size) && protocol.size > 0 &&
    !('width' in protocol) && !('height' in protocol)
  const rectangular = protocol && Number.isInteger(protocol.width) && protocol.width > 0 &&
    Number.isInteger(protocol.height) && protocol.height > 0 && !('size' in protocol)
  if ((!square && !rectangular) || !Number.isFinite(protocol.time) ||
      !Number.isInteger(protocol.frames) || !Number.isFinite(protocol.timestep)) {
    throw new Error(`${name}: missing or invalid render protocol`)
  }
  if (typeof dslSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(dslSha256)) {
    throw new Error(`${name}: missing or invalid fixture DSL SHA-256`)
  }
  if ('inputs_sha256' in protocol && (typeof protocol.inputs_sha256 !== 'string' ||
      !/^[0-9a-f]{64}$/.test(protocol.inputs_sha256))) {
    throw new Error(`${name}: invalid input fixture SHA-256`)
  }
  const png = fs.readFileSync(path.join(outDir, `${name}.golden.png`))
  if (rectangular && (png.length < 24 || png.readUInt32BE(16) !== protocol.width ||
      png.readUInt32BE(20) !== protocol.height)) {
    throw new Error(`${name}: PNG dimensions do not match render protocol`)
  }
  const pvPath = path.join(outDir, 'provenance.json')
  let pv
  try { pv = JSON.parse(fs.readFileSync(pvPath, 'utf8')) } catch (e) { pv = { files: {} } }
  pv.reference_revision = referenceRevision || null
  pv.renderer = renderer
  pv.files = pv.files || {}
  pv.files[name] = {
    sha256: crypto.createHash('sha256').update(png).digest('hex'),
    bytes: png.length,
    reference_revision: referenceRevision || null,
    renderer,
    protocol,
    dsl_sha256: dslSha256,
    harness_sha256: HARNESS_SHA256,
  }
  fs.writeFileSync(pvPath, JSON.stringify(pv, null, 2) + '\n')
  return pv.files[name]
}
