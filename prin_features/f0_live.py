"""PRIN bounded-context pYIN live, monophonic input and delayed final emission."""
import argparse
import csv
import json
import math
import queue
import sys
from pathlib import Path

import numpy as np

if __package__:
    from .rms import read_audio
else:
    from rms import read_audio

SR = 22050
FRAME = 2048
HOP = 220
FMIN = 65.4
FMAX = 1046.5
CONTEXT_FRAMES = 192
UPDATE_FRAMES = 10
LAG_FRAMES = 20
CONTEXT_SAMPLES = FRAME + (CONTEXT_FRAMES-1)*HOP


def pitch_columns(f0, voiced, probability):
    """Mask unvoiced frames and convert valid frequencies to continuous MIDI."""
    f0 = np.asarray(f0, dtype=float)
    voiced = np.asarray(voiced, dtype=bool)
    probability = np.asarray(probability, dtype=float)
    if f0.ndim != 1 or voiced.shape != f0.shape or probability.shape != f0.shape:
        raise ValueError('Expected matching one-dimensional pYIN outputs')
    good = np.isfinite(f0) & (f0 > 0) & voiced
    clean = np.where(good, f0, np.nan)
    midi = np.full(len(f0), np.nan)
    midi[good] = 69 + 12 * np.log2(f0[good] / 440)
    return clean, midi, good, probability


