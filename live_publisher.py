"""Shared publisher for input capture and WAV playback."""
import csv
import heapq
import json
import sys
import time
from contextlib import ExitStack
from pathlib import Path


def content_time(row):
    return float(row.get('time_seconds', row.get('attack_time_seconds', 0)))


def ready_time(row):
    return max(content_time(row), float(row.get('confirmation_time_seconds', 0)))


class Publisher:
    """Retain every row; publish only rows whose audio has reached the device clock."""
    def __init__(self, folder, schemas, names, interval, duration, json_stdout=False,
                 quiet=False, state_sink=None, write_latest=False, write_stream=False,
                 flush_interval=.25):
        self.folder = Path(folder)
        self.interval = interval
        self.duration = duration
        self.json_stdout, self.quiet = json_stdout, quiet
        self.state_sink = state_sink
        self.write_latest = write_latest
        self.write_stream = write_stream
        self.flush_interval = flush_interval
        self.next_flush = 0.0
        self.next_console = 0.0
        self.pending = []
        self.sequence = 0
        self.tick = 0
        self.last_audio = 0.0
        self.latest = {name: None for name in names}
        self.counts = {name: 0 for name in names}
        self.max_delivery_lag_ms = 0.0
        self.max_publish_gap_ms = 0.0
        self.previous_publish_wall = None
        self.snapshot_write_failures = 0
        self.snapshot_consecutive_failures = 0
        self.snapshot_last_error = None
        self.snapshot_up_to_date = False
        self.stack = ExitStack()
        self.files, self.writers = {}, {}
        try:
            for name in names:
                f = self.stack.enter_context((self.folder / (name + '.csv')).open(
                    'w', newline='', encoding='utf-8'))
                self.files[name] = f
                self.writers[name] = csv.DictWriter(f, fieldnames=schemas[name] + [
                    'published_audio_seconds', 'published_unix_seconds', 'delivery_lag_ms'])
                self.writers[name].writeheader()
                f.flush()
            self.log = self.stack.enter_context((self.folder / 'stream.jsonl').open(
                'w', encoding='utf-8')) if write_stream else None
        except BaseException:
            self.stack.close()
            raise

    def add(self, messages):
        for message in messages:
            heapq.heappush(self.pending, (ready_time(message['row']), self.sequence, message))
            self.sequence += 1

    def publish(self, audio_seconds, status='running', force=False):
        audio_seconds = max(self.last_audio, audio_seconds)
        if self.duration is not None:
            audio_seconds = min(self.duration, audio_seconds)
        if not force and audio_seconds + 1e-9 < self.tick * self.interval:
            return None
        now = time.time()
        wall = time.perf_counter()
        if self.previous_publish_wall is not None:
            self.max_publish_gap_ms = max(self.max_publish_gap_ms,
                                          (wall-self.previous_publish_wall)*1000)
        self.previous_publish_wall = wall if audio_seconds > 0 else None
        fresh = []
        while self.pending and self.pending[0][0] <= audio_seconds + 1e-9:
            _, _, message = heapq.heappop(self.pending)
            name, row = message['feature'], message['row']
            lag = (audio_seconds-content_time(row))*1000
            stamp = {'published_audio_seconds': audio_seconds,
                     'published_unix_seconds': now, 'delivery_lag_ms': lag}
            item = {'feature': name, 'row': row, **stamp}
            self.writers[name].writerow({**row, **stamp})
            self.latest[name] = item
            self.counts[name] += 1
            self.max_delivery_lag_ms = max(self.max_delivery_lag_ms, lag)
            fresh.append(item)
        snapshot = {'status': status, 'playback_seconds': audio_seconds,
                    'duration_seconds': self.duration, 'published_unix_seconds': now,
                    'requested_interval_ms': self.interval*1000,
                    'new_row_count': len(fresh),
                    'updated_features': sorted({item['feature'] for item in fresh}),
                    'latest': {name: None if item is None else {
                        **item, 'age_ms': (audio_seconds-content_time(item['row']))*1000}
                        for name, item in self.latest.items()}}
        # Publish immutable feature state before touching the optional snapshot file.
        if self.state_sink is not None:
            self.state_sink(snapshot, fresh)
        # Windows readers/OneDrive can temporarily deny replacement. Do not wait
        # in the audio consumer: retain CSV/log/stdout and retry on the next tick.
        # Never fall back to truncating latest.json while another client reads it.
        temporary = self.folder / 'latest.json.tmp'
        snapshot['latest_json_updated'] = None
        try:
            if self.write_latest:
                snapshot['latest_json_updated'] = True
                temporary.write_text(json.dumps(snapshot, allow_nan=False), encoding='utf-8')
                temporary.replace(self.folder / 'latest.json')
        except PermissionError as exc:
            self.snapshot_write_failures += 1
            self.snapshot_consecutive_failures += 1
            self.snapshot_last_error = str(exc)
            self.snapshot_up_to_date = False
            snapshot['latest_json_updated'] = False
            if self.snapshot_consecutive_failures == 1:
                print('latest.json locked by Windows: CSV, stream.jsonl and live values '
                      'continue; retrying snapshot on the next update.',
                      file=sys.stderr, flush=True)
        else:
            if self.snapshot_consecutive_failures:
                print('latest.json updates resumed.', file=sys.stderr, flush=True)
            self.snapshot_consecutive_failures = 0
            self.snapshot_up_to_date = self.write_latest
        if self.log is not None:
            self.log.write(json.dumps({'status': status, 'playback_seconds': audio_seconds,
                                   'published_unix_seconds': now, 'messages': fresh,
                                   'latest_json_updated': snapshot['latest_json_updated']},
                                  allow_nan=False) + '\n')
        if force or audio_seconds >= self.next_flush:
            for f in self.files.values():
                f.flush()
            if self.log is not None:
                self.log.flush()
            self.next_flush = audio_seconds+self.flush_interval
        if not self.quiet and (self.json_stdout or force or audio_seconds >= self.next_console):
            if self.json_stdout:
                print(json.dumps(snapshot, allow_nan=False), flush=True)
            else:
                values = []
                for name, field in [('rms', 'rms'), ('centroid', 'spectral_centroid_hz'),
                                    ('onset_strength', 'onset_strength_raw'),
                                    ('attack_rate', 'detected_attack_rate_per_second'),
                                    ('majorness', 'majorness')]:
                    item = self.latest.get(name)
                    value = item['row'].get(field) if item else None
                    values.append(f'{name}={value:.3f}' if isinstance(value, (float, int))
                                  else f'{name}=--')
                key = self.latest.get('key_clarity')
                if key:
                    values.append('key=' + str(key['row'].get('tonal_center')) + ' ' +
                                  str(key['row'].get('key_mode')))
                model = self.latest.get('drex_rms')
                if model:
                    surprise = model['row'].get('surprisal_bits')
                    values.append(f'drex_rms={surprise:.3f}' if surprise is not None
                                  else 'drex_rms='+model['row']['state'])
                print(f'{audio_seconds:7.2f}s | ' + ' | '.join(values) +
                      f' | new={len(fresh)} | {status}', flush=True)
            self.next_console = audio_seconds+.2
        self.last_audio = audio_seconds
        # Do not emit a burst of old ticks when calculation temporarily falls behind.
        self.tick = int((audio_seconds + 1e-9) / self.interval) + 1
        return snapshot

    def close(self):
        self.stack.close()

