"""Cecilia's local Mosaïque corpus builder."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event

import wx

from .constants import AUDIO_FILE_WILDCARD
from .MosaiqueAnalysis import (
    CorpusAnalysis, DEFAULT_SECONDS, MAX_SECONDS, MIN_SECONDS, SLICING_MODES, build_corpus,
)


class CorpusBuildDialog(wx.Dialog):
    def __init__(self, parent, directory):
        super().__init__(parent, title='Build Mosaïque Corpus')
        self.directory = directory
        self.sources = ()
        self.corpus_path = None
        self._future = None
        self._executor = None
        self._stop = Event()
        self._progress = (0, '')
        self._timer = wx.Timer(self)

        self.options = wx.Panel(self)
        self.source = wx.StaticText(self.options, label='Choose audio files or a folder.', style=wx.ST_ELLIPSIZE_END)
        self.source.SetMinSize(self.FromDIP((320, -1)))
        files = wx.Button(self.options, label='Choose Files…')
        folder = wx.Button(self.options, label='Choose Folder…')
        files.Bind(wx.EVT_BUTTON, self._choose_files)
        folder.Bind(wx.EVT_BUTTON, self._choose_folder)
        source_buttons = wx.BoxSizer(wx.HORIZONTAL)
        source_buttons.Add(files, 0, wx.RIGHT, 6)
        source_buttons.Add(folder)

        self.mode = wx.Choice(self.options, choices=['Whole files', 'Fixed length', 'Onsets'])
        self.mode.SetSelection(1)
        self.mode.Bind(wx.EVT_CHOICE, self._mode_changed)
        self.length = wx.SpinCtrlDouble(self.options, min=MIN_SECONDS, max=MAX_SECONDS,
                                        initial=DEFAULT_SECONDS, inc=0.01)
        self.length.SetDigits(2)
        self.length_label = wx.StaticText(self.options, label='Slice length (s)')
        self.sensitivity = wx.SpinCtrlDouble(self.options, min=0, max=1, initial=0.5, inc=0.05)
        self.sensitivity.SetDigits(2)
        self.sensitivity.SetToolTip('Higher values detect smaller changes in the sound.')
        rows = wx.FlexGridSizer(0, 2, 7, 12)
        rows.AddGrowableCol(1)
        for label, control in ((wx.StaticText(self.options, label='Slicing'), self.mode),
                               (self.length_label, self.length),
                               (wx.StaticText(self.options, label='Onset sensitivity'), self.sensitivity)):
            rows.Add(label, 0, wx.ALIGN_CENTER_VERTICAL)
            rows.Add(control, 1, wx.EXPAND)
        content = wx.BoxSizer(wx.VERTICAL)
        content.Add(self.source, 0, wx.EXPAND | wx.BOTTOM, 8)
        content.Add(source_buttons, 0, wx.BOTTOM, 14)
        content.Add(rows, 0, wx.EXPAND)
        self.options.SetSizer(content)

        self.status = wx.StaticText(self, label=' ', style=wx.ST_ELLIPSIZE_END)
        self.gauge = wx.Gauge(self, range=100)
        self.build_button = wx.Button(self, id=wx.ID_OK, label='Build and Load…')
        self.cancel_button = wx.Button(self, id=wx.ID_CANCEL)
        self.build_button.SetDefault()
        self.build_button.Disable()
        self.build_button.Bind(wx.EVT_BUTTON, self._start)
        self.cancel_button.Bind(wx.EVT_BUTTON, self._cancel)
        buttons = wx.StdDialogButtonSizer()
        buttons.AddButton(self.build_button)
        buttons.AddButton(self.cancel_button)
        buttons.Realize()
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(self.options, 0, wx.EXPAND | wx.ALL, 14)
        layout.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 14)
        layout.Add(self.gauge, 0, wx.EXPAND | wx.ALL, 14)
        layout.Add(buttons, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 14)
        self.SetSizerAndFit(layout)
        self.CenterOnParent()

        self.Bind(wx.EVT_TIMER, self._poll, self._timer)
        self.Bind(wx.EVT_CLOSE, self._cancel)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._destroyed)
        self._mode_changed()

    def _choose_files(self, _event):
        with wx.FileDialog(self, message='Choose audio files', defaultDir=self.directory,
                           wildcard=AUDIO_FILE_WILDCARD,
                           style=wx.FD_OPEN | wx.FD_MULTIPLE | wx.FD_FILE_MUST_EXIST) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            paths = tuple(dialog.GetPaths())
        self._set_sources(paths)

    def _choose_folder(self, _event):
        with wx.DirDialog(self, message='Choose an audio folder', defaultPath=self.directory,
                          style=wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            path = dialog.GetPath()
        self._set_sources((path,), folder=True)

    def _set_sources(self, paths, folder=False):
        self.sources = paths
        if not paths:
            self.source.SetLabel('Choose audio files or a folder.')
            self.build_button.Disable()
            return
        first = Path(paths[0])
        self.directory = str(first if folder else first.parent)
        self.source.SetLabel(first.name if len(paths) == 1 else f'{len(paths)} audio files selected')
        self.source.SetToolTip(str(first) if len(paths) == 1 else str(first.parent))
        self.build_button.Enable()

    def _mode_changed(self, _event=None):
        mode = SLICING_MODES[self.mode.GetSelection()]
        self.length_label.SetLabel('Max slice length (s)' if mode == 'onsets' else 'Slice length (s)')
        self.length.Enable(mode != 'files')
        self.sensitivity.Enable(mode == 'onsets')
        self.options.Layout()

    def _start(self, _event):
        if not self.sources or self._future is not None:
            return
        basename = Path(self.sources[0]).stem if len(self.sources) == 1 else 'Mosaïque'
        with wx.FileDialog(self, message='Save corpus JSON', defaultDir=self.directory,
                           defaultFile=f'{basename} corpus.json', wildcard='Corpus JSON (*.json)|*.json',
                           style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            destination = dialog.GetPath()
        settings = CorpusAnalysis(SLICING_MODES[self.mode.GetSelection()], self.length.GetValue(),
                                  self.sensitivity.GetValue())
        self.options.Disable()
        self.build_button.Disable()
        self._stop.clear()
        self._progress = (0, 'Finding audio files…')
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='Cecilia corpus')
        self._future = self._executor.submit(build_corpus, self.sources, destination, settings,
                                             progress=self._report, cancelled=self._stop.is_set)
        self._timer.Start(80)

    def _report(self, fraction, message):
        self._progress = (round(fraction * 100), message)

    def _poll(self, _event):
        value, message = self._progress
        self.gauge.SetValue(value)
        if not self._stop.is_set():
            self.status.SetLabel(message)
        if not self._future.done():
            return
        self._timer.Stop()
        future, self._future = self._future, None
        self._executor.shutdown(wait=False)
        self._executor = None
        if self._stop.is_set():
            self.EndModal(wx.ID_CANCEL)
            return
        try:
            self.corpus_path = str(future.result())
        except CancelledError:
            self.EndModal(wx.ID_CANCEL)
        except Exception as error:
            self.status.SetLabel(' ')
            self.gauge.SetValue(0)
            self.options.Enable()
            self.build_button.Enable()
            wx.MessageBox(str(error), 'Could not build corpus', wx.OK | wx.ICON_ERROR, self)
        else:
            self.EndModal(wx.ID_OK)

    def _cancel(self, event):
        if self._future is None:
            self.EndModal(wx.ID_CANCEL)
            return
        self._stop.set()
        self.cancel_button.Disable()
        self.status.SetLabel('Cancelling…')
        if isinstance(event, wx.CloseEvent) and event.CanVeto():
            event.Veto()

    def _destroyed(self, event):
        if event.GetEventObject() is self:
            self._timer.Stop()
            self._stop.set()
            if self._executor is not None:
                self._executor.shutdown(wait=False, cancel_futures=True)
        event.Skip()
