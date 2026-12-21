"""Two native UDP receivers with deferred editor callbacks, without a display."""

from contextlib import nullcontext
from pathlib import Path
import socket
import struct
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Resources import audio
from Resources.Session import active_instance


def make_module(owner, raw):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    module = audio.BaseModule.__new__(audio.BaseModule)
    module._session_owner = module._cecilia_owner = owner
    module._ui_update_pending = True
    module._last_ui_values = {}
    control = audio.CeciliaSlider.__new__(audio.CeciliaSlider)
    control._cecilia_owner = owner
    control.slider = audio.SigTo(0, time=.001, init=0)

    def apply(value):
        assert active_instance.get() is owner
        control.setValue(value)

    control.widget = SimpleNamespace(getMinValue=lambda: 0, getMaxValue=lambda: 1,
                                     getLog=lambda: False, setValue=apply, getValue=control.slider.get)
    module._openSndCtrlDict = {port: ['/x']}
    module._openSndCtrlSliderDict = {port: [control]}
    module.oscReceivers = {port: audio.OscReceive(port, ['/x'])}
    if raw:
        module.oscReceivers[port].setInterpolation(False)
    return module, port, control


def check(server, raw):
    queue = []
    owners = [SimpleNamespace(id=i, retired=False) for i in range(2)]
    session = SimpleNamespace(selected=owners[0], active_modules=lambda: owners,
                              history=SimpleNamespace(active=None, suspend=nullcontext))
    wx = SimpleNamespace(Window=type('Window', (), {}), CallAfter=queue.append)
    modules = [make_module(owner, raw) for owner in owners]
    server.start()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, \
            patch.multiple(audio.CeciliaLib, wx=wx, session=session, getVar=lambda name: None):
        previous = [0., 0.]
        for index, values in enumerate(((.125, .25), (.375, .5), (.625, .75))):
            session.selected = owners[index % 2]
            for (_, port, _), value in zip(modules, values):
                sock.sendto(b'/x\0\0,f\0\0' + struct.pack('>f', value), ('127.0.0.1', port))
            time.sleep(.01)
            for _ in range(200):
                server.process()
            received = [mod.oscReceivers[port].get(all=True)[0] for mod, port, _ in modules]
            for mod, _, _ in modules:
                mod._updateWidgets()
            session.selected = owners[1 - index % 2]
            assert len(queue) == 2
            while queue:
                queue.pop(0)()
            for _ in range(10):
                server.process()
            observed = [control.slider.get() for _, _, control in modules]
            print('sent', values, 'receiver', received, 'DSP', observed)
            assert observed == received
            # The normal pyo smoothing filter can settle a few ulps below
            # its target. Check exact packet values with smoothing disabled.
            if raw:
                assert tuple(observed) == values
            assert all(old < current <= target for old, current, target in zip(previous, observed, values))
            previous = observed


if __name__ == '__main__':
    server = audio.Server(audio='manual', buffersize=64, sr=48000, duplex=0).boot()
    try:
        check(server, '--raw' in sys.argv)
    finally:
        server.stop()
        server.shutdown()
