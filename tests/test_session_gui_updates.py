"""Session restoration settles deferred control updates before its saved baseline."""
import ast
import copy
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from Resources.Session import active_instance, instance_context


class SessionGuiUpdateTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'Resources/CeciliaLib.py').read_text())
        methods = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                   and node.name in ('callAfter', '_finishSessionGuiUpdates', 'sessionControlValue', 'setRuntimeValue')]
        self.wx = SimpleNamespace(Window=type('Window', (), {}), CallAfter=Mock())
        namespace = dict(copy=copy, contextmanager=contextmanager, active_instance=active_instance,
                         instance_context=instance_context, wx=self.wx,
                         _session_gui_updates=ContextVar('test_session_gui_updates', default=None),
                         session=SimpleNamespace(history=SimpleNamespace(
                             active=None, replaying=False, suspend=nullcontext)))
        exec(compile(ast.Module(body=methods, type_ignores=[]), '<session GUI updates>', 'exec'), namespace)
        self.session_value = namespace['sessionControlValue']
        self.runtime_value = namespace['setRuntimeValue']
        self.call_after = namespace['callAfter']
        self.finish_updates = namespace['_finishSessionGuiUpdates']

    def test_restoration_includes_nested_callbacks_before_capturing_baseline(self):
        state = {'gain': 0}
        def restore():
            state['gain'] = -6
            self.call_after(state.update, {'duration': 12})
        with self.finish_updates():
            self.call_after(restore)
            self.assertEqual(state, {'gain': 0})
        baseline = dict(state)
        self.assertEqual(baseline, {'gain': -6, 'duration': 12})
        self.wx.CallAfter.assert_not_called()
        # Normal callbacks still use wx's event queue after restoration.
        self.call_after(state.update, {'gain': -3})
        self.wx.CallAfter.call_args.args[0]()
        self.assertNotEqual(state, baseline)

    def test_failed_restore_discards_callbacks_and_restores_normal_dispatch(self):
        callback = Mock()
        with self.assertRaises(ValueError):
            with self.finish_updates():
                self.call_after(callback)
                raise ValueError('Restore failed')
        callback.assert_not_called()
        self.call_after(callback)
        self.wx.CallAfter.assert_called_once()
        self.wx.CallAfter.call_args.args[0]()
        callback.assert_called_once()

    def test_runtime_values_do_not_replace_edited_values(self):
        widget = SimpleNamespace(value=.5)
        widget.getValue = lambda: widget.value
        widget.setValue = lambda value: setattr(widget, 'value', value)
        self.runtime_value(widget, .2)
        self.runtime_value(widget, .7)
        self.assertEqual(widget.getValue(), .7)
        self.assertEqual(self.session_value(widget), .5)
        widget.setValue(.9)  # A real control edit must still persist.
        self.assertEqual(self.session_value(widget), .9)
        self.runtime_value(widget, .3)
        self.assertEqual(self.session_value(widget), .9)

    def test_range_runtime_values_are_copied(self):
        widget = SimpleNamespace(value=[.2, .8])
        widget.getValue = lambda: widget.value
        widget.setValue = lambda value: setattr(widget, 'value', value)
        self.runtime_value(widget, [.3, .7])
        saved = self.session_value(widget)
        saved[0] = 0
        self.assertEqual(self.session_value(widget), [.2, .8])

    def test_worker_progress_reporter_lazy_rms_and_peak(self):
        from Resources.OfflineRender import _WorkerProgressReporter

        events = []
        rep = _WorkerProgressReporter('j1', 2.0, 2, events.append)
        rep.setRms(0.25, float('nan'), 0.99)
        self.assertAlmostEqual(rep.max_peak_amp, 0.25)
        rep.setRms(-0.1, 0.6)
        self.assertAlmostEqual(rep.max_peak_amp, 0.6)
        self.assertEqual(rep.last_rms, [0.0, 0.6])

    def test_live_widget_updates_batch_filter_coalesce_and_skip_hidden(self):
        from Resources import audio

        posted = []
        mod = audio.BaseModule.__new__(audio.BaseModule)
        owner = SimpleNamespace(id='mod1')
        other = SimpleNamespace(id='mod2')
        sess = SimpleNamespace(selected=owner, active_modules=lambda: [owner, other])

        w1 = SimpleNamespace(value=0.0)
        w1.getValue = lambda: w1.value
        w1.setValue = lambda v: setattr(w1, 'value', v)
        w2 = SimpleNamespace(value=0.0)
        w2.getValue = lambda: w2.value
        w2.setValue = lambda v: setattr(w2, 'value', v)

        vals = {'s1': 0.25, 's2': 0.5}
        s1 = SimpleNamespace(play=1, midi=0, widget=w1, _readWidgetValue=lambda: vals['s1'])
        s2 = SimpleNamespace(play=1, midi=0, widget=w2, _readWidgetValue=lambda: vals['s2'])

        mod._samplers = {}
        mod._sliders = {'s1': s1, 's2': s2}
        mod._openSndCtrlDict = {}
        mod._session_owner = owner
        mod._ui_update_pending = False
        mod._last_ui_values = {}
        mod._last_plugin_ui_values = {}

        orig_call_after = audio.CeciliaLib.callAfter
        orig_set_vals = audio.CeciliaLib.setRuntimeValues
        orig_session = getattr(audio.CeciliaLib, 'session', None)
        orig_get_var = audio.CeciliaLib.getVar
        try:
            audio.CeciliaLib.callAfter = lambda fn, *a, **kw: posted.append((fn, a, kw))
            audio.CeciliaLib.setRuntimeValues = lambda items: [w.setValue(v) for w, v in items]
            audio.CeciliaLib.session = sess
            audio.CeciliaLib.getVar = lambda name: None

            # 1. Both sliders change -> single batched callAfter.
            mod._updateWidgets()
            self.assertEqual(len(posted), 1)
            self.assertEqual(len(posted[0][1][0]), 2)

            # 2. While flush is pending, another tick is coalesced (dropped).
            vals['s1'] = 0.75
            mod._updateWidgets()
            self.assertEqual(len(posted), 1)

            # Deliver batch -> clears pending flag.
            fn, args, kwargs = posted.pop(0)
            fn(*args, **kwargs)
            self.assertEqual((w1.value, w2.value), (0.25, 0.5))

            # 3. Only s1 changed since last flush -> only s1 is sent.
            mod._updateWidgets()
            self.assertEqual(len(posted), 1)
            self.assertEqual(posted[0][1][0], [(w1, 0.75)])
            fn, args, kwargs = posted.pop(0)
            fn(*args, **kwargs)

            # 4. Nothing changed -> zero callAfter posted.
            mod._updateWidgets()
            self.assertEqual(len(posted), 0)

            # 5. Hidden module skips updates and clears cache so re-selecting snaps immediately.
            sess.selected = other
            vals['s2'] = 0.9
            mod._updateWidgets()
            self.assertEqual(len(posted), 0)
            sess.selected = owner
            mod._updateWidgets()
            self.assertEqual(len(posted), 1)
            self.assertEqual(len(posted[0][1][0]), 2)
        finally:
            audio.CeciliaLib.callAfter = orig_call_after
            audio.CeciliaLib.setRuntimeValues = orig_set_vals
            audio.CeciliaLib.session = orig_session
            audio.CeciliaLib.getVar = orig_get_var


