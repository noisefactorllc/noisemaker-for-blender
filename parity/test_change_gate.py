"""Contract tests for scripts/change-gate, the weekly GPU job's change gate.

The gate runs the GPU job on a manual dispatch, and on the schedule unless the
workflow's last successful scheduled run already tested main's head. A failure
to read or parse the GitHub API runs the job; it never skips on missing
evidence. These tests drive the script against a local stand-in for the API.
"""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / 'scripts' / 'change-gate'
HEAD = 'a' * 40
OLDER = 'b' * 40


class FakeApi:
    """A local HTTP server that answers the workflow-runs request."""

    def __init__(self, status=200, body=None, raw=None):
        self.requests = []
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                api.requests.append((self.path, dict(self.headers)))
                payload = raw if raw is not None else json.dumps(body if body is not None else {}).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def runs(*records):
    return {'total_count': len(records), 'workflow_runs': list(records)}


def record(sha, run_id=4242, **extra):
    row = {'id': run_id, 'head_sha': sha, 'event': 'schedule', 'conclusion': 'success',
           'status': 'completed', 'head_branch': 'main'}
    row.update(extra)
    return row


class ChangeGateTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = None

    def tearDown(self):
        if self.api is not None:
            self.api.close()
        self.tmp.cleanup()

    def gate(self, event='schedule', api=None, token='t0ken', url=None):
        out = Path(self.tmp.name) / 'output'
        summary = Path(self.tmp.name) / 'summary'
        out.write_text('')
        summary.write_text('')
        env = {
            'PATH': os.environ.get('PATH', ''),
            'GITHUB_EVENT_NAME': event,
            'GITHUB_SHA': HEAD,
            'GITHUB_REPOSITORY': 'example/repo',
            'GITHUB_API_URL': url or (api.url if api else 'http://127.0.0.1:9'),
            'GITHUB_OUTPUT': str(out),
            'GITHUB_STEP_SUMMARY': str(summary),
            'NM_GATE_WORKFLOW': 'gpu.yml',
        }
        if token is not None:
            env['GITHUB_TOKEN'] = token
        result = subprocess.run([sys.executable, str(GATE)], env=env, capture_output=True, text=True, timeout=60)
        return result, out.read_text(), summary.read_text()

    def serve(self, **kwargs):
        self.api = FakeApi(**kwargs)
        return self.api

    def test_a_manual_dispatch_always_runs_without_reading_the_api(self):
        api = self.serve(body=runs(record(HEAD)))
        result, out, summary = self.gate(event='workflow_dispatch', api=api)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(out, 'run=true\n')
        self.assertIn('manual dispatch', summary)
        self.assertEqual(api.requests, [])

    def test_an_unchanged_head_skips_and_names_the_passing_run(self):
        result, out, summary = self.gate(api=self.serve(body=runs(record(HEAD, run_id=987654))))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(out, 'run=false\n')
        self.assertIn('no change since %s, last passing run 987654' % HEAD, summary)

    def test_a_changed_head_runs(self):
        result, out, summary = self.gate(api=self.serve(body=runs(record(OLDER, run_id=111))))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(out, 'run=true\n')
        self.assertIn(OLDER, summary)
        self.assertIn(HEAD, summary)

    def test_no_earlier_successful_scheduled_run_runs(self):
        result, out, _ = self.gate(api=self.serve(body=runs()))
        self.assertEqual(out, 'run=true\n')

    def test_the_request_asks_for_the_last_successful_scheduled_run_on_main(self):
        api = self.serve(body=runs(record(HEAD)))
        self.gate(api=api)
        self.assertEqual(len(api.requests), 1)
        path, headers = api.requests[0]
        url = urlparse(path)
        self.assertEqual(url.path, '/repos/example/repo/actions/workflows/gpu.yml/runs')
        self.assertEqual(parse_qs(url.query), {'branch': ['main'], 'event': ['schedule'],
                                               'status': ['success'], 'per_page': ['1']})
        self.assertEqual(headers.get('Authorization'), 'Bearer t0ken')

    def test_every_failure_to_read_the_api_runs(self):
        cases = {
            'server error': dict(status=500, body={'message': 'boom'}),
            'forbidden': dict(status=403, body={'message': 'Resource not accessible by integration'}),
            'not json': dict(raw=b'<html>'),
            'no runs list': dict(body={'total_count': 1}),
            'no head sha': dict(body=runs({'id': 5, 'event': 'schedule', 'conclusion': 'success',
                                           'head_branch': 'main'})),
            'short head sha': dict(body=runs(record('abc'))),
            'not a scheduled run': dict(body=runs(record(HEAD, event='push'))),
            'not a success': dict(body=runs(record(HEAD, conclusion='failure'))),
            'another branch': dict(body=runs(record(HEAD, head_branch='feature'))),
            'no run id': dict(body=runs({'head_sha': HEAD, 'event': 'schedule', 'conclusion': 'success',
                                         'head_branch': 'main'})),
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                api = self.serve(**kwargs)
                result, out, summary = self.gate(api=api)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(out, 'run=true\n', summary)
                self.assertIn('could not read', summary)
                api.close()
                self.api = None

    def test_an_unreachable_api_or_a_missing_token_runs(self):
        result, out, summary = self.gate(url='http://127.0.0.1:9')
        self.assertEqual(out, 'run=true\n')
        self.assertIn('could not read', summary)
        result, out, summary = self.gate(api=self.serve(body=runs(record(HEAD))), token=None)
        self.assertEqual(out, 'run=true\n')
        self.assertIn('could not read', summary)

    def test_any_other_event_fails_the_gate(self):
        result, out, _ = self.gate(event='push', api=self.serve(body=runs(record(HEAD))))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(out, '')


if __name__ == '__main__':
    unittest.main()
