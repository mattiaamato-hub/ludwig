"""PRIN live detected attack rate; positive log-Mel flux and delayed peak picking."""
# Guida alla lettura: audio -> onset strength -> picchi confermati -> densita.
# Tre classi separano rilevamento degli attacchi, conteggio e gestione del flusso.
# Il main salva eventi e densita; nel terminale stampa solo la densita.

import argparse
import csv
import json
import math
import queue
import sys
from collections import deque
from pathlib import Path

import numpy as np
if __package__:
    from .onset_strength import OnsetStrengthStream
    from .rms import read_audio
else:
    from onset_strength import OnsetStrengthStream
    from rms import read_audio


# RILEVATORE DI ATTACCHI: cerca picchi nella curva di onset strength
# ricevuta ogni 4 ms. Attende 3 valori successivi (12 ms) per confermarli.
# Gli eventi rilevati nel mix non corrispondono necessariamente a singole note.
class ConfirmedAttackPicker:
    """4 ms flux grid: 32/12 ms max, 100/12 ms average, 32 ms refractory."""
    # threshold e il margine sopra la media locale, nelle unita della curva
    # di onset strength: non e una soglia di volume o di dB SPL.
    def __init__(self, threshold=10.0):
        if not math.isfinite(threshold) or threshold < 0:
            raise ValueError('Finite nonnegative threshold required')
        self.threshold = float(threshold)
        # history: contesto recente (indice, tempo, forza); latest: ultimo
        # indice ricevuto; candidate: punto da valutare; last_peak: ultimo
        # picco accettato; last_time: controllo della continuita temporale.
        self.history = deque()
        self.latest = -1
        self.candidate = 0
        self.last_peak = -1000000
        self.last_time = None

    # Riceve una riga di onset strength e restituisce eventuali eventi
    # appena confermati. Una lista vuota significa nessun nuovo attacco.
    def push(self, row):
        value, time = row['onset_strength_raw'], row['time_seconds']
        if not math.isfinite(value) or value < 0 or not math.isfinite(time):
            raise ValueError('Finite nonnegative strength and finite time required')
        if self.last_time is not None and not math.isclose(time-self.last_time, .004, abs_tol=1e-9):
            raise ValueError('Continuous 4 ms strength grid required')
        self.last_time = time
        self.latest += 1
        self.history.append((self.latest, time, value))
        events = []
        # Valuta il candidato solo dopo aver ricevuto i 12 ms successivi.
        # I tempi sono quelli del segnale analizzato, non l'orologio del PC.
        if self.latest >= self.candidate + 3:
            index = self.candidate
            context = list(self.history)
            candidate = next(r for r in context if r[0] == index)
            # Massimo locale: da 32 ms prima a 12 ms dopo il candidato.
            # Media locale: da 100 ms prima a 12 ms dopo, candidato incluso.
            # All'inizio usa solo la storia disponibile, senza aggiungere zeri.
            maximum = max(r[2] for r in context if index-8 <= r[0] <= index+3)
            average = np.mean([r[2] for r in context if index-25 <= r[0] <= index+3])
            previous = next((r[2] for r in context if r[0] == index-1), -1)
            # Accetta un valore positivo, massimo nel contesto, superiore
            # al precedente e almeno pari a media + soglia. Su un plateau
            # puo accettare il primo massimo, non i successivi valori uguali.
            # Distanza dall'ultimo attacco >32 ms: almeno 36 ms sulla griglia.
            if (candidate[2] > 0 and candidate[2] == maximum and candidate[2] > previous
                    and candidate[2] >= average+self.threshold and index-self.last_peak > 8):
                # Conserva tempo e forza del picco originale, ma lo rende
                # disponibile solo ora. confirmation_time_seconds e 12 ms
                # dopo il picco sulla griglia, non il tempo fisico di emissione.
                # Acquisizione, ricampionamento e calcolo aggiungono latenza.
                events.append({'attack_time_seconds': candidate[1], 'confirmation_time_seconds': time,
                               'strength': candidate[2]})
                self.last_peak = index
            self.candidate += 1
            # Elimina la storia che non serve piu ai prossimi candidati.
            while self.history and self.history[0][0] < self.candidate-25:
                self.history.popleft()
        return events


