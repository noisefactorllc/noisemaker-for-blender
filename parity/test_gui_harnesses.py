"""Contract tests for scripts/gui-harnesses, the GPU job's native harness runner.

Most GUI harnesses quit Blender with exit code 0 whether they pass or fail, so
the runner grades each from its marker lines and JSON evidence. These tests
run the runner against a stand-in Blender that writes a harness's passing
evidence, or breaks exactly one piece of it while still exiting 0, and check
that the runner fails exactly that harness. They also check that no excluded
harness is ever started, how each Blender process is launched, and that a
hanging Blender is stopped.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / 'scripts' / 'gui-harnesses'
FIXTURE = ROOT / 'blender' / 'harness' / 'fixtures' / 'adjust.golden.png'

FAKE_BLENDER = r'''#!/usr/bin/env python3
import json, os, re, shutil, struct, sys, time, zlib
argv = sys.argv[1:]
with open(os.environ['FAKE_CALLS'], 'a') as calls:
    calls.write(json.dumps({'argv': argv, 'user': os.environ.get('BLENDER_USER_RESOURCES'),
                            'phase': os.environ.get('NM_GN_PHASE') or os.environ.get('NM_LIVE_PHASE') or os.environ.get('NM_HOSTWORKFLOWS')}) + '\n')
script = argv[argv.index('--python') + 1]
name = os.path.basename(script)
phase = os.environ.get('NM_GN_PHASE') or os.environ.get('NM_LIVE_PHASE') or os.environ.get('NM_HOSTWORKFLOWS') or ''
label = name + (':' + phase if phase else '')
bad = os.environ.get('FAKE_BREAK') in (name, label)
silent = os.environ.get('FAKE_BREAK') == name + '#silent'
if os.environ.get('FAKE_HANG') == name:
    time.sleep(120)
ev = os.environ.get('NM_EVIDENCE_DIR', '')
def out(line): print(line, flush=True)
def save(path, value): open(path, 'w').write(json.dumps(value))
def png(colour):
    row = b'\x00' + bytes(colour)
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(row)) + chunk(b'IEND', b'')
if name == 'render_all.py':
    for job in json.loads(os.environ['NM_JOBS']):
        shutil.copy(os.environ['FAKE_FIXTURE'], job['out'])
elif name == 'test_bake_ownership.py':
    for check in sorted(set(re.findall(r'check\("([a-z0-9-]+)"', open(script).read()))):
        if not (silent and check == 'modal-completes'):
            out('  %-6s %s %s' % ('FAIL' if bad and check == 'modal-completes' else 'OK', check, ''))
elif name == 'test_final_render.py':
    save(ev + '/final_render.json', dict({'status': 'passed'}, **({'error': 'shutdown raised'} if bad else {})))
    out('FINAL RENDER PASS 6')
elif name == 'test_frame_cache_background.py':
    save(ev + '/background_cache.json', {'status': 'failed' if bad else 'passed'})
    out('BACKGROUND CACHE PASS 2')
elif name == 'test_host_inputs.py':
    save(os.environ['NMR_INPUT_EVIDENCE'], {'passed': not bad})
elif name == 'test_host_workflows.py':
    blend = os.environ['NM_SAVE_BLEND']
    if phase == '1':
        open(blend, 'w').write('blend')
        open(blend + '.png', 'wb').write(png((10, 20, 30, 255)))
    else:
        open(blend + '.reopen.png', 'wb').write(png((10, 20, 31 if bad else 30, 255)))
    out('HOSTWORKFLOWS SESSION%s PASS' % phase)
elif name == 'test_hsv_sector_wrap.py':
    out('HSV-WRAP FAIL: h = 1.0 renders black' if bad else 'HSV-WRAP PASS: every hue')
elif name == 'test_integration.py':
    out('  INVARIANT B skipped: golden not present' if bad else '  INVARIANT B (bake == golden):          max-abs-diff=0')
    for stem in ('bRUa1g', 'kQ_2mw', 'MQ2ojg'):
        out('  sweep OK   C(compile_graph==graph.json) max-diff=0  [%s]' % stem)
    out('INTEGRATION PASS - DSL -> operator -> Image')
elif name == 'test_live_interactive.py':
    save(ev + '/interactive.json', {'success': not bad})
elif name == 'test_live_preview.py':
    save(ev + '/result.json', {'success': not bad})
elif name == 'test_prepared_geometry.py':
    save(ev + ('/gn_prepare.json' if phase == 'prepare' else '/gn_consume.json'), {'status': 'failed' if bad else 'passed'})
elif name == 'test_render_session_native.py':
    save(ev + '/render_session.json', {'status': 'failed' if bad else 'passed'})
elif name == 'test_save_reopen_live.py':
    if phase == 'create':
        open(ev + '/live-instance.blend', 'w').write('blend')
    if phase == 'verify':
        open(ev + '/post-redo.blend', 'w').write('blend')
    save(ev + '/' + phase + '.json', {'success': not bad})
elif name == 'test_shader_catalog_native.py':
    save(ev + '/shader_catalog.json', {'status': 'failed' if bad else 'qualified_with_known_unsupported'})
elif name == 'test_timeline.py':
    save(ev + '/timeline.json', {'passed': not bad})
else:
    sys.exit('the stand-in Blender has no behaviour for ' + name)
'''

FAKE_NODE = '''#!/bin/sh
for last; do :; done
printf '{}' > "$last"
'''

BREAKS = [
    'test_bake_ownership.py', 'test_bake_ownership.py#silent', 'test_final_render.py', 'test_frame_cache_background.py', 'test_host_inputs.py',
    'test_host_workflows.py:2', 'test_hsv_sector_wrap.py', 'test_integration.py', 'test_live_interactive.py',
    'test_live_preview.py', 'test_prepared_geometry.py:prepare', 'test_prepared_geometry.py:consume',
    'test_render_session_native.py', 'test_save_reopen_live.py:create', 'test_save_reopen_live.py:verify',
    'test_save_reopen_live.py:post_redo_verify', 'test_shader_catalog_native.py', 'test_timeline.py',
]
# The harness whose result a broken phase decides.
OWNER = {'test_frame_cache_background.py': 'test_final_render.py'}


def load_runner():
    loader = importlib.machinery.SourceFileLoader('gui_harnesses', str(RUNNER))
    spec = importlib.util.spec_from_loader('gui_harnesses', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class GuiHarnessRunnerTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.bin = base / 'bin'
        self.bin.mkdir()
        self.blender = self.bin / 'blender'
        self.blender.write_text(FAKE_BLENDER)
        self.blender.chmod(0o755)
        (self.bin / 'node').write_text(FAKE_NODE)
        (self.bin / 'node').chmod(0o755)
        self.reference = base / 'reference'
        (self.reference / 'shaders').mkdir(parents=True)
        self.base = base
        self.runs = 0

    def tearDown(self):
        self.tmp.cleanup()

    def run_runner(self, **env):
        self.runs += 1
        work = self.base / ('work-%d' % self.runs)
        calls = self.base / ('calls-%d.jsonl' % self.runs)
        full = dict(os.environ, PATH='%s%s%s' % (self.bin, os.pathsep, os.environ['PATH']), NM_BLENDER=str(self.blender),
                    NM_REFERENCE_ROOT=str(self.reference), NM_HARNESS_WORK=str(work), FAKE_CALLS=str(calls),
                    FAKE_FIXTURE=str(FIXTURE))
        full.pop('NM_HARNESS_ONLY', None)
        full.update(env)
        result = subprocess.run([sys.executable, str(RUNNER)], cwd=str(ROOT), env=full, capture_output=True, text=True, timeout=300)
        lines = calls.read_text().splitlines() if calls.exists() else []
        return result, [json.loads(line) for line in lines], work

    def verdicts(self, stdout):
        return dict(re.findall(r'(?m)^HARNESS (\S+) (PASS|FAIL)', stdout))

    def test_every_harness_passes_on_its_passing_evidence(self):
        result, calls, work = self.run_runner()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        runner = load_runner()
        self.assertEqual(self.verdicts(result.stdout), {name: 'PASS' for name, _ in runner.HARNESSES})
        summary = json.loads(re.search(r'(?m)^GUI-HARNESSES (.*)$', result.stdout).group(1))
        self.assertEqual((summary['expected'], summary['passed'], summary['failed']), (len(runner.HARNESSES), len(runner.HARNESSES), 0))
        started = {os.path.basename(call['argv'][call['argv'].index('--python') + 1]) for call in calls}
        self.assertFalse(started & set(runner.EXCLUDED), 'an excluded harness was started')
        for call in calls:
            self.assertTrue(call['user'] and Path(call['user']).resolve().is_relative_to(work.resolve()),
                            'each Blender gets user resources inside the work directory')
            self.assertIn('--python-exit-code', call['argv'])

    def test_each_broken_piece_of_evidence_fails_its_harness(self):
        for broken in BREAKS:
            with self.subTest(broken):
                result, _, _ = self.run_runner(FAKE_BREAK=broken)
                harness = re.split('[:#]', broken)[0]
                owner = OWNER.get(harness, harness)
                verdicts = self.verdicts(result.stdout)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(verdicts.pop(owner), 'FAIL', result.stdout)
                self.assertEqual(set(verdicts.values()), {'PASS'}, result.stdout)

    def test_each_process_is_launched_as_its_harness_requires(self):
        _, calls, _ = self.run_runner()
        def launches(name):
            return [call for call in calls if call['argv'][call['argv'].index('--python') + 1].endswith('/' + name)]
        for name in ('test_frame_cache_background.py',):
            self.assertTrue(all('--background' in call['argv'] for call in launches(name)), name)
        consume = [call for call in launches('test_prepared_geometry.py') if call['phase'] == 'consume']
        self.assertTrue(consume and '--background' in consume[0]['argv'])
        gui = [call for call in calls if '--background' not in call['argv']]
        self.assertGreater(len(gui), len(calls) // 2)
        sessions = launches('test_host_workflows.py')
        self.assertEqual([call['phase'] for call in sessions], ['1', '2'])
        self.assertTrue(all('--factory-startup' not in call['argv'] for call in sessions), 'session 2 reads the preferences session 1 saved')
        self.assertEqual(sessions[0]['user'], sessions[1]['user'])
        self.assertTrue(sessions[1]['argv'][sessions[1]['argv'].index('--python') - 3].endswith('hostworkflows.blend'))
        phases = launches('test_save_reopen_live.py')
        self.assertEqual([call['phase'] for call in phases], ['create', 'verify', 'post_redo_verify'])
        for call, blend in zip(phases[1:], ('live-instance.blend', 'post-redo.blend')):
            self.assertLess(next(i for i, arg in enumerate(call['argv']) if arg.endswith(blend)), call['argv'].index('--python'))
        others = [call for call in calls if call not in sessions]
        self.assertTrue(all('--factory-startup' in call['argv'] for call in others))

    def test_a_hanging_blender_is_stopped_and_fails_its_harness(self):
        result, _, _ = self.run_runner(FAKE_HANG='test_timeline.py', NM_HARNESS_TIMEOUT='3')
        self.assertEqual(result.returncode, 1)
        self.assertRegex(result.stdout, r'(?m)^HARNESS test_timeline\.py FAIL gui timed out after 3 s')

    def test_a_harness_neither_run_nor_excluded_fails_the_run(self):
        runner = load_runner()
        self.assertEqual(runner.unlisted(), [], 'every harness file is run or excluded')
        with tempfile.TemporaryDirectory() as tmp:
            for path in runner.HARNESS.glob('test_*.py'):
                (Path(tmp) / path.name).write_text('')
            (Path(tmp) / 'test_new_harness.py').write_text('')
            runner.HARNESS = Path(tmp)
            self.assertEqual(runner.unlisted(), ['test_new_harness.py'])

    def test_the_keyboard_and_mouse_harnesses_stay_excluded(self):
        runner = load_runner()
        self.assertTrue({'test_interactive_gui.py', 'test_interactive_mac.py', 'test_live_performance.py'} <= set(runner.EXCLUDED))
        self.assertFalse(set(runner.EXCLUDED) & {name for name, _ in runner.HARNESSES})

    def test_the_runner_needs_blender_and_the_reference(self):
        result, calls, _ = self.run_runner(NM_BLENDER=str(self.base / 'no-blender'))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(calls, [])
        result, calls, _ = self.run_runner(NM_REFERENCE_ROOT=str(self.base / 'no-reference'))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(calls, [])


if __name__ == '__main__':
    unittest.main()
