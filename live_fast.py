"""Reuse identical tonal-frame calculations without changing feature definitions."""
import numpy as np

from prin_features.majorness import MajornessStream
from prin_features.key_clarity import KeyClarityStream
from prin_features.live_session import LiveFeatureSession


class CachedTonalMixin:
    def push(self, block):
        if self.failed:
            raise RuntimeError('Stream invalidated; start a new stream')
        block = np.asarray(block, dtype=float)
        if block.ndim == 1 and self.channels == 1:
            block = block[:, None]
        if block.ndim != 2 or block.shape[1] != self.channels or not np.all(np.isfinite(block)):
            raise ValueError('Expected finite samples x configured channels')
        self.buffer = np.concatenate((self.buffer, block))
        self.total_samples += len(block)
        buffer_start = self.total_samples-len(self.buffer)
        rows = []
        while self.next_end <= self.total_samples:
            window_start = self.next_end-self.context
            chroma = np.zeros(12)
            for start in range(window_start, self.next_end-self.frame+1, self.hop):
                value = self.frame_cache.get(start)
                if value is None:
                    left = start-buffer_start
                    frame = self.buffer[left:left+self.frame]
                    power = np.abs(np.fft.rfft(frame*self.window[:, None], axis=0))**2
                    value = self.filters @ power.mean(axis=1)
                    self.frame_cache[start] = value
                # Same frame order and arithmetic as the reference implementation.
                chroma += value
            row = {'frame_index': (self.next_end-self.context)//self.update,
                   'start_seconds': window_start/self.sr,
                   'end_seconds': self.next_end/self.sr,
                   'time_seconds': self.next_end/self.sr}
            row.update(self.describe_chroma(chroma, row['time_seconds']))
            rows.append(row)
            self.next_end += self.update
        retain_start = max(0, self.next_end-self.context)
        self.buffer = self.buffer[max(0, retain_start-buffer_start):]
        # Keep the last window for the other tonal feature sharing this cache.
        oldest = retain_start-self.update
        for start in list(self.frame_cache):
            if start < oldest:
                del self.frame_cache[start]
        return rows


class CachedMajorness(CachedTonalMixin, MajornessStream):
    pass


class CachedKeyClarity(CachedTonalMixin, KeyClarityStream):
    pass


class RealtimeFeatureSession(LiveFeatureSession):
    def __init__(self, sr, channels, features=None):
        super().__init__(sr, channels, features)
        cache = {}
        for name, factory in [('majorness', CachedMajorness), ('key_clarity', CachedKeyClarity)]:
            if name in self.streams:
                stream = factory(sr, channels)
                stream.frame_cache = cache
                self.streams[name] = stream

