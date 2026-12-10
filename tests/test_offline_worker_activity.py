"""Worker activity contracts without a display or native DSP.

A controlled subprocess handle blocks before reporting DSP progress. The real
worker pool/coordinator must still expose activity and an advancing elapsed time.
"""
import copy
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from Resources import OfflineRender as engine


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
                                'peak_db':-20.0,'module_results':{}}
                    finally:
                        with control.lock:
                            control.active.discard(self.worker_index)

            def terminate(self):
                self._closed = True

            def close(self):
                self._closed = True

        return Handle


class WorkerActivityTests(unittest.TestCase):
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
