# RMS audio: protocollo autorizzato

Fonte per la scelta della feature: Eerola, Lartillot & Toiviainen (2009),
*Prediction of Multidimensional Emotional Ratings in Music from Audio Using
Multivariate Regression Models*, Figura 3, p.624.
[Paper](https://archives.ismir.net/ismir2009/paper/000121.pdf).
Fonte dei parametri: MIRtoolbox 1.6.1, manuale p.81, mirrms(...,'Frame'):
50 ms e sovrapposizione 50%, quindi passo 25 ms. Questi sono default del toolbox,
non una replica garantita dei parametri usati nell'esperimento del 2009.

RMS = sqrt(mean(x^2)). Rettangolo di 50 ms, passo 25 ms; niente taper,
normalizzazione del volume, filtraggio, resampling o conversione in dB.
Stereo: sqrt(media delle energie dei canali), mantenendo anche le RMS individuali.
Questa combinazione dei canali è l'adattamento PRIN approvato, non attribuito
al paper. Sostituire due canali con la loro media delle ampiezze potrebbe
cancellare segnali in opposizione di fase: qui non accade.

Scelte di bordo dichiarate: finestre complete, senza padding; campioni di frame
e passo arrotondati all'intero più vicino (mezzo verso l'alto); timestamp al
bordo destro, conservando anche inizio/fine. Il residuo finale non coperto è
registrato. I riassunti sono media e deviazione standard di popolazione della
curva RMS; non la RMS dell'intero file e non la media in dB.

```console
python -m prin_features.rms brano.wav --out output/rms_brano
```

Richiede numpy. In assenza di soundfile legge WAV PCM interi 8/16/24/32 bit
con la libreria standard. Con soundfile può leggere anche i formati supportati
da libsndfile. Decodifica PCM relativa al fondo scala, nessuna rinormalizzazione
al massimo del brano. Non estrae loudness percepita o livello sonoro calibrato.

Output: `rms_frames.csv`, `rms_summary.json`, `metadata.json`, con hash sorgente,
parametri reali e riferimenti. La directory deve essere nuova per evitare
sovrascritture. `rms_frames.csv` può alimentare il preparatore D-REX selezionando
`rms`, ma calibrazione/prior del modello restano un protocollo distinto.

Questo script dedicato sostituisce, per la feature RMS approvata, le scelte RMS
del precedente `audio.py`, che rimane un prototipo e usa parametri diversi.
Le altre feature non sono modificate senza la relativa autorizzazione.

## Adattamento live autorizzato

Stessa definizione, frame 50 ms / hop 25 ms e combinazione energetica dei canali.
`RMSStream(sr, channels).push(blocco)` conserva il residuo fra blocchi e produce
solo frame completi, senza campioni futuri. API state: warming_up prima del primo
frame e ready successivamente. Il silenzio produce zero, non missing.
Prima emissione dopo 50 ms di audio; la latenza effettiva include buffering
hardware, coda e calcolo. Timestamp sul bordo destro relativo all'inizio dei
campioni processati, non al clock fisico del dispositivo. Sample rate nativo
(default 48000 Hz, configurabile); nessun resampling. Al termine nessun padding.

```console
python -m prin_features.rms --live --out output/rms_live
python -m prin_features.rms --live --device 1 --channels 2 --out output/rms_stereo
python -m prin_features.rms --live --input brano.wav --out output/rms_replay
```

Ingresso microfono/interfaccia tramite sounddevice; dipendenze in
requirements-live.txt. Il callback copia in una coda limitata a 128 blocchi;
il consumatore calcola e scrive, fuori dal callback. Overflow o errore dispositivo
interrompono il flusso e registrano failed: nessuna continuazione su audio perso.
Ctrl+C chiude i file. Non si salva la registrazione audio. Replay da file usa lo
stesso buffer ma elabora senza attese, non misura prestazioni hardware live.

Output progressivo JSON su stdout e rms_frames.csv, con RMS totale e per canale.
metadata.json registra parametri, dispositivo, latenza riportata, versioni e
stato finale. rms_summary.json viene scritto alla chiusura, con media e deviazione
standard di popolazione dei frame emessi, conteggio, durata processata e coda
non coperta. Statistiche Welford in memoria costante, senza conservare la curva.
Prima di un frame completo i riassunti sono null. Durante un arresto possono
restare blocchi non processati nella coda: durata e riassunti riguardano i campioni
processati, non l'intera durata fisica dell'acquisizione. Output non sovrascritti.

Disponibilità live: audio mono/stereo/multicanale; MIDI/MusicXML richiedono
rendering audio per questa RMS. Le velocità/dinamiche simboliche non sono RMS.
L'adattamento streaming è PRIN; il riferimento bibliografico e la fonte dei
parametri restano quelli descritti sopra.

Verifica: identità delle curve live/replay e offline per blocchi irregolari,
sample rate con arrotondamento, statistiche finali, warmup, assenza di padding,
silenzio, stereo in opposizione di fase, canale silenzioso, input invalidi,
CLI replay e rifiuto sovrascrittura. Acquisizione hardware non ancora eseguita
nel runtime locale, che non dispone di sounddevice.

Per eseguire solo RMS da un ingresso audio:
`python -m prin_features.rms --live --out output/rms_live`.
