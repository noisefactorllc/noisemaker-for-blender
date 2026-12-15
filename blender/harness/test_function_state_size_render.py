"""Compare function-valued texture sizes with literal programs on the GPU.

Also render the GAP-028 program with pointsEmit(stateSize: () => 128) for 12
frames through noisemaker_blender.api and require a non-blank last frame.
"""
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path

import bpy

REPO = str(Path(__file__).resolve().parents[2])
sys.path.insert(0, os.path.join(REPO, "blender"))

GAP028_PROGRAM = (
    "search synth, filter, render, points, mixer\n"
    "perlin(scale: 35, colorMode: rgb).write(o1)\n"
    "noise(scaleX: 80, scaleY: 80, seed: 5, speed: 30)"
    ".subchain(name: \"agents\", id: \"agbasecolor\") { "
    ".pointsEmit(stateSize: () => 128)"
    ".physarum(diffuseTex: read(o1)).pointsRender(density: 50, intensity: 80) "
    "}.write(o0)\n"
    "render(o0)"
)
GAP028_FRAMES = 12
POINTS = (
    "search synth, filter, render, points, mixer\n"
    "perlin(scale: 35, colorMode: rgb).write(o1)\n"
    "noise(scaleX: 80, scaleY: 80, seed: 5, speed: 30)"
    ".subchain(name: \"agents\", id: \"agbasecolor\") { "
    ".pointsEmit(stateSize: SIZE)"
    ".physarum(diffuseTex: read(o1)).pointsRender(density: 50, intensity: 80) "
    "}.write(o0)\n"
    "render(o0)"
)
VOLUME = "search synth3d, render\nnoise3d(volumeSize: SIZE, seed: 1).render3d().write(o0)\nrender(o0)"
ZOOM = "search synth\nreactionDiffusion(zoom: SIZE, seed: 1).write(o0)\nrender(o0)"
SIZE = 128
CASES = (
    (POINTS, "global_xyz_node_4", 120, ((128, (128, 128)), (256, (256, 256)))),
    (VOLUME, "node_0_volumeCache", 2, ((16, (16, 256)), (32, (32, 1024)))),
    (ZOOM, "global_rd_state_chain_0", 10, ((4, (32, 32)), (8, (16, 16)))),
)


def render_gap028():
    from noisemaker_blender import api
    from noisemaker_blender.runtime.clock import FrameRequest

    print("STATE SIZE RENDER GAP028 PROGRAM " + json.dumps(GAP028_PROGRAM), flush=True)
    with api.open_session(api.compile(GAP028_PROGRAM), size=SIZE) as session:
        for index in range(1, GAP028_FRAMES + 1):
            output = session.evaluate(FrameRequest(frame=index, fps=24))
        last = session.read_quantized(output)
    flat = last.reshape(-1, 4)
    result = {
        "frames": GAP028_FRAMES,
        "size": [int(last.shape[1]), int(last.shape[0])],
        "alpha_nonzero": int((flat[:, 3] > 0).sum()),
        "color_varied": bool(((flat[:, :3] != flat[0, :3]).any(axis=1)).any()),
    }
    print("STATE SIZE RENDER GAP028 " + json.dumps(result), flush=True)
    if result["size"] != [SIZE, SIZE]:
        raise AssertionError(f"gap028: expected size {SIZE}, got {result['size']}")
    if result["alpha_nonzero"] == 0 or not result["color_varied"]:
        raise AssertionError("gap028: blank last frame")
    return result


def render_last_frame(source, texture, frames):
    from noisemaker_blender import api
    from noisemaker_blender.runtime.clock import FrameRequest

    with api.open_session(api.compile(source), size=SIZE) as session:
        for index in range(1, frames + 1):
            output = session.evaluate(FrameRequest(frame=index, fps=24))
        last = session.read_quantized(output)
        dims = session.backend.tex_dims[texture]
    flat = last.reshape(-1, 4)
    if not (flat[:, 3] > 0).any() or not (flat[:, :3] != flat[0, :3]).any():
        raise AssertionError(f"{texture}: blank last frame")
    return dims, flat


def compare(source, texture, frames, value, expected):
    fixed_size, fixed = render_last_frame(source.replace("SIZE", f"x{value}"), texture, frames)
    func_size, func = render_last_frame(source.replace("SIZE", f"() => {value}"), texture, frames)
    different = int((func != fixed).any(axis=1).sum())
    print(f"{texture} value={value} function={func_size} fixed={fixed_size} "
          f"different_pixels={different}/{len(fixed)}", flush=True)
    if fixed_size != expected or func_size != expected or different:
        raise AssertionError(f"{texture}: expected {expected} and identical frames")


def host_info():
    revision = "unknown"
    try:
        revision = subprocess.run(
            ["git", "-C", REPO, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=30).stdout.strip() or "unknown"
    except Exception:
        pass
    renderer = "unknown"
    try:
        import gpu
        renderer = gpu.platform.renderer_get()
    except Exception:
        pass
    return {
        "blender": bpy.app.version_string,
        "platform": sys.platform,
        "renderer": renderer,
        "source": revision,
    }


def run():
    try:
        assert not bpy.app.background, \
            "the stateSize render needs a GUI GPU context, not --background"
        print("STATE SIZE RENDER HOST " + json.dumps(host_info()), flush=True)
        render_gap028()
        for source, texture, frames, pairs in CASES:
            for value, expected in pairs:
                compare(source, texture, frames, value, expected)
        print("STATE SIZE RENDER PASS", flush=True)
    except Exception:
        traceback.print_exc()
        print("STATE SIZE RENDER FAIL exception", flush=True)
    finally:
        bpy.ops.wm.quit_blender()
    return None


if __name__ == "__main__":
    if bpy.app.background:
        raise RuntimeError("run without --background: this script draws with the GPU")
    bpy.app.timers.register(run, first_interval=0.5)
