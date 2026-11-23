"""PRIN live majorness: past 4 seconds, update 500 ms; Krumhansl–Kessler profiles."""
# Guida alla lettura: profili tonali -> confronto con il chroma -> classe
# streaming -> avvio, acquisizione e salvataggio. La majorness confronta
# somiglianza con profili maggiori e minori; non misura emozione o probabilita.

import argparse
import csv
import json
import math
import queue
import sys
from pathlib import Path

import numpy as np

# PROFILI DI RIFERIMENTO: 12 pesi per le classi di note da Do a Si.
# Questi vettori rappresentano Do maggiore e Do minore; ruotandoli si
# ottengono i profili delle altre toniche. Non sono soglie o note rilevate.
# C,C#,D,D#,E,F,F#,G,G#,A,A#,B; Krumhansl (1990), Krumhansl–Kessler profiles.
MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


# PUNTEGGIO: riceve un vettore di 12 pesi spettrali (chroma), con Do primo.
# Le ottave sono unite: tutti i Do contribuiscono alla stessa classe, ecc.
# Non si stimano prima singole note o frequenze fondamentali.
def score_chroma(chroma):
    chroma = np.asarray(chroma, dtype=float)
    if chroma.shape != (12,) or not np.all(np.isfinite(chroma)) or np.any(chroma < 0):
        raise ValueError('Expected 12 finite nonnegative chroma values, C first')
    # Senza contenuto restituisce None/silent. Un chroma quasi uniforme
    # dopo la normalizzazione restituisce None/uniform_chroma: manca un
    # profilo differenziato utile per il confronto con le tonalita.
    if chroma.sum() == 0:
        return None, 'silent'
    # Normalizza la somma, sottrae la media e normalizza la lunghezza.
    # Il prodotto scalare con un profilo trattato allo stesso modo equivale
    # alla correlazione di Pearson. Il livello globale si cancella.
    centered = chroma / chroma.sum()
    centered -= centered.mean()
    length = np.linalg.norm(centered)
    if length <= 1e-12:
        return None, 'uniform_chroma'
    centered /= length
    scores = []
    # Per ciascun modo prova le 12 toniche e conserva la correlazione massima.
    # Le migliori toniche maggiore e minore possono essere diverse.
    for profile in (MAJOR, MINOR):
        profile = profile - profile.mean()
        profile = profile / np.linalg.norm(profile)
        scores.append(max(float(np.dot(centered, np.roll(profile, tonic))) for tonic in range(12)))
    # Positivo: maggiore somiglianza al modo maggiore; negativo: al minore.
    # Vicino a zero: correlazioni simili, non necessariamente entrambe alte.
    # Non restituisce la tonalita vincente ne una probabilita calibrata.
    return scores[0] - scores[1], 'valid'


