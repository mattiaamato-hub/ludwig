# F0 live pYIN: protocollo autorizzato

Metodo: Mauch & Dixon (2014), *pYIN: A Fundamental Frequency Estimator Using
Probabilistic Threshold Distributions*, ICASSP, pp.659–663,
[paper](https://webspace.eecs.qmul.ac.uk/s.e.dixon/pub/2014/MauchDixon-PYIN-ICASSP2014.pdf).
[librosa.pyin](https://librosa.org/doc/0.11.0/generated/librosa.pyin.html)
produce candidati probabilistici e una sequenza F0/voicing tramite Viterbi.
La libreria non offre qui un decoder Viterbi persistente online: si usa un
adattamento PRIN a contesto limitato.

## Parametri e procedura

Parametri della configurazione live: 22050 Hz, frame 2048 campioni (92,88 ms), hop 220
(9,977 ms), fmin 65,4 Hz / fmax 1046,5 Hz, configurabili entro i limiti del frame.
Monofonia dichiarata richiesta; nessuna separazione sorgenti. Media aritmetica
dei canali prima del ricampionamento, con possibile cancellazione di fase stereo.

Per altre frequenze: unico soxr.ResampleStream HQ/float64 a 22050 Hz;
stato conservato, nessun resampling isolato dei blocchi. Vedere documentazione
[SoXR streaming](https://python-soxr.readthedocs.io/en/latest/soxr.html).

Adattamenti PRIN autorizzati:

- Contesto di 192 frame completi: 44068 campioni, circa 1,9985 s.
- Job ogni 10 hop: 2200 campioni, circa 99,77 ms.
- center=False: nessun padding per frame centrati, solo campioni già ricevuti.
- Conferma fino al frame con almeno 20 hop successivi disponibili: circa
  199,55 ms dal suo bordo destro. Il decoder usa il contesto completo ricevuto.
- Griglia globale fissa, emissione di ciascun frame una sola volta; nessuna revisione.

Il ritardo dal centro del frame è circa 246 ms per il più recente confermato,
più fino a un aggiornamento, resampler, hardware e calcolo. I primi risultati
arrivano dopo circa 2 s di audio e comprendono un batch di frame storici: quelli
iniziali hanno atteso più di 200 ms. Non si presenta 200 ms come latenza totale.
Il primo job emette 172 frame, poi 10 per aggiornamento completo.

Viterbi viene ricalcolato sul contesto mobile, senza stato HMM tra job; i frame
emessi non sono garantiti equivalenti alla soluzione offline sull'intero brano.
Possono verificarsi cambi di traiettoria ai confini fra job. I parametri di contesto,
ritardo e update non provengono dal paper, richiedono validazione empirica.

Timestamp time_seconds al centro del frame, con start/end conservati;
confirmation_time_seconds al bordo destro del contesto usato. Entrambi relativi
al segnale analizzato, non clock fisico o momento di stampa. Stato API warming_up
prima del primo job, ready dopo. Alla chiusura nessun padding, flush resampler
o emissione forzata della coda non confermata.

## Definizione, input e formati

F0 in Hz per frame voiced; MIDI continuo `69+12*log2(F0/440)`.
Frame unvoiced: F0/MIDI missing, senza interpolazione; voiced e probabilità
conservati. La probabilità riguarda voicing, non accuratezza dell'altezza.
Audio monofonico/parte isolata; su ensemble polifonico non stima tutte le F0.
MIDI/MusicXML hanno pitch codificato per nota, distinto da questo frontend acustico.
I default pYIN non specificati sono quelli della versione librosa registrata.

## Uso e output

```console
python -m prin_features.f0_live --monophonic --out output/f0_live
python -m prin_features.f0_live --monophonic --device 1 --out output/f0_device
python -m prin_features.f0_live --monophonic --input voce.wav --out output/f0_replay
```

NumPy e librosa; sounddevice per ingresso; SoXR se sample rate diverso da 22050.
Dipendenze in `requirements-live.txt`. Il modulo usa `rms.py` per leggere i WAV.

JSON progressivo, f0_live_frames.csv con tempi frame/conferma, f0_hz,
midi_semitones, voiced e voiced_probability; f0_live_summary.json alla chiusura
con conteggi, frazione voiced e ultima fine emessa; metadata.json con parametri,
versioni, dispositivo e stato. Nessuna mediana globale live: non si conserva una
curva illimitata in memoria. Missing null in JSON/celle vuote CSV, no overwrite.

Callback sounddevice copia in coda 128 blocchi; decoder e scrittura nel consumatore.
Errori/overflow interrompono con failed. Ctrl+C chiude, senza salvare audio.
I campioni dopo l'ultimo job rimangono non analizzati; i frame finali non confermati
non vengono emessi. La durata riassunta riguarda campioni processati, non eventuali
blocchi ancora in coda. Replay senza attese, non prova hardware in tempo reale.

## Verifica e limiti pratici

Test del wrapper con estimator sintetico esplicitamente identificato: warmup,
griglia globale, ritardo, emissione unica, missing, canali, errori e indipendenza
dai blocchi. Questi test non misurano accuratezza pYIN. Test separato su tono
440 Hz con pYIN reale eseguito solo se librosa disponibile.
Nel runtime locale librosa, SoXR e sounddevice assenti: accuratezza, resampling
e acquisizione non ancora verificati. Non è dimostrato che pYIN completi ogni
job entro circa 100 ms sul dispositivo finale; occorre misurare il tempo di
calcolo dopo warmup/JIT. La procedura è predisposta allo streaming, non certificata
per prestazioni real-time. Contesti/reset Viterbi e ritardo richiedono validazione
su voce/strumenti annotati prima dell'uso scientifico.
