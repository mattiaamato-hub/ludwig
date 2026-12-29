"""OSC 1.0 UDP state bundles (int32/float32/string), with an independent timer."""
import math
import socket
import struct
import threading
import time
from collections import deque


def osc_string(value):
    raw = value.encode('ascii') + b'\0'
    return raw + b'\0' * (-len(raw) % 4)


def osc_message(address, value):
    tags, payloads = [], []
    for item in value if isinstance(value, (tuple, list)) else [value]:
        if isinstance(item, (bool, int)):
            tag, payload = 'i', struct.pack('>i', int(item))
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError('OSC values must be finite')
            tag, payload = 'f', struct.pack('>f', item)
        elif isinstance(item, str):
            tag, payload = 's', osc_string(item)
        else:
            raise TypeError(f'Unsupported OSC value: {item!r}')
        tags.append(tag)
        payloads.append(payload)
    return osc_string(address) + osc_string(',' + ''.join(tags)) + b''.join(payloads)


def osc_bundle(messages):
    parts = [b'#bundle\0', struct.pack('>Q', 1)]  # immediate OSC timetag
    for address, value in messages:
        message = osc_message(address, value)
        parts.extend((struct.pack('>i', len(message)), message))
    return b''.join(parts)


class OscSender:
    """Send current state independently of calculation/OneDrive; do not fake fresh data."""
    def __init__(self, host, port, interval, schemas):
        self.target = (socket.gethostbyname(host), port)
        self.interval = interval
        self.schemas = schemas
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.settimeout(min(interval / 2, .01))
        self.lock = threading.Lock()
        self.state = {'latest': {}, 'status': 'running', 'playback_seconds': 0.0}
        self.stop_event = threading.Event()
        self.thread = None
        self.error = None
        self.sent = 0
        self.skipped_ticks = 0
        self.previous_sent = None
        self.previous_frames = {}
        self.gaps_ms = []
        self.max_packet_bytes = 0
        self.events = deque()
        self.beats = deque()
        self.sent_events = 0
        self.last_audio_seconds = 0.0

    def update(self, snapshot, messages=()):
        with self.lock:
            self.state = snapshot
            self.events.extend(item['row'] for item in messages
                               if item['feature'] == 'detected_attacks')
            self.beats.extend(item['row'] for item in messages
                              if item['feature'] == 'beat' and item['row']['state'] == 'valid')

    def send_once(self, audio_seconds, status=None):
        audio_seconds = max(self.last_audio_seconds, audio_seconds)
        with self.lock:
            snapshot = self.state
            events = []
            while self.events and float(self.events[0]['confirmation_time_seconds']) <= audio_seconds + 1e-8:
                events.append(self.events.popleft())
            beats = []
            while self.beats and self.beats[0]['confirmation_time_seconds'] <= audio_seconds + 1e-8:
                beats.append(self.beats.popleft())
        messages = [('/prin/seq', self.sent), ('/prin/time', float(audio_seconds)),
                    ('/prin/status', status or snapshot['status']),
                    ('/prin/interval_ms', float(self.interval * 1000))]
        frames = {}
        for name, fields in self.schemas.items():
            prefix = '/prin/drex/' + name[5:] if name.startswith('drex_') else '/prin/' + name
            item = snapshot['latest'].get(name)
            row = item['row'] if item is not None else {}
            row_time = float(row.get('time_seconds', row.get('attack_time_seconds', 0)))
            # A late/stale snapshot is fine; a future one must not leak to the receiver.
            if item is not None and max(row_time, float(row.get('confirmation_time_seconds', 0))) > audio_seconds + 1e-8:
                row, item = {}, None
            signature = (row.get('frame_index'), row.get('time_seconds'),
                         row.get('attack_time_seconds')) if item is not None else None
            frames[name] = signature
            primary = [value for field, value in row.items() if field not in
                       ('frame_index', 'start_seconds', 'end_seconds', 'time_seconds',
                        'attack_time_seconds', 'confirmation_time_seconds', 'state')]
            valid = (item is not None and row.get('state', 'valid') == 'valid'
                     and any(v is not None for v in primary))
            messages.extend([(prefix + '/valid', int(valid)),
                             (prefix + '/updated', int(signature is not None and
                              signature != self.previous_frames.get(name))),
                             (prefix + '/age_ms', float((audio_seconds-row_time)*1000)
                              if item is not None else -1.0)])
            for field in fields:
                value = row.get(field)
                field_valid = value is not None
                # Unknown/missing values clear the channel; validity distinguishes zero.
                if value is None:
                    value = '' if field in ('state', 'key_mode', 'tonal_center', 'exclusion_reason') else 0.0
                messages.append((prefix + '/' + field, value))
                messages.append((prefix + '/' + field + '_valid', int(field_valid)))
            if name == 'key_clarity':
                notes = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
                tonic = row.get('tonal_center')
                messages.append((prefix + '/tonal_center_pc', notes.index(tonic) if tonic in notes else -1))
                messages.append((prefix + '/mode_code', {'major': 1, 'minor': -1}.get(row.get('key_mode'), 0)))
        for offset, event in enumerate(events):
            messages.append(('/prin/event/attack', [self.sent_events + offset,
                float(event['attack_time_seconds']), float(event['confirmation_time_seconds']),
                float(event['strength'])]))
        for beat in beats:
            messages.append(('/prin/event/beat', [beat['frame_index'], beat['time_seconds'],
                beat['confirmation_time_seconds'], beat['tempo_bpm'], beat['pulse_segment']]))
        packet = osc_bundle(messages)
        if len(packet) > 65507:
            raise ValueError('OSC bundle exceeds UDP payload limit')
        self.socket.sendto(packet, self.target)
        sent_time = time.perf_counter()
        if self.previous_sent is not None and status is None:
            self.gaps_ms.append((sent_time-self.previous_sent)*1000)
        self.previous_sent = sent_time
        self.previous_frames = frames
        self.max_packet_bytes = max(self.max_packet_bytes, len(packet))
        self.sent += 1
        self.sent_events += len(events)
        self.last_audio_seconds = audio_seconds

    def start(self, audio_clock):
        if self.thread is not None:
            raise RuntimeError('OSC sender already started')

        def run():
            deadline = time.perf_counter()
            try:
                while not self.stop_event.is_set():
                    if self.stop_event.wait(max(0, deadline-time.perf_counter())):
                        break
                    audio = audio_clock()
                    if audio is not None:
                        self.send_once(audio)
                    deadline += self.interval
                    now = time.perf_counter()
                    if now > deadline:
                        missed = int((now-deadline)/self.interval) + 1
                        self.skipped_ticks += missed
                        deadline += missed * self.interval
            except Exception as exc:
                self.error = exc
                self.stop_event.set()

        self.thread = threading.Thread(target=run, name='PRIN-OSC', daemon=True)
        self.thread.start()

    def raise_if_failed(self):
        if self.error is not None:
            raise RuntimeError(f'OSC transmission failed: {self.error}') from self.error

    def close(self, audio_seconds, status):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join()
        try:
            if self.thread is not None and self.error is None:
                self.send_once(audio_seconds, status)
        except Exception as exc:
            self.error = exc
        finally:
            self.socket.close()

    def summary(self):
        gaps = sorted(self.gaps_ms)
        return {'target': list(self.target), 'requested_interval_ms': self.interval*1000,
                'sent_bundles': self.sent, 'skipped_timer_ticks': self.skipped_ticks,
                'gap_ms_mean': sum(gaps)/len(gaps) if gaps else None,
                'gap_ms_p95': gaps[min(int(len(gaps)*.95), len(gaps)-1)] if gaps else None,
                'gap_ms_max': max(gaps) if gaps else None,
                'max_packet_bytes': self.max_packet_bytes,
                'sent_attack_events': self.sent_events, 'pending_attack_events': len(self.events),
                'error': str(self.error) if self.error else None,
                'delivery': 'UDP: sent does not prove receiver delivery; check seq at receiver'}
