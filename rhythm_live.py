"""Causal pulse tracking and event-domain observations for the live runner."""

from collections import deque
import math

import numpy as np
from scipy.signal import correlate


BEAT_FIELDS = ['frame_index', 'time_seconds', 'confirmation_time_seconds',
               'tempo_bpm', 'periodicity_score', 'beat_number', 'pulse_segment', 'state']
INTERVAL_FIELDS = ['interval_seconds', 'pulse_segment', 'exclusion_reason']


class LiveRhythm:
    hop = .020
    window_seconds = 8
    update_seconds = .5
    periodicity_min = .18
    bpm_min, bpm_max = 55, 190

    def __init__(self):
        self.envelope = deque(maxlen=round(self.window_seconds / self.hop))
        self.peaks = []
        self.history = deque(maxlen=32)
        self.phase = self.period = self.last_tick = None
        self.confidence = 0.0
        self.phase_rate = 0.0
        self.last_activity = -math.inf
        self.segment = -1
        self.beats = self.intervals = self.ticks = 0
        self.previous_attack = None
        self.last_flux_time = None
        self.period_candidates = np.arange(math.ceil(60 / (self.bpm_max * self.hop)),
                                           math.floor(60 / (self.bpm_min * self.hop)) + 1)

    def _emit_beat(self, time, confirmed, number, state):
        row = dict(frame_index=self.beats, time_seconds=time, confirmation_time_seconds=confirmed,
                   tempo_bpm=60 / self.period if self.period else None,
                   periodicity_score=self.confidence, beat_number=number,
                   pulse_segment=max(self.segment, 0), state=state)
        self.beats += 1
        return {'feature': 'beat', 'row': row}

    def _estimate(self):
        values = np.asarray(self.envelope)
        values = values - values.mean()
        correlation = correlate(values, values, method='fft')[len(values)-1:]
        if correlation[0] <= 1e-10:
            return None
        correlation /= correlation[0]
        lags = self.period_candidates
        evidence = correlation[lags] + .25 * np.maximum(0, correlation[2 * lags])
        reference = self.period if self.period is not None else .6
        best = int(np.argmax(evidence - (.26 if self.period else .03) * np.log2(lags*self.hop/reference)**2))
        self.confidence = float(evidence[best])
        if self.confidence < self.periodicity_min:
            return None
        lag = lags[best]
        left, middle, right = correlation[lag-1:lag+2]
        curvature = left - 2*middle + right
        offset = np.clip(.5*(left-right)/curvature, -.5, .5) if curvature < -1e-8 else 0
        period = float((lag+offset)*self.hop)
        age = self.hop * np.arange(1-len(values), 1)
        phase = np.angle(np.dot(values, np.exp(-2j*np.pi*age/period))) / (2*np.pi)
        return period, float(phase)

    def _tick(self, time, value):
        messages = []
        self.envelope.append(value)
        self.ticks += 1
        if self.phase is not None:
            previous = self.phase
            self.phase += (time-self.last_tick) * self.phase_rate
        else:
            previous = None
        stale = time-self.last_activity > max(.65, 1.25*(self.period or .87))
        estimate_now = self.ticks % round(self.update_seconds/self.hop) == 0
        has_history = len(self.envelope)*self.hop >= 4
        if stale:
            self.envelope.clear()
        estimate = self._estimate() if estimate_now and has_history and not stale else None
        if stale or (estimate_now and has_history and estimate is None):
            if self.phase is not None:
                self.phase = self.period = None
                messages.append(self._emit_beat(time, time, None, 'unlocked'))
        elif estimate is not None:
            period, phase = estimate
            if self.phase is None:
                self.segment += 1
                self.phase = phase
                self.period = period
                self.phase_rate = 1/period
            else:
                self.period = .75*self.period + .25*period
                phase_error = (phase-self.phase+.5) % 1 - .5
                self.phase_rate = (1 + float(np.clip(.4*phase_error, -.12, .12))) / self.period
        if self.phase is not None and previous is not None:
            boundary = math.floor(self.phase)
            if boundary > math.floor(previous):
                stamp = self.last_tick + (time-self.last_tick)*(boundary-previous)/(self.phase-previous)
                messages.append(self._emit_beat(stamp, time, boundary, 'valid'))
        self.last_tick = time
        return messages

    def _onset(self, row):
        time = row['time_seconds']
        if self.last_flux_time is not None and not math.isclose(time-self.last_flux_time, .004, abs_tol=1e-8):
            raise ValueError('Rhythm requires a continuous 4 ms onset stream')
        self.last_flux_time = time
        flux = row['onset_strength_raw']
        if flux > 2:
            self.last_activity = time
        self.peaks.append(math.log1p(min(flux, 250)))
        messages = []
        if len(self.peaks) == 5:
            messages = self._tick(time, max(self.peaks))
            self.peaks.clear()
        phase = None if self.phase is None else self.phase + (time-self.last_tick)*self.phase_rate
        self.history.append((time, phase, self.segment))
        return messages

    def _attack(self, row):
        time = row['attack_time_seconds']
        observation = next((sample for sample in reversed(self.history)
                            if abs(sample[0]-time) < 1e-8), (time, None, -1))
        previous = self.previous_attack
        self.previous_attack = observation
        if previous is None:
            return []
        start, start_phase, start_segment = previous
        _, end_phase, segment = observation
        valid = (start_phase is not None and end_phase is not None and segment == start_segment
                 and self.phase is not None and segment == self.segment and end_phase > start_phase)
        observation_row = dict(frame_index=self.intervals, start_seconds=start, end_seconds=time,
                               time_seconds=time, confirmation_time_seconds=row['confirmation_time_seconds'],
                               raw_value=end_phase-start_phase if valid else None, n_bin_frames=1,
                               n_valid_frames=int(valid), interval_seconds=time-start,
                               state='valid' if valid else 'missing_input',
                               pulse_segment=segment if segment >= 0 else None,
                               exclusion_reason=None if valid else 'no_continuous_pulse')
        self.intervals += 1
        return [{'feature': 'attack_intervals', 'row': observation_row}]

    def push(self, messages):
        source = [item for item in messages if item['feature'] in ('onset_strength', 'detected_attacks')]
        source.sort(key=lambda item: (item['row'].get('confirmation_time_seconds',
                                                     item['row'].get('time_seconds')),
                                      item['feature'] != 'onset_strength'))
        result = []
        for item in source:
            result.extend(self._onset(item['row']) if item['feature'] == 'onset_strength'
                          else self._attack(item['row']))
        return result