class OscPollingTests(unittest.TestCase):
    def test_hidden_and_busy_modules_keep_receiving_osc(self):
        from unittest.mock import patch
        from Resources import audio

        owners = [SimpleNamespace(id=i, retired=False) for i in range(2)]
        session = SimpleNamespace(selected=owners[0], active_modules=lambda: owners,
                                  history=SimpleNamespace(active=None, suspend=nullcontext))
        queue, delivered = [], []
        modules = []
        for owner in owners:
            module = audio.BaseModule.__new__(audio.BaseModule)
            module._session_owner = module._cecilia_owner = owner
            module._ui_update_pending = False
            module._last_ui_values = {}
            module._samplers = {}
            module._sliders = {'gain': Mock(play=1)}
            controls = []
            for cls in (audio.CeciliaSlider, audio.CeciliaRange):
                control = cls.__new__(cls)
                control._cecilia_owner = owner
                control.widget = Mock(_session_runtime_value=None)
                control.widget.getMinValue.return_value = 0
                control.widget.getMaxValue.return_value = 1
                control.widget.getLog.return_value = False
                control.widget.getValue.return_value = 0
                control.widget.setValue.side_effect = control.widget.setOneValue.side_effect = (
                    lambda *args: delivered.append((active_instance.get(), args)))
                controls.append(control)
            port = 9000 + owner.id
            module._openSndCtrlDict = {port: ['/x', '/y']}
            module._openSndCtrlSliderDict = {port: [controls[0], (controls[1], 1)]}
            module.oscReceivers = {port: Mock()}
            modules.append(module)

        expected = []
        wx = SimpleNamespace(Window=type('Window', (), {}), CallAfter=queue.append)
        with patch.multiple(audio.CeciliaLib, session=session, wx=wx, getVar=lambda name: None,
                            setRuntimeValues=Mock()):
            for tick, selection in enumerate((0, 1, 0)):
                session.selected = owners[selection]
                for index, module in enumerate(modules):
                    value = (tick + index) / 4
                    module.oscReceivers[9000+index].get.side_effect = {'/x': value, '/y': 1-value}.__getitem__
                    module._updateWidgets()
                    expected.extend([(owners[index], (value,)), (owners[index], (1-value, 1))])
            for callback in queue:
                callback()
            self.assertEqual(delivered, expected)
            self.assertEqual(audio.CeciliaLib.setRuntimeValues.call_count, 2)

    def test_shared_input_port_maps_interleaved_addresses_by_owner(self):
        from unittest.mock import patch
        from Resources import audio

        modules = []
        server = SimpleNamespace(runtimeModules=modules)
        values = {'/x': .25, '/y': .75, '/z': .5}
        port = 9876

        class Receiver:
            def __init__(self, port, addresses):
                self.addresses = list(addresses)

            def getAddresses(self):
                return self.addresses

            def addAddress(self, paths):
                self.addresses.extend(paths)

            def setValue(self, address, value):
                pass

            def get(self, identifier=None, all=False):
                if all:
                    return [values[path] for path in self.addresses]
                return values[identifier]

        with patch.object(audio, 'OscReceive', side_effect=Receiver) as create, \
             patch.object(audio.CeciliaLib, 'getVar', return_value=server), \
             patch('socket.socket'):
            for paths in (['/x', '/z'], ['/y', '/x']):
                module = audio.BaseModule.__new__(audio.BaseModule)
                modules.append(module)
                module._openSndCtrlDict = {port: paths}
                module._ui_update_pending = True
                controls = []
                for path in paths:
                    widget = SimpleNamespace(getMinValue=lambda: 0, getMaxValue=lambda: 1,
                                             getLog=lambda: False, getValue=lambda: 0,
                                             openSndCtrl=(port, path), OSCOut=None)
                    controls.append(Mock(widget=widget))
                module._openSndCtrlSliderDict = {port: controls}
                module._createOpenSndCtrlReceivers()
            self.assertEqual(create.call_count, 1)
            for module, expected in zip(modules, ((.25, .5), (.75, .25))):
                module._updateWidgets()
                for control, value in zip(module._openSndCtrlSliderDict[port], expected):
                    control.setValueFromOSC.assert_called_once_with(value)
                module._deleteOscReceivers()

    def test_sampler_osc_defers_wx_access_and_updates_hidden_control(self):
        from unittest.mock import patch
        from Resources import audio

        sampler = audio.CeciliaSampler.__new__(audio.CeciliaSampler)
        sampler.mode = 0
        sampler.sampler = Mock()
        widget = sampler.sampler.getSamplerFrame.return_value.gainSlider
        widget.slider.IsShownOnScreen.return_value = False
        queue = []
        with patch.object(audio.CeciliaLib, 'callAfter', side_effect=lambda *args: queue.append(args)), \
             patch.object(audio.CeciliaLib, 'setRuntimeValue') as display:
            sampler.setValueFromOSC(.5, 'gain')
            sampler.sampler.getSamplerFrame.assert_not_called()
            self.assertEqual(len(queue), 1)
            callback, *args = queue[0]
            callback(*args)
            display.assert_called_once_with(widget, -15)
            widget.sendValue.assert_called_once_with(-15)

    def test_occupied_osc_port_fails_before_native_bind(self):
        from unittest.mock import patch
        from Resources import audio

        module = audio.BaseModule.__new__(audio.BaseModule)
        module._openSndCtrlDict = {9000: ['/x']}
        module._openSndCtrlSliderDict = {9000: []}
        with patch.object(audio, 'OscReceive') as create, \
             patch.object(audio.CeciliaLib, 'getVar', return_value=None), \
             patch('socket.socket') as sock:
            sock.return_value.__enter__.return_value.bind.side_effect = OSError('busy')
            with self.assertRaisesRegex(OSError, '9000'):
                module._createOpenSndCtrlReceivers()
            create.assert_not_called()

    def test_deferred_range_gestures_preserve_edited_session_values(self):
        from unittest.mock import patch
        from Resources import audio

        control = audio.CeciliaRange.__new__(audio.CeciliaRange)
        handles = [.125, .875]
        applied = []
        def set_one(value, side):
            handles[side] = value
            applied.append(list(handles))

        control.widget = SimpleNamespace(getMinValue=lambda: 0, getMaxValue=lambda: 1,
            getLog=lambda: False, getValue=lambda: list(handles), setOneValue=set_one)
        queue = []
        with patch.object(audio.CeciliaLib, 'callAfter', side_effect=lambda *args: queue.append(args)):
            control.setValueFromOSC(.25, 0)
            control.setValueFromOSC(.75, 1)
        self.assertEqual(applied, [])
        for callback, *args in queue:
            callback(*args)
        self.assertEqual(applied, [[.25, .875], [.25, .75]])
        self.assertEqual(audio.CeciliaLib.sessionControlValue(control.widget), [.125, .875])
        handles[1] = .625
        self.assertEqual(audio.CeciliaLib.sessionControlValue(control.widget), [.25, .625])
