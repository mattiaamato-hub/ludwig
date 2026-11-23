"""Live tonal center, key clarity and PRIN 8-second tonal-center persistence."""
# Guida alla lettura: stima della tonalita -> persistenza del centro tonale
# -> classe streaming -> acquisizione e salvataggio. Riusa il chroma e
# i profili di majorness: contesto di 4 s, nuova stima ogni 500 ms.

import argparse
import csv
import json
import queue
import sys
from collections import deque
from pathlib import Path

import numpy as np
from .majorness import MAJOR, MINOR, MajornessStream, score_chroma

# Classi di note da Do a Si; le ottave non sono distinte nel chroma.
TONICS = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']


# STIMA: confronta il chroma con 24 profili (12 maggiori e 12 minori).
# Restituisce tonica/modo del migliore e la sua correlazione come key_clarity.
# Clarity non e una probabilita ne il distacco dalla seconda scelta.
def estimate_key(chroma):
    # Condivide controlli e casi mancanti con majorness: silenzio esatto
    # o chroma quasi uniforme dopo normalizzazione non danno una tonalita.
    _, state = score_chroma(chroma)  # same validation and missing rules as majorness
    missing = {'tonal_center': None, 'key_mode': None, 'key_clarity': None, 'state': state}
    if state != 'valid':
        return missing
    # Normalizza, sottrae la media e porta il vettore a lunghezza unitaria:
    # il prodotto scalare con ciascun profilo equivale a Pearson.
    centered = np.asarray(chroma, dtype=float)
    centered = centered / centered.sum()
    centered -= centered.mean()
    centered /= np.linalg.norm(centered)
    candidates = []
    # Ruota i profili maggiore/minore su tutte le toniche e conserva
    # ciascuna correlazione con la relativa tonica e il modo.
    for mode, profile in [('major', MAJOR), ('minor', MINOR)]:
        profile = profile - profile.mean()
        profile /= np.linalg.norm(profile)
        for tonic in range(12):
            candidates.append((float(np.dot(centered, np.roll(profile, tonic))), tonic, mode))
    best = max(c[0] for c in candidates)
    # Se piu candidati sono pari entro 1e-12, mantiene la chiarezza ma
    # non sceglie arbitrariamente una tonalita: stato ambiguous_key.
    # Due punteggi molto vicini ma fuori tolleranza NON sono segnalati ambigui.
    winners = [c for c in candidates if abs(c[0] - best) <= 1e-12]
    if len(winners) != 1:
        return {**missing, 'key_clarity': best, 'state': 'ambiguous_key'}
    _, tonic, mode = winners[0]
    return {'tonal_center': TONICS[tonic], 'key_mode': mode, 'key_clarity': best, 'state': 'valid'}


# PERSISTENZA: negli ultimi 8 s conta quante stime valide hanno la tonica
# attuale. Non misura la durata consecutiva della tonalita; ignora il modo
# (Do maggiore e Do minore contano entrambi come Do).
class TonalCenterPersistence:
    def __init__(self):
        # history conserva (tempo della stima, tonica); first_time serve
        # a distinguere la storia iniziale parziale da quella completa.
        self.history = deque()
        self.first_time = None

    # Aggiunge una stima in ordine temporale; tonic=None indica un risultato
    # mancante. Il tempo e quello del segnale, non l'orario del dispositivo.
    def update(self, time_seconds, tonic):
        if not np.isfinite(time_seconds) or (self.history and time_seconds <= self.history[-1][0]):
            raise ValueError('Finite strictly increasing estimate times required')
        if tonic is not None and tonic not in TONICS:
            raise ValueError('Unknown tonal center')
        if self.first_time is None:
            self.first_time = time_seconds
        self.history.append((time_seconds, tonic))
        # Mantiene l'intervallo (t-8,t]: esclude anche la stima esattamente
        # a t-8. Le stime mancanti restano nella storia ma non nel denominatore.
        while self.history and self.history[0][0] <= time_seconds - 8:
            self.history.popleft()
        valid = [center for _, center in self.history if center is not None]
        # Persistenza = occorrenze della tonica corrente / numero stime valide.
        # Con tonica mancante restituisce None. Inizialmente usa la storia
        # disponibile; completa dopo 8 s dalla prima stima (circa t=12 s).
        return {'tonal_center_persistence': valid.count(tonic) / len(valid) if tonic is not None and valid else None,
                'n_valid_estimates': len(valid), 'n_estimates_in_history': len(self.history),
                'persistence_history_complete': time_seconds - self.first_time >= 8}


