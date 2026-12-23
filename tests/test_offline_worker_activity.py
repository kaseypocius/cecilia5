"""Worker activity contracts without a display or native DSP.

A controlled subprocess handle blocks before reporting DSP progress. The real
worker pool/coordinator must still expose activity and an advancing elapsed time.
"""
from concurrent.futures import Future
import copy
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from Resources import OfflineRender as engine
from Resources.RenderMemory import MIB, WORKER_BASE_BYTES


class WorkerProgressReporterTests(unittest.TestCase):
    def test_analysis_start_offset_and_chunk_replay_report_their_own_progress(self):
        events = []
        reporter = engine._WorkerProgressReporter('test', 8.0, 2, events.append, analysis_warmup=2.0,
                                                   start_offset=1.0, replay_seconds=4.0)
        with patch.object(engine.time, 'monotonic', side_effect=range(1, 8)):
            reporter.begin_audio()
            reporter.setTime(0, 0, 1, 0)
            reporter.setTime(0, 0, 2, 500)
            reporter.setTime(0, 0, 4, 0)
            reporter.setTime(0, 0, 9, 0)
        self.assertEqual([e['detail'] for e in events], [
            'Analyzing spectral input', 'Analyzing spectral input', 'Replaying to start offset',
            'Replaying earlier audio', 'Rendering audio',
        ])
        self.assertEqual([e['phase_fraction'] for e in events], [0.0, .5, .5, .25, .5])
        self.assertTrue(all(e['phase'] == 'preparing' and 'fraction' not in e for e in events[:3]))
        self.assertEqual([e['fraction'] for e in events[3:]], [.125, .75])


def complete_output(spec):
    """Simulate the file written by a successful subprocess, including deferred stitching."""
    if spec.get('defer_replace'):
        path = Path(spec['staging_dir']) / 'audio.tmp'
        path.write_bytes(b'complete')
        return {'staged_path': str(path)}
    Path(spec['output_path']).write_bytes(b'complete')
    return {}


class ControlledWork:
    def __init__(self, held_command='render'):
        self.held_command = held_command
        self.entered = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.active = set()

    def handle_class(self):
        control = self

        class Handle:
            def __init__(self, worker_index):
                self.worker_index = worker_index
                self._closed = False
                self._lock = threading.Lock()
                self._proc = SimpleNamespace(pid=0, poll=lambda: 0 if self._closed else None)

            def execute(self, cmd, spec, cancel_event, on_progress=None, **kwargs):
                with self._lock:
                    with control.lock:
                        control.active.add(self.worker_index)
                    try:
                        if cmd == 'render' and on_progress:
                            on_progress(self.worker_index, {'phase':'preparing', 'detail':'Packing corpus audio',
                                                           'phase_fraction':.4})
                        if cmd == control.held_command:
                            control.entered.set()
                            while not control.release.wait(.01):
                                if cancel_event.is_set() or self._closed:
                                    raise InterruptedError('Controlled cancellation')
                        if cancel_event.is_set() or self._closed:
                            raise InterruptedError('Controlled cancellation')
                        if on_progress:
                            progress = {
                                'render': {'fraction': 1.0, 'rms': [.1], 'peak_db': -20.0},
                                'stitch': {'phase': 'stitching', 'phase_fraction': .75, 'detail': 'Stitching master'},
                                'mix_branches': {'phase': 'mixing', 'fraction': .5, 'detail': 'Rendering master mix'},
                            }
                            on_progress(self.worker_index, progress[cmd])
                        duration = spec.get('duration_override', spec.get('total_time', 8.0))
                        return {'duration':duration,'frames':round(duration*spec['sr']),
                                'peak_db':-20.0,'module_results':{}, **complete_output(spec)}
                    finally:
                        with control.lock:
                            control.active.discard(self.worker_index)

            def terminate(self):
                self._closed = True

            def close(self):
                self._closed = True

        return Handle


