"""Separate Python D-REX process, fed causally timestamped feature observations."""
import multiprocessing as mp
import queue
import signal
import sys
import time

from drex_core import CalibratedDrex, CausalBinner, SCHEMA
from rhythm_live import INTERVAL_FIELDS


def _model_worker(inputs, outputs, features, config):
    # Windows broadcasts console Ctrl+C to parent AND child. Only the parent
    # owns shutdown; let it send the ordered finish sentinel and drain results.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        models = {feature: CalibratedDrex(**config) for feature in features}
        outputs.put(('ready', None))
        while True:
            job = inputs.get()
            if job is None:
                outputs.put(('done', {name: {'observations': model.observations,
                    'segment': model.segment, 'model_steps': model.model.steps if model.model else 0,
                    'calibration_mean': model.mean, 'calibration_sd': model.sd}
                    for name, model in models.items()}))
                return
            feature, observation = job
            started = time.perf_counter()
            row = models[feature].push(observation)
            outputs.put(('row', ('drex_'+feature, row, (time.perf_counter()-started)*1000)))
    except BaseException as exc:
        outputs.put(('error', repr(exc)))


class DrexBridge:
    def __init__(self, features, interval=.1, warmup=20, hazard=.01,
                 memory=200, noise=.1, predscale=.001):
        self.features = list(features)
        self.config = dict(warmup=warmup, hazard=hazard, memory=memory,
                           noise=noise, predscale=predscale)
        # Validate before spawning, even when no observations have arrived yet.
        for _ in features:
            CalibratedDrex(**self.config)
        from drex_core import GaussianDrex
        GaussianDrex(hazard=hazard, memory=memory, noise=noise, predscale=predscale)
        self.binners = {feature: CausalBinner(feature, interval) for feature in features
                        if feature != 'attack_intervals'}
        self.interval = interval
        self.schemas = {'drex_'+name: SCHEMA for name in features}
        if 'attack_intervals' in features:
            self.schemas['drex_attack_intervals'] = SCHEMA + INTERVAL_FIELDS
        self.context = mp.get_context('spawn')
        self.inputs = self.context.Queue(maxsize=512)
        self.outputs = self.context.Queue(maxsize=1024)
        self.process = self.context.Process(target=_model_worker,
            args=(self.inputs, self.outputs, self.features, self.config), name='PRIN-DREX')
        self.process.daemon = True
        self.error = None
        self.finishing = self.finished = self.closed = False
        self.pending_observations = 0
        self.submitted = self.received = 0
        self.max_compute_ms = 0.0
        self.summary_by_feature = {}
        self.last_rows = {}
        self.failure_rows_emitted = False
        self.process.start()
        try:
            kind, value = self.outputs.get(timeout=20)
            if kind != 'ready':
                raise RuntimeError(f'D-REX startup failed: {value}')
        except BaseException:
            if self.process.is_alive():
                self.process.terminate()
            self.process.join(timeout=2)
            raise

    def _fail(self, message):
        if self.error is None:
            self.error = str(message)
            print(f'D-REX failed; immediate features continue: {self.error}',
                  file=sys.stderr, flush=True)

    def _submit(self, feature, row):
        if self.error:
            return
        try:
            self.inputs.put_nowait((feature, row))
            self.submitted += 1
            self.pending_observations += 1
        except queue.Full:
            self._fail('Input queue overflow: D-REX continuity lost; model disabled')

    def submit(self, messages):
        if self.finishing or self.error:
            return
        try:
            for message in messages:
                feature = message['feature']
                if feature in self.binners:
                    for row in self.binners[feature].push(message['row']):
                        self._submit(feature, row)
                elif feature == 'attack_intervals' and feature in self.features:
                    self._submit(feature, message['row'])
        except Exception as exc:
            self._fail(f'Invalid causal input: {exc}')

    def poll(self):
        messages = []
        while True:
            try:
                kind, value = self.outputs.get_nowait()
            except queue.Empty:
                break
            if kind == 'row':
                name, row, compute_ms = value
                self.received += 1
                self.pending_observations -= 1
                self.max_compute_ms = max(self.max_compute_ms, compute_ms)
                self.last_rows[name] = row
                messages.append({'feature': name, 'row': row})
            elif kind == 'done':
                self.finished = True
                self.summary_by_feature = value
            elif kind == 'error':
                self._fail(value)
        if not self.finished and self.process.exitcode is not None and not self.error:
            # Queue feeder may deliver 'done' immediately after process exit is observed.
            try:
                kind, value = self.outputs.get(timeout=.02)
                if kind == 'done':
                    self.finished, self.summary_by_feature = True, value
                elif kind == 'error':
                    self._fail(value)
                elif kind == 'row':
                    name, row, compute_ms = value
                    self.received += 1
                    self.pending_observations -= 1
                    self.max_compute_ms = max(self.max_compute_ms, compute_ms)
                    self.last_rows[name] = row
                    messages.append({'feature': name, 'row': row})
                else:
                    self._fail(f'Unexpected worker exit message: {kind}')
            except queue.Empty:
                self._fail(f'Model process exited unexpectedly ({self.process.exitcode})')
        if self.error and not self.failure_rows_emitted:
            self.failure_rows_emitted = True
            for feature in self.features:
                name = 'drex_'+feature
                row = self.last_rows.get(name)
                if row is not None:
                    # Keep source time, but clear estimates so OSC cannot retain a false valid state.
                    from drex_core import RESULT_FIELDS
                    messages.append({'feature': name, 'row': {
                        **row, **dict.fromkeys(RESULT_FIELDS), 'state': 'failed'}})
        return messages

    def finish(self, watermark):
        if self.finishing:
            return
        for feature, binner in self.binners.items():
            for row in binner.finish(watermark):
                self._submit(feature, row)
        self.finishing = True
        if not self.error:
            try:
                self.inputs.put_nowait(None)
            except queue.Full:
                self._fail('Cannot finish D-REX: input queue full')

    def close(self, watermark, timeout=3):
        if self.closed:
            return []
        self.finish(watermark)
        rows = []
        deadline = time.perf_counter()+timeout
        while not self.finished and not self.error and time.perf_counter()<deadline:
            rows.extend(self.poll())
            time.sleep(.005)
        if not self.finished and not self.error:
            self._fail('Model did not finish before shutdown timeout')
        rows.extend(self.poll())
        if self.process.is_alive():
            self.process.join(timeout=.1)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout=1)
        self.inputs.cancel_join_thread()
        self.inputs.close()
        self.outputs.close()
        self.closed = True
        return rows

    def metadata(self):
        return {'implementation': 'Python port of original Gaussian D=1 D-REX',
                'reference': 'https://github.com/JHU-LCAP/DREX-model',
                'parameters': self.config, 'bin_seconds': self.interval,
                'inputs': self.features, 'separate_process_pid': self.process.pid,
                'prior_n': 1, 'submitted_observations': self.submitted,
                'returned_observations': self.received,
                'pending_observations': self.pending_observations,
                'max_model_step_ms': self.max_compute_ms,
                'finished': self.finished, 'error': self.error,
                'streams': self.summary_by_feature,
                'uncertainty': 'Predictive mixture IQR in standardized observation units; not context entropy',
                'prediction_quantiles': 'Before observing this input; converted back to input units',
                'calibration': '20 initial valid bins by default; rolling warmup until nonconstant; no scored warmup',
                'missing': 'Reset affected scalar model only; preserve source timestamps'}