# ANALIZZATORE: eredita buffer, FFT, chroma e gestione dei tempi da
# MajornessStream. Cambia solo la descrizione del chroma, aggiungendo
# tonalita, chiarezza e storia delle stime. Non duplica qui il calcolo audio.
class KeyClarityStream(MajornessStream):
    def __init__(self, sr, channels=1):
        super().__init__(sr, channels)
        self.persistence = TonalCenterPersistence()

    # Per ogni contesto di 4 s stima la tonalita e aggiorna la persistenza.
    # Il runner WAV usa live_fast.py per riutilizzare i frame tonali
    # sovrapposti; questa descrizione e la definizione restano le stesse.
    def describe_chroma(self, chroma, time_seconds):
        key = estimate_key(chroma)
        return {**key, **self.persistence.update(time_seconds, key['tonal_center'])}

    # Parte dai parametri del frontend di majorness e aggiunge regole
    # di stima, parita e persistenza. Non e un riassunto statistico dei valori.
    def metadata(self):
        meta = super().metadata()
        meta.update({'feature': 'key_clarity_and_tonal_center',
                     'definition': 'tonic/mode of best of 24 Pearson correlations; clarity=best correlation',
                     'units': 'correlation, not probability; persistence fraction 0–1',
                     'persistence_definition': 'fraction of valid estimates in (t-8,t] matching current tonic; mode ignored',
                     'persistence_warmup': 'partial history retained; complete history after 8 s since first estimate',
                     'ties': 'multiple winners within 1e-12: clarity retained, tonic/mode missing',
                     'method_reference': 'MIRtoolbox 1.7 mirkeystrength/mirkey, pp.151–155',
                     'method_url': 'https://www.jyu.fi/hytk/fi/laitokset/mutku/en/research/materials/mirtoolbox/manual1-7.pdf'})
        meta['PRIN_adaptations'] = meta['PRIN_adaptations'] + ['8 s estimate persistence, missing-aware', 'tie handling']
        return meta


# AVVIO: senza --input acquisisce dal dispositivo, con --input elabora
# un file a blocchi senza attese in tempo reale. Non serve --live.
# Avvio come modulo: python -m prin_features.key_clarity.
# Salva key_clarity_frames.csv e metadata.json, senza sovrascrivere output.
def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='Optional audio file replay; omit for live device')
    p.add_argument('--device', help='sounddevice input device name or index')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    out = Path(a.out)
    if any((out / n).exists() for n in ('key_clarity_frames.csv', 'metadata.json')):
        p.error('Output exists; choose a fresh directory')
    if a.input and a.device:
        p.error('--device applies only to live capture')
    if a.input:
        from .rms import read_audio
        samples, sr, decoder = read_audio(a.input)
        stream = KeyClarityStream(sr, samples.shape[1])
        source_meta = {'source': str(Path(a.input).resolve()), 'mode': 'file replay; not live capture', **decoder}
    else:
        try:
            import sounddevice as sd
        except ImportError:
            p.error('Live input requires sounddevice; install requirements-live.txt')
        stream = KeyClarityStream(a.sample_rate, a.channels)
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
        with (out / 'key_clarity_frames.csv').open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['frame_index', 'start_seconds', 'end_seconds',
                                                  'time_seconds', 'tonal_center', 'key_mode', 'key_clarity', 'state', 'tonal_center_persistence', 'n_valid_estimates', 'n_estimates_in_history', 'persistence_history_complete'])
            writer.writeheader()

            # Stampa e salva insieme tonica, modo, chiarezza, persistenza
            # e indicatori della storia. Primo risultato dopo 4 s, poi ogni
            # 500 ms del segnale, oltre alle latenze audio/calcolo.
            # I mancanti diventano null nel JSON e celle vuote nel CSV.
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
                # Coda limitata tra acquisizione e analisi. Overflow significa
                # perdita di continuita, quindi il flusso viene interrotto.
                blocks = queue.Queue(maxsize=128)
                failure = []

                # Copia soltanto l'audio e segnala problemi; FFT, confronto,
                # stampa e scrittura restano nel ciclo principale.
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
                    # Consuma la coda con la stessa istanza: mantiene
                    # sia il contesto audio sia la storia dei centri tonali.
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
    # Ctrl+C chiude con stato stopped_by_user. Gli altri errori vengono
    # registrati e rilanciati; finally aggiorna comunque i metadati.
    # Non completa con zeri il contesto finale e non svuota la coda residua.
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


# Avvia il programma solo eseguendo il modulo, non quando viene importato.
if __name__ == '__main__':
    main()