# DENSITA TEMPORALE: conta gli attacchi in finestre di 2 s e divide per 2.
# Aggiorna ogni secondo: (0,2], (1,3], (2,4]... Un attacco puo contribuire
# a finestre sovrapposte. Ogni attacco pesa 1, indipendentemente dalla forza.
class AttackRateAccumulator:
    def __init__(self):
        self.events = deque()
        # Nessuna densita su finestre parziali: il primo risultato riguarda
        # i primi 2 s. watermark indica fino a dove il rilevatore ha deciso.
        self.next_end = 2.0
        self.total_attacks = self.n_windows = 0
        self.last_end = None
        self.watermark = 0.0

    # Aggiunge gli eventi e chiude solo finestre interamente confermate,
    # evitando di pubblicare un conteggio prima che arrivino tutti i picchi.
    def advance(self, events, confirmed_until):
        if confirmed_until < self.watermark:
            raise ValueError('Confirmation watermark must be monotonic')
        for event in events:
            self.events.append(event['attack_time_seconds'])
            self.total_attacks += 1
        self.watermark = confirmed_until
        rows = []
        while self.next_end <= confirmed_until + 1e-12:
            while self.events and self.events[0] <= self.next_end-2:
                self.events.popleft()
            # L'intervallo e aperto a sinistra e chiuso a destra: (t-2,t].
            # Un evento esattamente a t-2 e escluso, uno a t e incluso.
            count = sum(t <= self.next_end for t in self.events)
            rows.append({'frame_index': self.n_windows, 'start_seconds': self.next_end-2,
                         'end_seconds': self.next_end, 'time_seconds': self.next_end,
                         'n_detected_attacks': count, 'detected_attack_rate_per_second': count/2})
            self.n_windows += 1
            self.last_end = self.next_end
            self.next_end += 1
        # Keep only event times potentially needed by the next reporting window.
        while self.events and self.events[0] <= self.next_end-2:
            self.events.popleft()
        return rows


# ANALIZZATORE COMPLETO A BLOCCHI: collega il calcolo di onset strength
# (importato, non duplicato), il rilevatore di picchi e il conteggio.
# Si usa lo stesso percorso per microfono e replay da file.
class DetectedAttackRateStream:
    def __init__(self, sr, channels=1, threshold=10.0):
        self.flux = OnsetStrengthStream(sr, channels)
        self.sr, self.channels = self.flux.sr, self.flux.channels
        self.picker = ConfirmedAttackPicker(threshold)
        self.rate = AttackRateAccumulator()
        # last_events contiene gli eventi confermati nell'ultima push; il main
        # li salva separatamente dalle righe di densita restituite da push.
        self.failed = False
        self.last_events = []

    # Espone campioni e buffer dell'analizzatore audio sottostante.
    # ready richiede la prima finestra di densita, non solo il primo onset.
    @property
    def total_samples(self): return self.flux.total_samples

    @property
    def buffer(self): return self.flux.buffer

    @property
    def state(self): return 'warming_up' if not self.rate.n_windows else 'ready'

    # Riceve audio, produce righe di densita e aggiorna last_events.
    # Puo confermare attacchi anche senza produrre una nuova riga di densita.
    def push(self, block):
        if self.failed: raise RuntimeError('Stream invalidated; start a new stream')
        self.last_events = []
        rows = []
        for flux_row in self.flux.push(block):
            events = self.picker.push(flux_row)
            self.last_events.extend(events)
            # All'ultimo tempo della curva sottrae l'attesa di 12 ms:
            # fino a questo punto i candidati sono stati tutti valutati.
            watermark = max(0, flux_row['time_seconds']-.012)
            rows.extend(self.rate.advance(events, watermark))
        return rows

    # Documenta frontend, soglia, regole dei picchi e definizione del rate.
    # La curva completa di onset strength resta interna e non viene salvata.
    def metadata(self):
        return {**self.flux.metadata(), 'feature': 'detected_attack_rate',
                'detector': 'PRIN delayed peak heuristic',
                'threshold_flux_units': self.picker.threshold,
                'max_past_seconds': .032, 'max_following_seconds': .012,
                'mean_past_seconds': .100, 'mean_following_seconds': .012,
                'minimum_separation': 'strictly greater than 32 ms; 4 ms grid',
                'plateaus': 'candidate must exceed previous value; earliest plateau maximum',
                'early_history': 'use available past history, no zero padding',
                'rate_definition': 'confirmed attack timestamps in (t-2,t], divided by 2; update 1 s',
                'warmup': 'no rate until t=2 s window is confirmed; no partial-window rates',
                'units': 'detected mix attacks/second, not note count',
                'online_method_paper': 'Böck, Krebs & Schedl (2012), Evaluating the Online Capabilities of Onset Detection Methods, ISMIR 49–54',
                'online_method_url': 'https://www.cp.jku.at/research/papers/Boeck_etal_ISMIR_2012.pdf',
                'peak_method_url': 'https://librosa.org/doc/0.11.0/generated/librosa.util.peak_pick.html',
                'PRIN_detector_adaptations': ['approved raw log-Mel flux frontend', 'all peak numeric parameters',
                                             'plateau handling and truncated startup history', 'past-window rate and delayed watermark']}

    # Totale degli attacchi confermati, numero di finestre e copertura.
    # Non somma i conteggi delle finestre, che sono sovrapposte. Alla chiusura
    # i candidati finali senza 12 ms successivi non vengono confermati.
    def summary(self):
        return {'n_detected_attacks': self.rate.total_attacks,
                'n_rate_windows': self.rate.n_windows,
                'last_rate_window_end_seconds': self.rate.last_end,
                'confirmed_until_seconds': self.rate.watermark,
                'processed_input_duration_seconds': self.total_samples/self.sr,
                'resampler_pending_output_seconds': self.flux.resampler_delay_seconds()}


