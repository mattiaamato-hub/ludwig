"""Independent feature workers: no cross-feature block-completion barrier."""
import queue
import threading
import time

from live_fast import RealtimeFeatureSession
from rhythm_live import LiveRhythm


GROUPS = {'rms': ['rms'],
          'spectrum': ['centroid', 'spread'],
          'onsets': ['onset_strength', 'attack_rate'],
          'tonal': ['majorness', 'key_clarity']}


class AsyncFeatureSession:
    """Fan out immutable audio blocks; collect each group's rows as soon as ready.

    Workers are threads, so CPU/OS contention can still cause occasional latency.
    There is no wait for another group's output. D-REX is not run in these workers.
    """
    def __init__(self, sr, channels, features=None, *, rhythm=False):
        selected = [f for group in GROUPS.values() for f in group] if features is None else list(features)
        if not selected or len(selected) != len(set(selected)) or any(
                f not in [name for group in GROUPS.values() for name in group] for f in selected):
            raise ValueError('Select distinct supported live feature names')
        self.sessions = {}
        self.queues = {}
        self.processed = {}
        self.max_queue_blocks = {}
        self.max_compute_ms = {}
        self.errors = {}
        self.sr = sr
        self.submitted_samples = 0
        self.results = queue.Queue()
        self.stopping = threading.Event()
        self.threads = []
        self.rhythm = LiveRhythm() if rhythm else None
        for group, names in GROUPS.items():
            names = [name for name in names if name in selected]
            if not names:
                continue
            session = RealtimeFeatureSession(sr, channels, names)
            self.sessions[group] = session
            self.queues[group] = queue.Queue(maxsize=128)
            self.processed[group] = 0
            self.max_queue_blocks[group] = 0
            self.max_compute_ms[group] = 0.0
        self.streams = {name: stream for session in self.sessions.values()
                        for name, stream in session.streams.items()}
        for group in self.sessions:
            thread = threading.Thread(target=self._run, args=(group,),
                                      name='PRIN-feature-'+group, daemon=True)
            thread.start()
            self.threads.append(thread)

    def _run(self, group):
        session, inputs = self.sessions[group], self.queues[group]
        try:
            while not self.stopping.is_set():
                try:
                    block = inputs.get(timeout=.01)
                except queue.Empty:
                    continue
                started = time.perf_counter()
                rows = session.push(block)
                if group == 'onsets' and self.rhythm is not None:
                    rows.extend(self.rhythm.push(rows))
                elapsed = (time.perf_counter()-started)*1000
                self.results.put((group, session.total_samples, rows, elapsed))
        except Exception as exc:
            self.errors[group] = str(exc)

    def poll(self, check_errors=True):
        messages = []
        while True:
            try:
                group, samples, rows, elapsed = self.results.get_nowait()
            except queue.Empty:
                break
            self.processed[group] = samples
            self.max_compute_ms[group] = max(self.max_compute_ms[group], elapsed)
            messages.extend(rows)
        if check_errors and self.errors:
            raise RuntimeError('Feature worker failed: ' + str(self.errors))
        return messages

    def push(self, block):
        if self.stopping.is_set():
            raise RuntimeError('Feature workers have stopped')
        # Caller retains the source audio; none of the extractors mutate this view.
        block = block.view()
        block.flags.writeable = False
        for group, inputs in self.queues.items():
            try:
                inputs.put_nowait(block)
            except queue.Full as exc:
                raise RuntimeError(f'{group}: worker queue overflow; continuity lost') from exc
            self.max_queue_blocks[group] = max(self.max_queue_blocks[group], inputs.qsize())
        self.submitted_samples += len(block)
        return self.poll()

    @property
    def total_samples(self):
        # Only for end-of-file completion; never used to hold back feature rows.
        return min(self.processed.values())

    @property
    def timings(self):
        return {name: timing for session in self.sessions.values()
                for name, timing in session.timings.items()}

    def metadata(self):
        return {name: value for session in self.sessions.values()
                for name, value in session.metadata().items()}

    def close(self):
        self.stopping.set()
        for thread in self.threads:
            thread.join(timeout=2)
            if thread.is_alive():
                self.errors[thread.name] = 'Worker did not stop within 2 seconds'
        return self.poll(check_errors=False)

    def worker_metadata(self):
        return {group: {'features': list(session.streams),
                        'processed_samples': self.processed[group],
                        'max_queue_blocks': self.max_queue_blocks[group],
                        'queued_blocks_at_stop': self.queues[group].qsize(),
                        'max_compute_block_ms': self.max_compute_ms[group],
                        'error': self.errors.get(group)}
                for group, session in self.sessions.items()}
