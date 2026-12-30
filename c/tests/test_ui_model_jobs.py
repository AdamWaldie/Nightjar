"""Models job identities survive simultaneous submissions and cancel independently."""
import concurrent.futures
import http.client
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

C = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(C))
SPEC = importlib.util.spec_from_file_location('ui_model_jobs', C.parent / 'ui/models.py')
models = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(models)


class ModelJobIdentityTests(unittest.TestCase):
    def setUp(self):
        models.JOBS.clear()
        self.addCleanup(models.JOBS.clear)

    def test_parallel_jobs_keep_distinct_registry_entries(self):
        with patch.object(models, 'time', SimpleNamespace(time=lambda: 1700000000.123)):
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                jobs = list(pool.map(lambda i: models.new_job('download', str(i)), range(64)))
        self.assertEqual(len({j['id'] for j in jobs}), 64)
        self.assertEqual(len(models.JOBS), 64)
        for job in jobs:
            self.assertIs(models.JOBS[job['id']], job)
            self.assertRegex(job['id'], r'^[0-9a-f]+$')
            self.assertEqual(job['started'], 1700000000.123)

    def test_a_second_start_of_one_model_returns_the_running_job(self):
        # #3425: two starts appended to one .part, and the corrupt file was reported done
        started = []
        entry = SimpleNamespace(id='m', name='m', repo='fixture/m', revision='main', include=(),
                                exclude=(), post_install=())
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(models, 'roots', return_value=[tmp]), \
                patch.object(models.setup_catalog, 'by_id', return_value=entry), \
                patch.object(models, 'threading', SimpleNamespace(
                    Thread=lambda **kw: SimpleNamespace(start=lambda: started.append(kw)))):
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                jobs = list(pool.map(lambda _: models.start_catalog_download('m'), range(8)))
            self.assertEqual(len({j['id'] for j in jobs}), 1)
            self.assertEqual(len(started), 1)
            jobs[0]['state'] = 'error'   # a finished job does not hold the place
            self.assertNotEqual(models.start_catalog_download('m')['id'], jobs[0]['id'])

    def test_the_picker_offers_a_version_that_runs_here(self):
        rows = [SimpleNamespace(key='sec-a', repo='o/A-GGUF', name='A', summary='', default='Q4_K_M')]
        def files(*names):
            return [{'path': n, 'size': size} for n, size in names]
        listing = files(('A-Q2_K.gguf', 10), ('A-Q4_K_M.gguf', 40), ('A-Q8_0.gguf', 80), ('A.mmproj-Q8_0.gguf', 5))
        tiers = lambda repo, v, mtp: ({}, {'disk_ok': True, 'ram': {'fits': v['bytes'] < 20}})      # noqa: E731
        import launch_models
        with tempfile.TemporaryDirectory() as tmp, patch.object(launch_models, 'SOURCES', rows), \
                patch.object(models, 'roots', return_value=[tmp]), patch.dict(models.CAL, {'from': 'x'}), \
                patch.object(models, 'gguf_tiers', side_effect=tiers), \
                patch.object(models.setup_download, 'list_repo_files', side_effect=OSError('HTTP Error 429')) as hub:
            models._picks.clear()
            self.addCleanup(models._picks.clear)
            row = models.picks('security')[0]
            self.assertIn('riprova', row['error'])               # not remembered: the next look asks again
            self.assertFalse(row['fits'])
            hub.side_effect, hub.return_value = None, listing
            with patch.object(models, 'gguf_tiers', side_effect=OSError('429')), patch.object(models, 'usable_ram', return_value=50):
                row = models.picks('security')[0]            # the header is refused: judged by its size, and not remembered
            self.assertEqual((row['quant'], row['fits'], 'error' in row), ('Q4_K_M', True, False))
            row = models.picks('security')[0]
            self.assertEqual((row['quant'], row['fits'], row['stem']), ('Q2_K', True, 'A-Q2_K'))
            self.assertEqual(row['dest'], str(Path(tmp).resolve() / 'A-Q2_K'))
            models.picks('security')
            self.assertEqual(hub.call_count, 3)
            self.assertEqual([v['quant'] for v in models.gguf_variants('o/A-GGUF')[0]], ['Q2_K', 'Q4_K_M', 'Q8_0'])

    def test_the_picker_prefers_a_version_that_runs_quickly(self):
        import launch_models
        rows = [SimpleNamespace(key='sec-q', repo='o/Q-GGUF', name='Q', summary='', default='Q8_0')]
        listing = [{'path': n, 'size': b} for n, b in (('Q-Q2_K.gguf', 10), ('Q-Q4_K_M.gguf', 40), ('Q-Q8_0.gguf', 80))]
        # the default Q8_0 and the mid quant only stream from the SSD (2-4 tok/s); the small one runs in RAM (15)
        fast = {10: {'disk_ok': True, 'ram': {'fits': True, 'est': 15}},
                40: {'disk_ok': True, 'ram': {'fits': False}, 'ssd': {'fits': True, 'est_lo': 4}},
                80: {'disk_ok': True, 'ram': {'fits': False}, 'ssd': {'fits': True, 'est_lo': 2}}}
        slow = {b: {'disk_ok': True, 'ram': {'fits': False}, 'ssd': {'fits': True, 'est_lo': 2}} for b in (10, 40, 80)}
        def run(speed):
            with tempfile.TemporaryDirectory() as tmp, patch.object(launch_models, 'SOURCES', rows), \
                    patch.object(models, 'roots', return_value=[tmp]), patch.dict(models.CAL, {'from': 'x'}), \
                    patch.object(models, 'gguf_tiers', side_effect=lambda repo, v, mtp: ({}, speed[v['bytes']])), \
                    patch.object(models.setup_download, 'list_repo_files', return_value=listing):
                models._picks.clear(); self.addCleanup(models._picks.clear)
                return models.picks('security')[0]
        row = run(fast)      # downshifts past the slow SSD quants to the small one that runs quickly in RAM
        self.assertEqual((row['quant'], row['quick'], row['tok_s'], row['fits']), ('Q2_K', True, 15, True))
        row = run(slow)      # nothing clears the floor: offers the largest that runs at all, marked not-quick
        self.assertEqual((row['quant'], row['quick'], row['fits']), ('Q8_0', False, True))

    def test_http_downloads_in_same_millisecond_list_and_cancel_independently(self):
        parked = threading.Event()
        condition = threading.Condition()
        workers, threads = [], []

        def download(job, *args):
            with condition:
                workers.append(job)
                threads.append(threading.current_thread())
                condition.notify_all()
            parked.wait(5)

        def entry(name):
            return SimpleNamespace(id=name, name=name, repo='fixture/' + name,
                revision='main', include=(), exclude=(), post_install=())

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(models, 'time', SimpleNamespace(time=lambda: 1700000000.123)), \
                patch.object(models, 'roots', return_value=[tmp]), \
                patch.object(models.setup_catalog, 'by_id', side_effect=entry), \
                patch.object(models.setup_download, 'hf_token', return_value=None), \
                patch.object(models.setup_download, 'list_repo_files', return_value=[]), \
                patch.object(models, 'run_download', side_effect=download):
            server = ThreadingHTTPServer(('127.0.0.1', 0), models.Handler)
            server.daemon_threads = True
            serve = threading.Thread(target=server.serve_forever, daemon=True)
            serve.start()

            def request(method, path, body=None):
                conn = http.client.HTTPConnection(*server.server_address, timeout=3)
                try:
                    conn.request(method, path, json.dumps(body) if body is not None else None,
                                 {'X-Colibri-UI': '1'})
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            try:
                status, first = request('POST', '/models/download', {'id': 'first'})
                self.assertEqual(status, 200)
                status, second = request('POST', '/models/download', {'id': 'second'})
                self.assertEqual(status, 200)
                with condition:
                    self.assertTrue(condition.wait_for(lambda: len(workers) == 2, timeout=2))
                self.assertNotEqual(first['id'], second['id'])
                status, listed = request('GET', '/models/jobs')
                self.assertEqual(status, 200)
                self.assertEqual({j['id'] for j in listed['jobs']}, {first['id'], second['id']})
                self.assertTrue(all('cancel' not in j for j in listed['jobs']))
                by_title = {j['title']: j for j in workers}
                self.assertEqual(request('POST', '/models/jobs/' + first['id'] + '/cancel', {})[0], 200)
                self.assertTrue(by_title['first']['cancel'])
                self.assertFalse(by_title['second']['cancel'])
                self.assertEqual(request('POST', '/models/jobs/' + second['id'] + '/cancel', {})[0], 200)
                self.assertTrue(by_title['second']['cancel'])
                self.assertEqual(request('POST', '/models/jobs/deadbeef/cancel', {})[0], 404)
            finally:
                parked.set()
                server.shutdown()
                server.server_close()
                serve.join(timeout=2)
                for thread in threads:
                    thread.join(timeout=2)
                    self.assertFalse(thread.is_alive())
                self.assertFalse(serve.is_alive())


if __name__ == '__main__':
    unittest.main()
