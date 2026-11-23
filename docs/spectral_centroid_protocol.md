# Centroide spettrale: protocollo autorizzato

Riferimento per la selezione della feature: Eerola, Lartillot & Toiviainen (2009),
*Prediction of Multidimensional Emotional Ratings in Music from Audio Using
Multivariate Regression Models*, ISMIR, pp.621–626,
[§4.1.1, p.623](https://archives.ismir.net/ismir2009/paper/000121.pdf).
Il centroide è fra i descrittori timbrici del modello di emozioni musicali.
Non si attribuisce alla singola feature una misura diretta di arousal o valenza.
Il paper specifica finestre di 46 ms con sovrapposizione del 50%: passo 23 ms.

## Definizione e procedura

`centroid(t) = sum_k(f_k * M_k(t)) / sum_k(M_k(t))`, in Hz,
dove M è la magnitudine dello spettro. La definizione a magnitudine è coerente
con [librosa spectral_centroid](https://librosa.org/doc/0.11.0/generated/librosa.feature.spectral_centroid.html);
il nuovo modulo usa NumPy, senza dipendere da librosa. Non si dichiara una
replica esatta di MIRtoolbox usato dal paper.

Scelte PRIN: Hann periodica; rFFT senza normalizzazione, includendo DC e
Nyquist quando presente; magnitudini dei canali mediate prima del centroide.
Questa combinazione evita cancellazioni stereo di fase e pesa maggiormente
i canali con magnitudine maggiore. Non è la media dei centroidi per canale.
Frequenza di campionamento originale, senza resampling, filtri o normalizzazione.

Frame e passo arrotondati al campione più vicino, mezzi verso l'alto. Solo frame
completi, nessun padding. Timestamp al bordo destro, con inizio e fine conservati.
La coda non coperta è registrata. Spettro nullo: valore mancante; non si applica
una soglia arbitraria al quasi-silenzio, che può quindi produrre centroidi di rumore.

## Input e disponibilità

Audio mono, stereo o multicanale, anche polifonico, finito e di almeno 46 ms.
Il centroide è un descrittore globale di brillantezza; dipende anche da registro,
orchestrazione, registrazione e frequenza di campionamento. Per confrontare
registrazioni serve coerenza della banda disponibile.

| Formato | Disponibilità |
|---|---|
| Audio | Diretta, sullo spettro del segnale |
| MIDI | Solo dopo rendering audio; dipende dai suoni utilizzati |
| MusicXML/MEI/**kern | Solo dopo rendering audio; non ricavabile dalle sole altezze |

Richiede NumPy. Il decoder condiviso con RMS usa soundfile se presente;
altrimenti legge WAV PCM intero 8/16/24/32 bit. Nessuna separazione di sorgenti.

## Uso e output

```console
python -m prin_features.spectral_centroid brano.wav --out output/centroid_brano
```

`spectral_centroid_frames.csv`: curva in Hz e tempi; celle vuote nei frame nulli.
`spectral_centroid_summary.json`: media e deviazione standard di popolazione
sui soli frame validi, numero di frame validi/mancanti e coda non coperta.
Per un file interamente silenzioso i riassunti sono null, non zero.
`metadata.json`: hash sorgente, decoder, parametri effettivi, riferimento e
adattamenti. Gli output esistenti non vengono sovrascritti.

Verifica: tono noto, due toni con pesi di magnitudine diversi, invarianza al
guadagno, stereo in opposizione di fase, silenzio, tempi/coda e export WAV.
Non è ancora validato su registrazioni musicali annotate. Il precedente audio.py
resta un prototipo: per questo protocollo usare il modulo dedicato.

## Adattamento live autorizzato

Definizione e parametri approvati invariati: frame Hann periodici 46 ms,
hop 23 ms, media delle magnitudini dei canali prima del rapporto pesato.
SpectralCentroidStream(sr,channels).push(samples × channels) conserva i campioni
residui tra blocchi, senza audio futuro o padding. Stato warming_up prima del
primo frame, ready dopo. Il silenzio ha centroid missing, non zero.

```console
python -m prin_features.spectral_centroid --live --out output/centroid_live
python -m prin_features.spectral_centroid --live --device 1 --channels 2 --out output/centroid_stereo
python -m prin_features.spectral_centroid --live --input brano.wav --out output/centroid_replay
```

Sample rate nativo, default dispositivo 48000 Hz configurabile. Primo risultato
dopo 46 ms di audio; latenza effettiva include dispositivo, coda e calcolo.
Timestamp al bordo destro relativo ai campioni processati, non al clock hardware.
Il callback sounddevice copia in una coda limitata a 128 blocchi; il consumatore
calcola/scrive fuori dal callback. Overflow o errore dispositivo interrompono
il flusso con stato failed. Ctrl+C chiude i file. Nessun audio viene registrato.
Replay da file elabora a blocchi senza attese: non è una prova di latenza live.

JSON progressivo e spectral_centroid_frames.csv; missing null in JSON, celle
vuote in CSV. metadata.json registra dispositivo, latenza riportata, parametri,
versioni e stato. Alla chiusura spectral_centroid_summary.json contiene media e
std di popolazione sui soli frame validi, via Welford in memoria costante;
conteggi validi/missing, durata processata e coda non coperta. Riassunti null
quando non ci sono frame validi. Nessun flush dei frame parziali o sovrascrittura.
In arresto possono rimanere blocchi non processati nella coda: durata e riassunti
si riferiscono ai campioni processati. Il frontend live è un adattamento PRIN,
non un cambiamento alla definizione bibliografica o ai parametri temporali.

Dipendenze live: NumPy e sounddevice; soundfile opzionale per il replay.
Per eseguire solo il centroide da un ingresso audio:
`python -m prin_features.spectral_centroid --live --out output/centroid_live`.

Verifica: equivalenza con offline per blocchi irregolari e sample rate con
arrotondamento, riassunti missing-aware, silenzio, tono noto, stereo in opposizione
di fase, assenza di campioni futuri/padding, CLI autonomo replay e no overwrite.
Acquisizione hardware ancora da verificare: sounddevice assente nel runtime locale.