class F0LiveStream:
    def __init__(self, sr, channels=1, *, monophonic=False, fmin=FMIN, fmax=FMAX, _estimator=None):
        if not monophonic:
            raise ValueError('Declare monophonic or isolated-part input')
        if not isinstance(sr, (int,np.integer)) or sr <= 0:
            raise ValueError('Positive integer sample rate required')
        if not isinstance(channels, (int,np.integer)) or channels < 1:
            raise ValueError('Positive integer channels required')
        if not (math.isfinite(fmin) and math.isfinite(fmax) and 0 < fmin < fmax < SR/2) or SR/fmin >= FRAME/2:
            raise ValueError('Frequency range must fit Nyquist and two periods in frame')
        self.sr, self.channels = int(sr), int(channels)
        self.fmin, self.fmax = float(fmin), float(fmax)
        self.estimator = _estimator
        self.librosa_version = None
        if self.estimator is None:
            try:
                import librosa
            except ImportError as exc:
                raise ImportError('F0 live requires librosa') from exc
            self.estimator = librosa.pyin
            self.librosa_version = librosa.__version__
        self.resampler = None
        self.soxr_version = None
        if sr != SR:
            try:
                import soxr
            except ImportError as exc:
                raise ImportError('Input rate other than 22050 Hz requires soxr') from exc
            self.resampler = soxr.ResampleStream(sr, SR, 1, dtype='float64', quality='HQ')
            self.soxr_version = soxr.__version__
        self.buffer = np.empty(0)
        self.total_samples = self.analysis_samples = self.buffer_start = 0
        self.next_end = CONTEXT_SAMPLES
        self.next_emit = self.count = self.voiced_count = 0
        self.failed = False

    @property
    def state(self): return 'warming_up' if not self.count else 'ready'

    def delay_seconds(self):
        return float(self.resampler.delay())/SR if self.resampler else 0.0

    def push(self, block):
        if self.failed: raise RuntimeError('Stream invalidated; start a new stream')
        block = np.asarray(block,dtype=np.float64)
        if block.ndim == 1 and self.channels == 1: block = block[:,None]
        if block.ndim != 2 or block.shape[1] != self.channels or not np.all(np.isfinite(block)):
            raise ValueError('Expected finite samples x configured channels')
        if not len(block): return []
        self.total_samples += len(block)
        mono = block.mean(axis=1)
        if self.resampler: mono = self.resampler.resample_chunk(mono,last=False)
        self.analysis_samples += len(mono)
        self.buffer = np.concatenate((self.buffer,mono))
        rows = []
        try:
            while self.next_end <= self.analysis_samples:
                context_start = self.next_end-CONTEXT_SAMPLES
                offset = context_start-self.buffer_start
                y = self.buffer[offset:offset+CONTEXT_SAMPLES]
                f0, voiced, probability = self.estimator(
                    y, sr=SR, fmin=self.fmin, fmax=self.fmax,
                    frame_length=FRAME, hop_length=HOP, center=False, fill_na=np.nan)
                hz, midi, good, probability = pitch_columns(f0,voiced,probability)
                if len(hz) != CONTEXT_FRAMES or not np.all(np.isfinite(probability)) or np.any((probability<0)|(probability>1)):
                    raise ValueError('Unexpected pYIN frame count or voicing probabilities')
                first_frame = context_start//HOP
                confirmed_last = first_frame+CONTEXT_FRAMES-1-LAG_FRAMES
                for global_frame in range(self.next_emit,confirmed_last+1):
                    local = global_frame-first_frame
                    if local < 0: raise RuntimeError('Unemitted frame fell outside context')
                    start = global_frame*HOP
                    flag = bool(good[local])
                    rows.append({'frame_index': global_frame, 'start_seconds': start/SR,
                                 'end_seconds': (start+FRAME)/SR,
                                 'time_seconds': (start+FRAME/2)/SR,
                                 'confirmation_time_seconds': self.next_end/SR,
                                 'f0_hz': float(hz[local]) if flag else None,
                                 'midi_semitones': float(midi[local]) if flag else None,
                                 'voiced': int(flag), 'voiced_probability': float(probability[local])})
                    self.count += 1
                    self.voiced_count += flag
                self.next_emit = confirmed_last+1
                self.next_end += UPDATE_FRAMES*HOP
                retain_start = self.next_end-CONTEXT_SAMPLES
                trim = retain_start-self.buffer_start
                self.buffer = self.buffer[trim:]
                self.buffer_start = retain_start
        except Exception:
            self.failed = True
            raise
        return rows

    def summary(self):
        return {'n_emitted_frames':self.count, 'n_voiced_frames':self.voiced_count,
                'voiced_fraction':self.voiced_count/self.count if self.count else None,
                'processed_input_duration_seconds':self.total_samples/self.sr,
                'analysis_samples_produced':self.analysis_samples,
                'last_emitted_frame_end_seconds':((self.next_emit-1)*HOP+FRAME)/SR if self.count else None,
                'resampler_pending_output_seconds':self.delay_seconds()}

    def metadata(self):
        return {'feature':'f0_live_pyin', 'input_sample_rate':self.sr,'analysis_sample_rate':SR,
                'channels':self.channels, 'frame_samples':FRAME,'hop_samples':HOP,
                'frame_seconds':FRAME/SR,'hop_seconds':HOP/SR,
                'context_frames':CONTEXT_FRAMES,'context_samples':CONTEXT_SAMPLES,
                'context_seconds':CONTEXT_SAMPLES/SR,
                'update_frames':UPDATE_FRAMES,'update_seconds':UPDATE_FRAMES*HOP/SR,
                'lag_frames':LAG_FRAMES,'minimum_lag_from_frame_end_seconds':LAG_FRAMES*HOP/SR,
                'center':False,'fmin_hz':self.fmin,'fmax_hz':self.fmax,
                'mono_conversion':'arithmetic channel mean; phase cancellation possible',
                'resampler':'SoXR HQ float64, stateful, no final flush' if self.resampler else 'none',
                'soxr_version':self.soxr_version,'librosa_version':self.librosa_version,
                'estimator':'librosa.pyin' if self.librosa_version else 'injected estimator for tests',
                'additional_pyin_parameters':'defaults of recorded librosa version',
                'tracking':'Viterbi recomputed on each bounded context; no persistent HMM across jobs',
                'timestamps':'frame center, start/end retained; confirmation=context right edge on analysis grid',
                'warmup':'first job after about 2 s; initially emits historical confirmed frames in a batch',
                'unvoiced':'missing F0/MIDI; voicing probability retained, not F0 accuracy probability',
                'tail':'no future padding, no terminal resampler flush, no forced unconfirmed frame emission',
                'paper':'Mauch & Dixon (2014), pYIN, ICASSP',
                'paper_url':'https://webspace.eecs.qmul.ac.uk/s.e.dixon/pub/2014/MauchDixon-PYIN-ICASSP2014.pdf',
                'parameters_source':'F0 live configuration',
                'PRIN_adaptations':['bounded context 192 frames','update 10 frames','confirmation lag 20 frames',
                                    'center=False and global grid','stateful SoXR','emit each frame once'],
                'numpy_version':np.__version__}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='Optional audio file replay; omit for live device')
    p.add_argument('--device', help='sounddevice input device name or index')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--out', required=True)
    p.add_argument('--monophonic', action='store_true')
    p.add_argument('--fmin', type=float, default=FMIN)
    p.add_argument('--fmax', type=float, default=FMAX)
    a = p.parse_args()
    if not a.monophonic: p.error('--monophonic is required for isolated-part input')
    out = Path(a.out)
    if any((out / n).exists() for n in ('f0_live_frames.csv', 'f0_live_summary.json', 'metadata.json')):
        p.error('Output exists; choose a fresh directory')
    if a.input and a.device:
        p.error('--device applies only to live capture')
    if a.input:
        samples, sr, decoder = read_audio(a.input)
        stream = F0LiveStream(sr, samples.shape[1], monophonic=True, fmin=a.fmin, fmax=a.fmax)
        source_meta = {'source': str(Path(a.input).resolve()), 'mode': 'file replay; not live capture', **decoder}
    else:
        try:
            import sounddevice as sd
        except ImportError:
            p.error('Live input requires sounddevice; install requirements-live.txt')
        stream = F0LiveStream(a.sample_rate, a.channels, monophonic=True, fmin=a.fmin, fmax=a.fmax)
        device = int(a.device) if a.device and a.device.isdecimal() else a.device
        sd.check_input_settings(device=device, channels=a.channels, samplerate=a.sample_rate, dtype='float32')
        source_meta = {'mode': 'live capture', 'device': sd.query_devices(device, 'input'),
                       'sounddevice_version': sd.__version__}
    out.mkdir(parents=True, exist_ok=True)
    metadata = {**stream.metadata(), **source_meta, 'status': 'running'}
    meta_path = out / 'metadata.json'
    meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    count = 0
    try:
        with (out / 'f0_live_frames.csv').open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['frame_index', 'start_seconds', 'end_seconds',
                                                  'time_seconds', 'confirmation_time_seconds', 'f0_hz', 'midi_semitones', 'voiced', 'voiced_probability'])
            writer.writeheader()

            def emit(rows):
                nonlocal count
                for row in rows:
                    writer.writerow(row)
                    print(json.dumps(row), flush=True)
                    count += 1
                f.flush()

            if a.input:
                for start in range(0, len(samples), 1024):
                    emit(stream.push(samples[start:start + 1024]))
            else:
                blocks = queue.Queue(maxsize=128)
                failure = []

                def callback(indata, frames, time_info, status):
                    # No DSP, disk I/O or printing in the acquisition callback.
                    if failure:
                        return
                    if status:
                        failure.append(str(status))
                        return
                    try:
                        blocks.put_nowait(indata.copy())
                    except queue.Full:
                        failure.append('Processing queue overflow; audio continuity lost')

                with sd.InputStream(device=device, samplerate=stream.sr, channels=stream.channels,
                                    dtype='float32', blocksize=0, callback=callback) as capture:
                    metadata['device_latency_seconds'] = capture.latency
                    print('Live capture started; Ctrl+C to stop.', file=sys.stderr)
                    while True:
                        if failure:
                            stream.failed = True
                            raise RuntimeError(failure[0])
                        try:
                            block = blocks.get(timeout=.1)
                        except queue.Empty:
                            continue
                        if failure:
                            stream.failed = True
                            raise RuntimeError(failure[0])
                        emit(stream.push(block))
        metadata['status'] = 'complete'
    except KeyboardInterrupt:
        metadata['status'] = 'stopped_by_user'
    except Exception as exc:
        metadata['status'] = 'failed'
        metadata['error'] = str(exc)
        raise
    finally:
        metadata['resampler_pending_output_seconds'] = stream.delay_seconds()
        metadata['n_emitted_frames'] = count
        metadata['n_processed_samples'] = stream.total_samples
        metadata['unprocessed_buffer_samples'] = len(stream.buffer)
        meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
        (out / 'f0_live_summary.json').write_text(json.dumps(stream.summary(), indent=2), encoding='utf-8')




if __name__ == '__main__': main()
