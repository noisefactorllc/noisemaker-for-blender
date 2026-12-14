"""Render pointsEmit(stateSize: () => 128) through the public session API.

A function-valued stateSize is never evaluated for texture sizing, and the
GPU backend must bind the unresolved wrapper the way the reference does
instead of raising TypeError. This script renders the program from the gap
report and requires a non-blank last frame.

Needs a GUI GPU context: run it from scripts/test on a host with a display,
or directly with a Blender that has a window. A --background run has no GPU
context and is refused.

The pass line records the Blender version, the GPU renderer and the source
revision so a run is bound to the engine and commit that produced it.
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

PROGRAM = (
    "search synth, filter, render, points, mixer\n"
    "perlin(scale: 35, colorMode: rgb).write(o1)\n"
    "noise(scaleX: 80, scaleY: 80, seed: 5, speed: 30)"
    ".subchain(name: \"agents\", id: \"agbasecolor\") { "
    ".pointsEmit(stateSize: () => 128)"
    ".physarum(diffuseTex: read(o1)).pointsRender(density: 50, intensity: 80) "
    "}.write(o0)\n"
    "render(o0)"
)
FRAMES = 12
SIZE = 128


def render_last_frame():
    from noisemaker_blender import api
    from noisemaker_blender.runtime.clock import FrameRequest

    program = api.compile(PROGRAM)
    last = None
    with api.open_session(program, size=SIZE) as session:
        for index in range(1, FRAMES + 1):
            output = session.evaluate(
                FrameRequest(frame=index, fps=24, fixed_step_seconds=1.0 / 24.0))
            last = session.read_quantized(output)
    flat = last.reshape(-1, 4)
    return {
        "shape": [int(last.shape[1]), int(last.shape[0])],
        "alpha_nonzero": int((flat[:, 3] > 0).sum()),
        "color_varied": bool(((flat[:, :3] != flat[0, :3]).any(axis=1)).any()),
    }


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
        result = render_last_frame()
        nonblank = result["alpha_nonzero"] > 0 and result["color_varied"]
        print("STATE SIZE RENDER RESULT " + json.dumps(result), flush=True)
        if not nonblank:
            print("STATE SIZE RENDER FAIL blank last frame", flush=True)
        else:
            print("STATE SIZE RENDER PASS", flush=True)
    except Exception:
        traceback.print_exc()
        print("STATE SIZE RENDER FAIL exception", flush=True)
    finally:
        bpy.ops.wm.quit_blender()
    return None


if bpy.app.background:
    raise RuntimeError("run without --background: this script draws with the GPU")
bpy.app.timers.register(run, first_interval=0.5)