class WorkerActivityTests(unittest.TestCase):
    def test_finished_jobs_release_scratch_while_preserving_the_queue_cache(self):
        folder = Path(self.temp.name)
        jobs = [engine.RenderJob(str(i), 'Bounce', str(folder / f'{i}.wav'), self.snapshot())
                for i in range(3)]
        manager = engine.OfflineRenderManager(engine.RenderSettings(num_threads=1, accel_mode='single'))
        paths, leftovers, caches = [], [], []

        def submit(cmd, spec, event, **kwargs):
            leftovers.extend(p for p in paths if p.exists())
            scratch = Path(spec['scratch_dir'])
            (scratch / 'intermediate.wav').write_bytes(b'audio')
            paths.extend((scratch, Path(spec['output_path']).parent))
            cache = Path(spec['prep_cache_dir']) / 'shared'
            caches.append(cache.exists())
            cache.touch()
            future = Future()
            result = complete_output(spec)
            if spec['job_id'] == '1':
                future.set_exception(OSError('failed write'))
            else:
                future.set_result(result)
            return future

        with patch.object(engine._WorkerPool, 'submit_task', side_effect=submit):
            result = manager.run_blocking(jobs)
        self.assertEqual((result.completed, result.failed), (2, 1))
        self.assertEqual(caches, [False, True, True])
        self.assertEqual(leftovers, [])
        self.assertFalse(any(p.exists() for p in paths))
        self.assertEqual(manager._temp_dirs, [])

    def test_failed_idle_callback_returns_worker_and_releases_memory(self):
        from Resources.RenderMemory import MemoryReservations
        pool = engine._WorkerPool(1)
        self.addCleanup(pool.shutdown)
        pool.memory_reservations = MemoryReservations(WORKER_BASE_BYTES)
        event = threading.Event()
        self.addCleanup(event.set)
        spec = {'sr': 48000, 'output_path': str(Path(self.temp.name) / 'out.wav'),
                'memory_estimate_bytes': WORKER_BASE_BYTES}
        with patch.object(engine, '_SubprocessWorkerHandle', ControlledWork(None).handle_class()):
            future = pool.submit_task('render', spec, event,
                                      on_worker_end=Mock(side_effect=ValueError('idle callback')))
            with self.assertRaisesRegex(ValueError, 'idle callback'):
                future.result(timeout=3)
            self.assertEqual(pool.memory_reservations.used, 0)
            self.assertFalse(pool._active_handles)
            self.assertEqual(pool.submit_task('render', spec, event).result(timeout=3)['frames'], 384000)

    def test_progress_callback_error_cannot_pass_previous_completion_to_next_job(self):
        import os
        import sys
        command = ([sys.executable, '-u', '-c', f"""
import json, sys
def emit(**event):
    print({engine.EVENT_PREFIX!r} + json.dumps(event), file=sys.stderr)
emit(type='ready')
for line in sys.stdin:
    request = json.loads(line)
    if request['cmd'] == 'quit':
        break
    emit(type='progress')
    emit(type='done', job_id=request['spec']['job_id'])
"""], self.temp.name, os.environ.copy())
        with patch.object(engine._SubprocessWorkerHandle, '_build_cmd', return_value=command):
            handle = engine._SubprocessWorkerHandle(0)
            self.addCleanup(handle.close)
            event = threading.Event()
            with self.assertRaisesRegex(ValueError, 'observer'):
                handle.execute('render', {'job_id': 'A'}, event,
                               on_progress=Mock(side_effect=ValueError('observer')))
            result = handle.execute('render', {'job_id': 'B'}, event)
            self.assertEqual(result['job_id'], 'B')

    def test_worker_exiting_before_ready_is_reaped_and_reports_startup_error(self):
        import os
        import sys
        command = ([sys.executable, '-c', 'import sys; sys.exit("unable to boot")'],
                   self.temp.name, os.environ.copy())
        handle = engine._SubprocessWorkerHandle.__new__(engine._SubprocessWorkerHandle)
        with patch.object(engine._SubprocessWorkerHandle, '_build_cmd', return_value=command):
            self.addCleanup(handle.close)
            with self.assertRaisesRegex(RuntimeError, 'unable to boot'):
                handle.__init__(0)
            self.assertIsNotNone(handle._proc.poll())
            self.assertTrue(all(s.closed for s in (handle._proc.stdin, handle._proc.stdout, handle._proc.stderr)))

    def test_blocking_runs_do_not_retain_previous_summaries_or_replace_callbacks(self):
        complete = Mock()
        manager = engine.OfflineRenderManager(engine.RenderSettings(), on_complete=complete)
        for i in range(2):
            result = manager.run_blocking([])
            self.assertIs(manager.on_complete, complete)
            self.assertIs(complete.call_args.args[0], result)
            self.assertEqual(complete.call_count, i + 1)

    def test_blocking_callback_failure_releases_waiter_and_manager(self):
        complete = Mock(side_effect=ValueError('failed callback'))
        manager = engine.OfflineRenderManager(engine.RenderSettings(), on_complete=complete)
        errors = []
        def render():
            try:
                manager.run_blocking([])
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=render, daemon=True)
        thread.start()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive(), 'run_blocking never returned')
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ValueError)
        self.assertEqual(str(errors[0]), 'failed callback')
        self.assertFalse(manager.is_running)
        self.assertIs(manager.on_complete, complete)
        complete.side_effect = None
        self.assertEqual(manager.run_blocking([]).failed, 0)

    def test_duplicate_master_and_stem_aliases_are_rejected_before_dispatch(self):
        folder = Path(self.temp.name)
        master, tap = folder / 'master.wav', folder / 'tap.wav'
        master.write_bytes(b'original')
        tap.hardlink_to(master)
        job = engine.RenderJob('aliases', 'aliases', str(master), self.snapshot(),
                               module_outputs={'a': str(tap)})
        manager = engine.OfflineRenderManager(engine.RenderSettings(accel_mode='single'))
        with patch.object(engine._WorkerPool, 'submit_task') as submit:
            result = manager.run_blocking([job])
        submit.assert_not_called()
        self.assertEqual(result.failed, 1)
        self.assertIn('distinct', job.error)
        self.assertEqual(master.read_bytes(), b'original')
        self.assertTrue(master.samefile(tap))

    def test_cancel_does_not_remove_a_concurrent_bounce_or_its_encoder(self):
        from Resources.AudioFileIO import encoding_temp_prefix

        for mode, command in [('single', 'render'), ('chunks', 'stitch'), ('branches', 'mix_branches')]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as root:
                folder = Path(root)
                master = folder / 'bounce.wav'
                other_encoder = folder / (encoding_temp_prefix(master) + 'other.tmp')
                job = engine.RenderJob('owner', 'First manager', str(master),
                                       self.snapshot(branches=mode == 'branches'))
                manager = engine.OfflineRenderManager(engine.RenderSettings(num_threads=2, accel_mode=mode))

                def submit(cmd, spec, event, **kwargs):
                    future = Future()
                    if cmd == command:
                        # Another manager publishes the same new filename while
                        # this worker is still processing its own private output.
                        master.write_bytes(b'other completed bounce')
                        other_encoder.write_bytes(b'other active encoder')
                        event.set()
                        future.set_exception(InterruptedError('stopped'))
                    else:
                        future.set_result({'duration': 8., 'peak_db': -6.})
                    return future

                with patch.object(engine._WorkerPool, 'submit_task', side_effect=submit):
                    result = manager.run_blocking([job])
                self.assertTrue(result.cancelled)
                self.assertEqual(job.status, 'Cancelled')
                self.assertEqual(set(folder.iterdir()), {master, other_encoder})
                self.assertEqual(master.read_bytes(), b'other completed bounce')
                self.assertEqual(other_encoder.read_bytes(), b'other active encoder')

    def test_retry_clears_stale_stems_before_normalizing_another_branch_mix(self):
        folder = Path(self.temp.name)
        master = folder / 'new.wav'
        stale = folder / 'previous-stem.wav'
        stale.write_bytes(b'previous audio')
        job = engine.RenderJob('retry', 'Retry', str(master), self.snapshot(branches=True),
                               normalize=True, status='Error', error='last error', error_details='details',
                               stem_paths=[str(stale)], module_results={'old': {'path': str(stale)}})
        manager = engine.OfflineRenderManager(engine.RenderSettings(num_threads=2, accel_mode='branches'))
        normalized = []

        def submit(cmd, spec, event, **kwargs):
            Path(spec['output_path']).write_bytes(b'new audio')
            future = Future()
            future.set_result({'duration': 8., 'peak_db': -6.})
            return future

        def normalize(path, **kwargs):
            normalized.append(Path(path).name)
            return -1.

        with patch.object(engine._WorkerPool, 'submit_task', side_effect=submit), \
             patch.object(engine, 'normalize_audio_file', side_effect=normalize):
            result = manager.run_blocking([job])
        self.assertEqual(result.completed, 1, job.error)
        self.assertEqual(normalized, [master.name])
        self.assertIsNone(job.error)
        self.assertIsNone(job.error_details)
        self.assertEqual(job.stem_paths, [])
        self.assertEqual(job.module_results, {})
        self.assertEqual(stale.read_bytes(), b'previous audio')

    def test_failed_job_before_dispatch_has_terminal_status_and_error(self):
        job = engine.RenderJob('invalid', 'Invalid duration', str(Path(self.temp.name) / 'bad.wav'),
                               self.snapshot(), duration_override='bad time')
        manager = engine.OfflineRenderManager(engine.RenderSettings(num_threads=1, accel_mode='single'))
        result = manager.run_blocking([job])
        self.assertEqual((result.completed, result.failed), (0, 1))
        self.assertEqual(job.status, 'Error')
        self.assertIn('bad time', job.error)
        self.assertEqual(manager._temp_dirs, [])

    def test_failed_publication_or_normalization_preserves_set(self):
        folder = Path(self.temp.name)
        master, stem = folder/'master.wav', folder/'tap.wav'
        real_replace = engine.os.replace

        def replace(src, dst):
            if Path(dst) == stem:
                raise OSError('cannot publish stem')
            real_replace(src, dst)

        def submit(command, spec, *args, **kwargs):
            result = {'peak_db': -20.0, 'duration': 8.0, 'frames': 128000}
            if command == 'stitch':
                staged = Path(spec['output_path'] + '.tmp')
                staged.write_bytes(b'new')
                result['staged_path'] = str(staged)
            elif mode == 'single':
                Path(spec['output_path']).write_bytes(b'new')
                path = spec['module_outputs']['a']
                Path(path).write_bytes(b'new')
                result['module_results'] = {'a': dict(result, path=path)}
            future = Future()
            future.set_result(result)
            return future

        for mode, normalize in [('chunks', False), ('single', True), ('single', False)]:
            with self.subTest(mode=mode, normalize=normalize):
                for path in (master, stem):
                    path.write_bytes(b'previous')
                job = engine.RenderJob('publish', 'Set', str(master), self.snapshot(),
                                       module_outputs={'a': str(stem)}, normalize=normalize)
                manager = engine.OfflineRenderManager(engine.RenderSettings(num_threads=2, accel_mode=mode))
                with patch.object(engine._WorkerPool, 'submit_task', side_effect=submit), \
                     patch.object(engine.os, 'replace', side_effect=real_replace if normalize else replace), \
                     patch.object(engine, 'normalize_audio_file', side_effect=OSError('normalization failed')):
                    summary = manager.run_blocking([job])
                self.assertEqual(summary.failed, 1)
                self.assertIn('normalization failed' if normalize else 'cannot publish stem', job.error)
                self.assertEqual([p.read_bytes() for p in (master, stem)], [b'previous'] * 2)
                self.assertEqual(set(folder.iterdir()), {master, stem})

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='cecilia-activity-tests-')
        self.addCleanup(self.temp.cleanup)

    def snapshot(self, branches=False):
        snap = {'source_id':'a','source_ids':['a'],'connections':[],
            'output_connections':['a'],'positions':{'a':[0,0]},'muted_ids':[],
            'modules':[{'id':'a','module_path':'fixture.c5','builtin':False,'preset':'init',
                        'settings':{'userInputs':{},'userSliders':{},'userTogglePopups':{},'userGraph':{}}}],
            'output':{'totalTime':8.0,'nchnls':64,'gainSlider':0.0,'startOffset':0,
                      'plugins':{},'userGraph':{}}}
        if branches:
            snap['modules'].append(dict(copy.deepcopy(snap['modules'][0]), id='b'))
            snap['source_ids'].append('b')
            snap['output_connections'].append('b')
        return snap

    def start_controlled(self, mode, held_command='render', *, tap=False, existing=False):
        control = ControlledWork(held_command)
        self.patch = patch.object(engine, '_SubprocessWorkerHandle', control.handle_class())
        self.patch.start()
        self.addCleanup(self.patch.stop)
        events = []
        done = threading.Event()
        summaries = []
        manager = engine.OfflineRenderManager(
            engine.RenderSettings(sr=16000,nchnls=64,num_threads=4,accel_mode=mode,samp_size=3),
            on_progress=lambda ev: events.append((time.monotonic(), copy.deepcopy(ev))),
            on_complete=lambda result: (summaries.append(result), done.set()))
        stem = Path(self.temp.name) / 'tap.wav'
        if existing:
            stem.write_bytes(b'previous audio')
        job = engine.RenderJob('activity', 'Activity fixture',
                               str(Path(self.temp.name)/'master.wav'), self.snapshot(mode=='branches'),
                               module_outputs={'a': str(stem)} if tap else {})
        def cleanup():
            control.release.set()
            manager.cancel()
            manager._thread.join(timeout=3)
        self.addCleanup(cleanup)
        manager.start([job])
        self.assertTrue(control.entered.wait(3), f'{held_command} task did not start')
        return control, manager, job, events, done, summaries

    @staticmethod
    def wait_for(predicate, timeout=.6):
        deadline = time.monotonic()+timeout
        while time.monotonic()<deadline:
            if predicate():
                return True
            time.sleep(.01)
        return predicate()

    def assert_visible_activity(self, events):
        self.assertTrue(self.wait_for(lambda: bool(events) and any(
            worker.get('active') for worker in events[-1][1].get('workers',[]))),
            'Busy worker task is invisible: the latest progress event still shows all lanes idle')

    def test_single_startup_visible_before_dsp_progress(self):
        _, _, _, events, _, _ = self.start_controlled('single')
        self.assert_visible_activity(events)

    def test_chunk_startup_visible_before_dsp_progress(self):
        control, _, job, events, done, _ = self.start_controlled('chunks')
        self.assert_visible_activity(events)
        self.assertEqual(job.status, 'Preparing (chunks)')
        preparing = events[-1][1]
        self.assertEqual(preparing['phase'], 'Preparing audio')
        self.assertEqual(preparing['overall_fraction'], 0.0)
        self.assertIsNone(preparing['eta'])
        self.assertTrue(any(w.get('detail') == 'Packing corpus audio' and w.get('phase_fraction') == .4
                            for w in preparing['workers']))

        control.release.set()
        self.assertTrue(done.wait(3))
        self.assertTrue(any(ev['phase'] == 'Rendering' and ev['overall_fraction'] > 0 for _, ev in events))

    def test_checking_inputs_is_visible_before_workers_start(self):
        entered = threading.Event()
        release = threading.Event()
        events = []
        done = threading.Event()

        def estimate(*args):
            entered.set()
            release.wait(3)
            return 256 * 1024**2

        manager = engine.OfflineRenderManager(engine.RenderSettings(), on_progress=events.append,
                                               on_complete=lambda _: done.set())
        job = engine.RenderJob('checking', 'Checking fixture', str(Path(self.temp.name)/'master.wav'), self.snapshot())
        with patch('Resources.RenderMemory.estimate_snapshot_memory', side_effect=estimate):
            manager.start([job])
            try:
                self.assertTrue(entered.wait(3))
                initial = events[-1]['elapsed']
                self.assertTrue(self.wait_for(lambda: events[-1]['elapsed'] >= initial+.15))
                self.assertTrue(all(event['phase'] == 'Checking inputs' for event in events))
                self.assertTrue(all(event['overall_fraction'] == 0 and event['eta'] is None for event in events))
            finally:
                manager.cancel()
                release.set()
                self.assertTrue(done.wait(3))
                manager._thread.join(timeout=3)
        self.assertEqual(job.status, 'Cancelled')

    def test_branch_startup_visible_before_dsp_progress(self):
        _, _, _, events, _, _ = self.start_controlled('branches')
        self.assert_visible_activity(events)

    def test_stitch_phase_reports_active_worker(self):
        control, _, job, events, done, _ = self.start_controlled('chunks', 'stitch')
        self.assertIn('stitch', job.status.lower())
        self.assert_visible_activity(events)
        control.release.set()
        self.assertTrue(done.wait(3))
        self.assertTrue(any(ev['phase'] == 'Stitching chunks' and ev['overall_fraction'] == .92 and any(
            w.get('detail') == 'Stitching master' and w.get('phase_fraction') == .75 for w in ev['workers'])
                            for _, ev in events))

    def test_master_and_tap_stitch_concurrently(self):
        control, manager, job, events, done, _ = self.start_controlled('chunks', 'stitch', tap=True)

        def concurrent_stitches():
            return any({w.get('detail') for w in ev['workers'] if w.get('active')} >=
                       {'Stitching master', 'Stitching module stem'} for _, ev in events)

        self.assertTrue(self.wait_for(concurrent_stitches))
        manager.cancel()
        self.assertTrue(done.wait(3))
        self.assertEqual(job.status, 'Cancelled')

    def test_existing_destination_stitches_concurrently_and_preserves_previous_on_cancel(self):
        control, manager, job, events, done, _ = self.start_controlled('chunks', 'stitch', tap=True, existing=True)

        def concurrent_stitches():
            return any({w.get('detail') for w in ev['workers'] if w.get('active')} >=
                       {'Stitching master', 'Stitching module stem'} for _, ev in events)

        self.assertTrue(self.wait_for(concurrent_stitches))
        manager.cancel()
        self.assertTrue(done.wait(3))
        self.assertEqual(job.status, 'Cancelled')
        self.assertEqual(Path(job.module_outputs['a']).read_bytes(), b'previous audio')
        # Case-insensitive/aliased output paths must still refuse parallel stitching.
        self.assertFalse(engine._distinct_outputs([job.output_path, job.output_path.upper()]))

    def test_cancel_after_encoding_keeps_existing_outputs(self):
        folder = Path(self.temp.name)
        master, stem = folder / 'master.wav', folder / 'tap.wav'
        for output in (master, stem):
            output.write_bytes(b'previous audio')
        job = engine.RenderJob('cancel', 'Cancel fixture', str(master), self.snapshot(),
                               module_outputs={'a': str(stem)})
        manager = engine.OfflineRenderManager(engine.RenderSettings(sr=16000, num_threads=2, accel_mode='chunks'))
        staged = []

        def submit(command, spec, cancel_event, **kwargs):
            result = {'peak_db': -20.0, 'duration': 8.0, 'frames': 128000}
            if command == 'stitch':
                self.assertTrue(spec['defer_replace'])
                temporary = Path(spec['output_path']).with_suffix('.tmp')
                temporary.write_bytes(b'new audio')
                staged.append(temporary)
                result['staged_path'] = str(temporary)
                if len(staged) == 2:
                    cancel_event.set()
            future = Future()
            future.set_result(result)
            return future

        with patch.object(engine._WorkerPool, 'submit_task', side_effect=submit), \
             patch('Resources.RenderMemory.render_memory_budget', return_value=2 * 1024 * MIB):
            summary = manager.run_blocking([job])
        self.assertTrue(summary.cancelled)
        self.assertEqual(job.status, 'Cancelled')
        self.assertEqual(master.read_bytes(), b'previous audio')
        self.assertEqual(stem.read_bytes(), b'previous audio')
        self.assertEqual(len(staged), 2)
        self.assertFalse(any(path.exists() for path in staged))

    def test_preparation_workers_respect_cpu_and_memory_admission(self):
        for mode, threads, job_count, headroom, expected in (
            ('single', 1, 1, 2 * 1024 * MIB, 1),
            ('single', 6, 1, 2 * 1024 * MIB, 4),
            ('single', 6, 1, WORKER_BASE_BYTES, 2),
            ('single', 6, 2, 2 * 1024 * MIB, 1),
            ('chunks', 6, 1, 2 * 1024 * MIB, 1),
            ('branches', 6, 1, 2 * 1024 * MIB, 1),
        ):
            with self.subTest(mode=mode, threads=threads, job_count=job_count, headroom=headroom):
                folder = Path(self.temp.name)
                manager = engine.OfflineRenderManager(engine.RenderSettings(num_threads=threads, accel_mode=mode))
                jobs = [engine.RenderJob(str(i), 'Budget fixture', str(folder / f'{i}.wav'),
                                         self.snapshot(branches=mode == 'branches')) for i in range(job_count)]
                render_specs = []

                def submit(command, spec, *args, **kwargs):
                    if command == 'render':
                        render_specs.append(spec)
                    result = Future()
                    result.set_result({'peak_db': -20.0, 'duration': 8.0, 'frames': 128000,
                                       **complete_output(spec)})
                    return result

                with patch('Resources.RenderMemory.os.cpu_count', return_value=8), \
                     patch('Resources.RenderMemory.estimate_snapshot_memory', return_value=WORKER_BASE_BYTES), \
                     patch('Resources.RenderMemory.render_memory_budget', return_value=WORKER_BASE_BYTES + headroom), \
                     patch.object(engine._WorkerPool, 'submit_task', side_effect=submit):
                    summary = manager.run_blocking(jobs)
                self.assertEqual(summary.completed, job_count, [job.error for job in jobs])
                self.assertEqual({spec['preparation_workers'] for spec in render_specs}, {expected})
                for spec in render_specs:
                    self.assertLessEqual(spec.get('prep_leader_workers', 1), expected)
                self.assertEqual({spec['memory_estimate_bytes'] for spec in render_specs},
                                 {expected * WORKER_BASE_BYTES})

    def test_file_groups_serialize_destinations_that_alias_a_source(self):
        folder = Path(self.temp.name)
        source = folder / 'source.wav'
        source.touch()
        alias = folder / 'alias.wav'
        alias.hardlink_to(source)
        writer = folder / 'other.wav'
        self.assertFalse(engine._distinct_outputs([source, alias]))
        self.assertTrue(engine._disjoint_path_groups([(source, source), (writer, writer)]))
        self.assertFalse(engine._disjoint_path_groups([(source, writer), (alias, folder / 'new.wav')]))

    def test_mix_phase_reports_active_worker(self):
        control, _, job, events, done, _ = self.start_controlled('branches', 'mix_branches')
        self.assertIn('mix', job.status.lower())
        self.assert_visible_activity(events)
        control.release.set()
        self.assertTrue(done.wait(3))
        self.assertTrue(any(ev['phase'] == 'Mixing branches' and ev['overall_fraction'] == .9 and any(
            w.get('detail') == 'Rendering master mix' and w.get('phase_fraction') == .5 for w in ev['workers'])
                            for _, ev in events))

    def test_elapsed_updates_while_no_dsp_progress_arrives(self):
        _, _, _, events, _, _ = self.start_controlled('single')
        initial_elapsed = events[-1][1].get('elapsed',0.0)
        self.assertTrue(self.wait_for(lambda: bool(events) and
            events[-1][1].get('elapsed',0.0) >= initial_elapsed+.2, timeout=1.6),
            'Elapsed time freezes while a worker is preparing audio')
        self.assertTrue(all(ev.get('overall_fraction',0)==0 for _,ev in events),
                        'A heartbeat must not invent rendered audio progress')

    def test_completion_and_cancellation_clear_lanes(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                control, manager, job, events, done, summaries = self.start_controlled('chunks')
                if cancel:
                    manager.cancel()
                else:
                    control.release.set()
                self.assertTrue(done.wait(3))
                manager._thread.join(timeout=3)
                self.assertFalse(manager._thread.is_alive())
                self.assertEqual(summaries[0].cancelled, cancel)
                self.assertEqual(summaries[0].failed, 0, job.error)
                self.assertEqual(summaries[0].completed, int(not cancel))
                self.assertFalse(any(w.get('active') for w in events[-1][1].get('workers',[])))
                count = len(events)
                time.sleep(.15)
                self.assertEqual(len(events), count, 'Progress notifications continued after completion')

    def test_channel_count_does_not_mean_channel_parallelism(self):
        snapshot = self.snapshot()
        job = engine.RenderJob('strategy','Strategy','unused.wav',snapshot)
        manager = engine.OfflineRenderManager(engine.RenderSettings(
            nchnls=64,num_threads=8,accel_mode='single'))
        self.assertEqual(manager._choose_single_strategy(job,1),'single')
        snapshot['output']['totalTime']=1.0
        manager.settings.accel_mode='auto'
        self.assertEqual(manager._choose_single_strategy(job,1),'single')

    def test_auto_accounts_for_replay_setup_scratch_and_memory(self):
        job = engine.RenderJob('auto', 'Auto', 'unused.wav', self.snapshot())
        manager = engine.OfflineRenderManager(engine.RenderSettings(num_threads=2, sr=96000, nchnls=2))
        choose = manager._choose_single_strategy
        self.assertEqual(choose(job, 1), 'chunks')
        self.assertEqual(choose(job, 2), 'single')
        self.assertEqual(manager._render_plan(job, 1, workers=1), ('single', 1))
        job.snapshot['output']['startOffset'] = 5
        self.assertEqual(choose(job, 1), 'single')
        job.snapshot['output']['startOffset'] = 0
        manager.settings.nchnls = 50
        self.assertEqual(choose(job, 1), 'single')
        manager.settings.nchnls = 2
        manager.settings.num_threads = 4
        self.assertEqual(choose(job, 1), 'single')
        self.assertEqual(manager._render_plan(job, 1, workers=2), ('single', 2))
        self.assertEqual(manager._render_plan(job, 1, workers=4), ('single', 4))
        manager.settings.num_threads = 2
        for path in ('Mosaique/MosaiqueUltimateGrainer.c5', 'Synthesis/UltimateWavetable.c5',
                     'Spectral/SpectralDelay.c5', 'Resonators&Verbs/ConvolutionReverb.c5'):
            job.snapshot['modules'][0]['module_path'] = path
            self.assertEqual(choose(job, 1), 'single', path)
        manager.settings.accel_mode = 'chunks'
        self.assertEqual(choose(job, 1), 'chunks')
        manager.settings.accel_mode = 'auto'
        job.snapshot = self.snapshot(branches=True)
        job.snapshot['modules'][0]['module_path'] = 'Synthesis/SuperSaw.c5'
        self.assertEqual(choose(job, 1), 'branches')
        self.assertEqual(choose(job, 2), 'single')
        job.export_stems = True
        self.assertEqual(choose(job, 2), 'branches')
        job.module_outputs = {'a': 'tap.wav'}
        self.assertEqual(choose(job, 1), 'single')

    def test_auto_cancel_before_publication_preserves_previous_bounce(self):
        folder = Path(self.temp.name)
        master, tap = folder / 'master.wav', folder / 'tap.wav'
        for path in (master, tap):
            path.write_bytes(b'previous audio')
        job = engine.RenderJob('auto', 'Auto', str(master), self.snapshot(), module_outputs={'a': str(tap)})
        manager = engine.OfflineRenderManager(engine.RenderSettings(num_threads=4))

        def submit(command, spec, cancel_event, **kwargs):
            result = Future()
            if command == 'render':
                result.set_result({'duration': 8.0})
            else:
                self.assertTrue(spec['defer_replace'])
                staged = Path(spec['output_path'] + '.tmp')
                staged.write_bytes(b'new audio')
                if spec['output_path'] == str(tap):
                    cancel_event.set()
                result.set_result({'staged_path': str(staged)})
            return result

        with patch.object(engine._WorkerPool, 'submit_task', side_effect=submit):
            manager.run_blocking([job])
        self.assertEqual(job.status, 'Cancelled')
        self.assertEqual(master.read_bytes(), b'previous audio')
        self.assertEqual(tap.read_bytes(), b'previous audio')
        self.assertEqual(set(folder.iterdir()), {master, tap})

    def test_strategy_hint_follows_the_selected_mode(self):
        from Resources import OfflineRenderDialog as dialog
        session = SimpleNamespace(modules=[SimpleNamespace(id='a', path='a.c5')], routing_snapshot=dict)
        panel = SimpleNamespace(choice_accel=Mock(), single_chain_info=Mock(), chk_export_stems=Mock(),
                                _update_chunk_controls_enabled=Mock(), _save_offline_prefs=Mock())
        panel._refresh_chain_branch_status = lambda: dialog.OfflineRenderDialog._refresh_chain_branch_status(panel)
        with patch.object(dialog.CeciliaLib, 'session', session), patch.object(dialog.CeciliaLib, 'setVar'):
            for idx, (_, mode) in enumerate(dialog.ACCEL_LABELS):
                panel.choice_accel.GetSelection.return_value = idx
                dialog.OfflineRenderDialog._on_accel_changed(panel, None)
                hint = panel.single_chain_info.SetLabel.call_args.args[0]
                self.assertEqual('replays' in hint, mode == 'chunks')
                self.assertEqual('reuse' in hint, mode == 'auto')

    def test_ui_coalescing_applies_latest_worker_state(self):
        from Resources.OfflineRenderDialog import OfflineRenderDialog
        panel = SimpleNamespace(_latest_progress=None,_progress_dirty=False,
            _flush_progress_ui=Mock(),is_rendering=True,
            progress_bar=Mock(),worker_lanes=Mock(),_update_peak_badge=Mock())
        first = {'workers':[{'active':False,'label':'Idle','fraction':0.0}]}
        last = {'workers':[{'active':True,'label':'Preparing','fraction':0.0}],
                'phase':'Preparing audio','overall_fraction':0,'completed_jobs':0,'total_jobs':1,'elapsed':.5,'eta':None,
                'memory_worker_limit':2, 'memory_budget_bytes':6*1024**3, 'memory_estimate_bytes':int(2.5*1024**3)}
        with patch('Resources.OfflineRenderDialog.wx.CallAfter') as queued:
            OfflineRenderDialog._on_worker_progress_bg(panel,first)
            OfflineRenderDialog._on_worker_progress_bg(panel,last)
            queued.assert_called_once()
        OfflineRenderDialog._flush_progress_ui(panel)
        panel.worker_lanes.update_workers.assert_called_once_with(last['workers'])
        message = panel.progress_bar.set_state.call_args.args[1]
        self.assertTrue(message.startswith('Preparing audio'))
        self.assertNotIn('ETA', message)
        self.assertIn('Shared RAM limit: 6.0 GiB (est. 2.5 GiB/worker)', message)
        self.assertIn('capped at 2 worker(s)', message)


if __name__ == '__main__':
    unittest.main()