# AVVIO E OUTPUT
# --input seleziona un file da elaborare a blocchi senza attese in tempo reale;
# senza --input si acquisisce dal dispositivo. --threshold regola il picker.
# Non serve --live: questo script usa sempre l'analizzatore streaming.
# Output: CSV degli eventi, CSV della densita, riassunto JSON e metadati.
# Rifiuta output gia presenti.
def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='Optional audio file replay; omit for live device')
    p.add_argument('--device', help='sounddevice input device name or index')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--out', required=True)
    p.add_argument('--threshold', type=float, default=10.0)
    a = p.parse_args()
    out = Path(a.out)
    if any((out / n).exists() for n in ('detected_attack_rate_windows.csv', 'detected_attack_rate_summary.json', 'detected_attacks.csv', 'metadata.json')):
        p.error('Output exists; choose a fresh directory')
    if a.input and a.device:
        p.error('--device applies only to live capture')
    if a.input:
        samples, sr, decoder = read_audio(a.input)
        stream = DetectedAttackRateStream(sr, samples.shape[1], a.threshold)
        source_meta = {'source': str(Path(a.input).resolve()), 'mode': 'file replay; not live capture', **decoder}
    else:
        try:
            import sounddevice as sd
        except ImportError:
            p.error('Live input requires sounddevice; install requirements-live.txt')
        stream = DetectedAttackRateStream(a.sample_rate, a.channels, a.threshold)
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
        with (out / 'detected_attack_rate_windows.csv').open('w', newline='', encoding='utf-8') as f, (out / 'detected_attacks.csv').open('w', newline='', encoding='utf-8') as ef:
            event_writer = csv.DictWriter(ef, fieldnames=['attack_time_seconds', 'confirmation_time_seconds', 'strength'])
            event_writer.writeheader()
            writer = csv.DictWriter(f, fieldnames=['frame_index', 'start_seconds', 'end_seconds',
                                                  'time_seconds', 'n_detected_attacks', 'detected_attack_rate_per_second'])
            writer.writeheader()

            # Salva i singoli eventi (picco, conferma, forza) nel CSV eventi.
            # Salva e stampa come JSON SOLO le righe di densita, ogni 1 s
            # del segnale quando la finestra e confermata. Non stampa
            # un messaggio per ogni attacco e non invia trigger di rete.
            def emit(rows):
                nonlocal count
                event_writer.writerows(stream.last_events)
                ef.flush()
                for row in rows:
                    writer.writerow(row)
                    print(json.dumps(row), flush=True)
                    count += 1
                f.flush()

            if a.input:
                for start in range(0, len(samples), 1024):
                    emit(stream.push(samples[start:start + 1024]))
            else:
                # La coda separa l'acquisizione dal calcolo/salvataggio.
                # Se si riempie, si interrompe per perdita di continuita.
                blocks = queue.Queue(maxsize=128)
                failure = []

                # La callback copia i campioni e segnala errori; il lavoro
                # di analisi e scrittura viene eseguito dal ciclo principale.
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
                    # Consuma i blocchi conservando lo stato tra chiamate.
                    # Errori del dispositivo o della coda invalidano il flusso.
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
    # Ctrl+C chiude con stato stopped_by_user; gli altri errori vengono
    # registrati e rilanciati. finally salva comunque metadati e riassunto.
    # Non svuota la coda audio, non forza l'uscita del ricampionatore
    # e non genera finestre di densita parziali alla fine.
    except KeyboardInterrupt:
        metadata['status'] = 'stopped_by_user'
    except Exception as exc:
        metadata['status'] = 'failed'
        metadata['error'] = str(exc)
        raise
    finally:
        metadata['resampler_pending_output_seconds'] = stream.flux.resampler_delay_seconds()
        metadata['n_emitted_frames'] = count
        metadata['n_processed_samples'] = stream.total_samples
        metadata['unprocessed_buffer_samples'] = len(stream.buffer)
        meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
        (out / 'detected_attack_rate_summary.json').write_text(json.dumps(stream.summary(), indent=2), encoding='utf-8')




# Avvia il programma solo eseguendo il file, non quando viene importato.
if __name__ == '__main__': main()