# ANALISI STREAMING: accumula 4 s di audio passato e aggiorna ogni 500 ms.
# Per ogni contesto costruisce il chroma e poi chiama score_chroma.
# Le finestre di contesto sono sovrapposte e non richiedono audio futuro.
class MajornessStream:
    # sr: sample rate originale (nessun ricampionamento); channels: canali.
    # I blocchi ricevuti hanno forma campioni x canali, o vettore se mono.
    def __init__(self, sr, channels=1):
        if not isinstance(sr, (int, np.integer)) or sr < 1000:
            raise ValueError('Integer sample rate >= 1000 Hz required')
        if not isinstance(channels, (int, np.integer)) or channels < 1:
            raise ValueError('Positive integer channels required')
        self.sr, self.channels = int(sr), int(channels)
        # Dentro il contesto di 4 s usa FFT su frame di 100 ms ogni 50 ms.
        # update indica ogni quanto produrre una nuova stima (500 ms),
        # non il passo delle FFT. Le durate sono arrotondate in campioni.
        self.frame = int(math.floor(sr * .1 + .5))
        self.hop = int(math.floor(sr * .05 + .5))
        self.context = 4 * self.sr
        self.update = int(math.floor(sr * .5 + .5))
        self.window = np.hanning(self.frame + 1)[:-1]
        frequencies = np.fft.rfftfreq(self.frame, 1 / self.sr)
        # Matrice che distribuisce ogni bin FFT nelle due classi di note
        # vicine, con interpolazione in semitoni e riferimento La4=440 Hz.
        # Il modulo 12 unisce le ottave; la componente DC (0 Hz) e esclusa.
        self.filters = np.zeros((12, len(frequencies)))
        # PRIN linear interpolation in equal-tempered semitone coordinates; DC excluded.
        valid = frequencies > 0
        pitches = 69 + 12 * np.log2(frequencies[valid] / 440)
        lower = np.floor(pitches).astype(int)
        fraction = pitches - lower
        indices = np.flatnonzero(valid)
        self.filters[lower % 12, indices] = 1 - fraction
        self.filters[(lower + 1) % 12, indices] += fraction
        # buffer conserva l'audio ancora utile; total_samples conta l'ingresso;
        # next_end e la fine del prossimo contesto. La prima stima e a 4 s.
        self.buffer = np.empty((0, self.channels))
        self.total_samples = 0
        self.next_end = self.context
        self.failed = False

    # warming_up prima di 4 s; ready dopo, anche se il risultato e mancante
    # per silenzio o chroma uniforme. Lo stato delle righe lo specifica.
    @property
    def state(self):
        return 'warming_up' if self.total_samples < self.context else 'ready'

    # Aggiunge un blocco e restituisce le nuove righe disponibili.
    # Prima dei 4 s, o tra aggiornamenti, puo restituire una lista vuota.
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
        buffer_start = self.total_samples - len(self.buffer)
        rows = []
        # Estrae solo contesti completi gia ricevuti. buffer_start traduce
        # le posizioni assolute del segnale in posizioni nel buffer corrente.
        while self.next_end <= self.total_samples:
            left = self.next_end - self.context - buffer_start
            context = self.buffer[left:left + self.context]
            chroma = np.zeros(12)
            # Hann -> FFT -> POTENZA (magnitudine al quadrato), poi media
            # delle potenze dei canali. Somma i contributi chroma dei frame
            # nel contesto: i frame piu energetici contribuiscono maggiormente.
            # Le armoniche partecipano al chroma insieme alle fondamentali.
            for start in range(0, len(context) - self.frame + 1, self.hop):
                power = np.abs(np.fft.rfft(context[start:start + self.frame] * self.window[:, None], axis=0)) ** 2
                chroma += self.filters @ power.mean(axis=1)
            # Timestamp alla fine del contesto: a t=4 s usa 0-4 s,
            # a t=4.5 s usa 0.5-4.5 s, ecc. Non e l'orario del dispositivo.
            row = {'frame_index': (self.next_end - self.context) // self.update,
                         'start_seconds': (self.next_end - self.context) / self.sr,
                         'end_seconds': self.next_end / self.sr,
                         'time_seconds': self.next_end / self.sr}
            row.update(self.describe_chroma(chroma, row['time_seconds']))
            rows.append(row)
            self.next_end += self.update
        # Keep only samples needed for the next context, independent of block boundaries.
        retain_start = max(0, self.next_end - self.context)
        self.buffer = self.buffer[max(0, retain_start - buffer_start):]
        return rows

    # Converte il chroma in valore e stato. Metodo separato per riusare
    # la struttura di analisi anche in altri descrittori tonali.
    # Il runner WAV usa live_fast.py per riutilizzare i frame sovrapposti,
    # mantenendo questo confronto e la stessa definizione della feature.
    def describe_chroma(self, chroma, time_seconds):
        value, state = score_chroma(chroma)
        return {'majorness': value, 'state': state}

    # Documenta parametri, profili e adattamenti. Nessuna soglia assoluta
    # per il quasi-silenzio: rumore debole puo comunque produrre una stima.
    def metadata(self):
        return {'feature': 'majorness', 'sample_rate': self.sr, 'channels': self.channels,
                'context_seconds': 4, 'update_seconds_actual': self.update / self.sr,
                'frame_samples': self.frame, 'hop_samples': self.hop,
                'frame_seconds_actual': self.frame / self.sr, 'hop_seconds_actual': self.hop / self.sr,
                'window': 'periodic Hann; complete frames, no padding',
                'chroma': '12 C-first bins; linear semitone interpolation, A4=440; DC excluded',
                'weighting': 'channel mean power spectra summed over frames; no octave weighting',
                'definition': 'max Pearson correlation major - max Pearson correlation minor',
                'profiles': {'major_C': MAJOR.tolist(), 'minor_C': MINOR.tolist()},
                'profiles_source': 'Krumhansl (1990), Cognitive Foundations of Musical Pitch; Krumhansl–Kessler',
                'missing': 'zero chroma or L2 norm of centered normalized chroma <= 1e-12',
                'warmup': 'no estimate before 4 seconds; state property warming_up',
                'units': 'difference of correlations; not valence or calibrated probability',
                'timestamps': 'right edge relative to stream start; no future audio',
                'paper_url': 'https://archives.ismir.net/ismir2009/paper/000121.pdf',
                'paper': 'Eerola, Lartillot & Toiviainen (2009), section 4.1.2',
                'PRIN_adaptations': ['4 s causal context / 500 ms update', '100 ms STFT / 50 ms hop',
                                    'NumPy interpolated chroma power front-end; not MIRtoolbox replica',
                                    'channel power mean, fixed tuning and missing rule'],
                'numpy_version': np.__version__}


