# Spread spettrale live: protocollo autorizzato

Fonte della feature e dei parametri temporali: Eerola, Lartillot & Toiviainen
(2009), *Prediction of Multidimensional Emotional Ratings in Music from Audio
Using Multivariate Regression Models*, ISMIR, pp.621–626,
[§4.1.1](https://archives.ismir.net/ismir2009/paper/000121.pdf).
Il paper include spread, centroide ed entropia fra i descrittori timbrici,
con frame di 46 ms e sovrapposizione del 50%. Non è una misura autonoma di
arousal o valenza e non si replica esattamente MIRtoolbox.

Definizione: `sqrt(sum(M_k*(f_k-centroid)^2)/sum(M_k))`, in Hz;
centroide pesato dalle stesse magnitudini M. Corrisponde al secondo momento
spettrale normalizzato, come nella
[definizione spectral_bandwidth con p=2, norm=True](https://librosa.org/doc/0.11.0/generated/librosa.feature.spectral_bandwidth.html).
Calcolo NumPy, senza dipendenza librosa.

## Procedura e adattamenti PRIN

Frame 46 ms, hop 23 ms, arrotondamento al campione più vicino, mezzo verso
l'alto. Hann periodica, rFFT di magnitudine, DC incluso. Per più canali si
mediano le magnitudini prima del calcolo: nessuna cancellazione stereo di fase.
Nessuna normalizzazione del volume, filtro o resampling; sample rate del dispositivo
(default operativo 48000 Hz, configurabile). Queste scelte implementative,
il canale combinato e lo streaming sono adattamenti PRIN.

Buffer con stato che conserva i campioni fra blocchi. Si emette solo quando
è disponibile un frame completo, senza padding o campioni futuri. Primo risultato
dopo 46 ms di audio; successivi ogni 23 ms. La latenza effettiva include quella
del dispositivo, accodamento e calcolo: non è garantita pari a 46 ms.
Timestamp al bordo destro relativo all'inizio del flusso processato, non al clock
fisico del dispositivo. Al termine nessun flush con padding.

Spettro esattamente nullo: valore mancante, stato silent. Nessuna soglia per
quasi-silenzio: il rumore residuo può avere spread valido. Valore altrimenti
non negativo, stato valid. Risultati influenzati da registro, timbro e banda
disponibile; per confronti utilizzare frequenze di campionamento coerenti.

## Ingresso live e output

```console
python -m pip install -r requirements-live.txt
python -m prin_features.spectral_spread --out output/spread_live
python -m prin_features.spectral_spread --device 1 --sample-rate 48000 --channels 2 --out output/spread_stereo
```

sounddevice acquisisce da microfono/interfaccia. Il callback copia e accoda blocchi;
il calcolo e la scrittura avvengono nel consumatore. Coda limitata a 128 blocchi.
Un overflow o stato di errore del dispositivo interrompe l'estrazione e registra
failed, evitando di presentare audio discontinuo come una sequenza integra.
Ctrl+C ferma l'acquisizione e chiude i file. Non si salva la registrazione audio.

Output progressivo: JSON per frame su stdout (null sul silenzio) e
spectral_spread_frames.csv (celle vuote sul silenzio). metadata.json registra
parametri, dispositivo, latenza riportata dal dispositivo, versione, stato finale
e conteggio frame. Si rifiuta la sovrascrittura. Nessuna visualizzazione grafica
inclusa: stdout è utilizzabile come ingresso di un visualizzatore.

API riusabile: SpectralSpreadStream(sr, channels).push(samples), array
campioni × canali. Qualunque suddivisione dello stesso segnale produce gli stessi
frame; il chiamante deve segnalare eventuali perdite nella propria acquisizione.

Replay di file per verificare il calcolo, elaborato senza attese artificiali:
`python -m prin_features.spectral_spread --input brano.wav --out output/spread_replay`.
Il file usa il decoder RMS, sample rate e numero canali originali, senza acquisizione
hardware. Questa modalità non dimostra la latenza live.

## Disponibilità e verifica

Audio mono o polifonico: misura globale diretta. MIDI/MusicXML/MEI/**kern:
richiede rendering audio, dipende dai suoni utilizzati; non misura il pitch span.

Test: identità con blocchi diversi, nessun output prima del frame completo,
due toni con spread analitico includendo l'effetto Hann, opposizione di fase,
silenzio e input invalidi. Acquisizione hardware non ancora verificata nel runtime
locale: sounddevice non è installato. Nessuna validazione su registrazioni annotate.
Gli script precedenti rimangono estrattori da file: questo modulo non li rende live.
