"""Nonblocking copy of live features to the separate D-REX process."""
import queue
import sys
import threading


class AsyncDrexPipeline:
    """Own binning, model polling and result output outside the audio consumer.

    The caller publishes feature rows first, then uses submit() without waiting.
    Overflow invalidates D-REX instead of dropping observations silently.
    close() drains only after capture has stopped.
    """
    def __init__(self, bridge, emit, max_blocks=128):
        self.bridge, self.emit = bridge, emit
        self.inputs = queue.Queue(maxsize=max_blocks)
        self.abort = threading.Event()
        self.stopping = threading.Event()
        self.done = threading.Event()
        self.error = None
        self.watermark = 0.0
        self.accepted_blocks = 0
        self.max_queue_blocks = 0
        self._thread = threading.Thread(target=self._run, name='PRIN-DREX-relay', daemon=True)
        self._thread.start()

    def _fail(self, error):
        if self.error is None:
            self.error = str(error)
            print(f'D-REX disabled; audio features continue: {error}', file=sys.stderr, flush=True)
        self.abort.set()

    def submit(self, messages):
        if self.stopping.is_set() or self.abort.is_set():
            return
        # Feature rows are already published. Copy only selected model inputs.
        batch = [{'feature': item['feature'], 'row': dict(item['row'])}
                 for item in messages if item['feature'] in self.bridge.features]
        if not batch:
            return
        try:
            self.inputs.put_nowait(batch)
            self.accepted_blocks += 1
            self.max_queue_blocks = max(self.max_queue_blocks, self.inputs.qsize())
        except queue.Full:
            self._fail('Relay queue overflow; D-REX continuity lost')

    def _publish(self, messages):
        for message in messages:
            self.emit(message)

    def _run(self):
        try:
            while not self.abort.is_set():
                try:
                    batch = self.inputs.get(timeout=.01)
                except queue.Empty:
                    batch = None
                if batch is not None:
                    self.bridge.submit(batch)
                self._publish(self.bridge.poll())
                if self.bridge.error:
                    self._fail(self.bridge.error)
                    break
                # stopping is set only after the producer stops submitting.
                if self.stopping.is_set() and self.inputs.empty():
                    break
        except Exception as exc:
            self._fail(exc)
        finally:
            try:
                if self.error:
                    # Clear previous valid model output, including relay errors.
                    self.bridge._fail(self.error)
                self._publish(self.bridge.close(self.watermark, timeout=3))
            except Exception as exc:
                self._fail(exc)
            finally:
                if self.bridge.error and self.error is None:
                    self._fail(self.bridge.error)
                self.done.set()

    def close(self, watermark):
        self.watermark = watermark
        self.stopping.set()
        self._thread.join(timeout=5)
        if self._thread.is_alive():
            self._fail('Relay shutdown timeout')
            # No further audio is being captured here. Stop a stuck model.
            process = self.bridge.process
            if process.is_alive():
                process.terminate()
                process.join(timeout=1)
            self._thread.join(timeout=1)
        return not self._thread.is_alive()

    def metadata(self):
        return {**self.bridge.metadata(), 'relay_error': self.error,
                'relay_queue_blocks_max': self.max_queue_blocks,
                'relay_accepted_blocks': self.accepted_blocks,
                'relay_stopped': self.done.is_set(),
                'delivery': 'publish audio features first; nonblocking relay; model output independent'}