# AVVIO: senza --input acquisisce dal dispositivo; con --input legge
# un file e lo elabora a blocchi senza attendere il tempo reale.
# Usa sempre il percorso streaming, senza --live. Per il replay avviare
# come modulo: python -m prin_features.majorness (import relativo di rms).
# Salva majorness_frames.csv e metadata.json; non un riassunto temporale.
# Rifiuta output gia presenti.
def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='Optional audio file replay; omit for live device')
    p.add_argument('--device', help='sounddevice input device name or index')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    out = Path(a.out)
    if any((out / n).exists() for n in ('majorness_frames.csv', 'metadata.json')):
        p.error('Output exists; choose a fresh directory')
    if a.input and a.device:
        p.error('--device applies only to live capture')
    if a.input:
        from .rms import read_audio
        samples, sr, decoder = read_audio(a.input)
        stream = MajornessStream(sr, samples.shape[1])
        source_meta = {'source': str(Path(a.input).resolve()), 'mode': 'file replay; not live capture', **decoder}
    else:
        try:
            import sounddevice as sd
        except ImportError:
            p.error('Live input requires sounddevice; install requirements-live.txt')
        stream = MajornessStream(a.sample_rate, a.channels)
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
        with (out / 'majorness_frames.csv').open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['frame_index', 'start_seconds', 'end_seconds',
                                                  'time_seconds', 'majorness', 'state'])
            writer.writeheader()

            # Salva ogni stima nel CSV e la stampa come JSON. None diventa
            # null nel JSON e cella vuota nel CSV. Circa 2 stime al secondo
            # dopo il contesto iniziale di 4 s, oltre alle latenze audio/calcolo.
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
                # La coda separa acquisizione e analisi. Se si riempie,
                # la continuita dell'audio non e garantita e il flusso termina.
                blocks = queue.Queue(maxsize=128)
                failure = []

                # Copia soltanto i campioni e segnala problemi: il lavoro
                # di calcolo, stampa e salvataggio resta nel ciclo principale.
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
                    # Preleva blocchi mantenendo la stessa istanza e il suo
                    # contesto. Errori audio o overflow invalidano il flusso.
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
    # Ctrl+C chiude con stato stopped_by_user; gli altri errori sono
    # registrati e rilanciati. finally salva comunque i metadati.
    # Non elabora la coda residua e non completa il contesto finale con zeri.
    except KeyboardInterrupt:
        metadata['status'] = 'stopped_by_user'
    except Exception as exc:
        metadata['status'] = 'failed'
        metadata['error'] = str(exc)
        raise
    finally:
        metadata['n_emitted_frames'] = count
        metadata['n_processed_samples'] = stream.total_samples
        metadata['unprocessed_buffer_samples'] = len(stream.buffer)
        meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')


# Avvia l'interfaccia solo quando il modulo e eseguito, non importato.
if __name__ == '__main__':
    main()
