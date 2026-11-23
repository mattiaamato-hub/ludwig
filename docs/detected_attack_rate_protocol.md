# Detected attack rate: protocollo live autorizzato

Il modulo `detected_attack_rate.py` misura la frequenza degli attacchi
rilevati nel mix audio.

Riferimento del principio online: Böck, Krebs & Schedl (2012), *Evaluating the
Online Capabilities of Onset Detection Methods*, ISMIR, pp.49–54,
[paper](https://www.cp.jku.at/research/papers/Boeck_etal_ISMIR_2012.pdf).
Schema massimo locale, media locale più offset, intervallo minimo fra picchi:
[librosa.util.peak_pick](https://librosa.org/doc/0.11.0/generated/librosa.util.peak_pick.html).
Il modulo implementa in NumPy una propria euristica di rilevamento dei picchi.

Motivazione della famiglia event density: Eerola, Lartillot & Toiviainen (2009),
[§4.1.5](https://archives.ismir.net/ismir2009/paper/000121.pdf); il loro frontend
usa inviluppo di ampiezza, diverso dal nostro log-Mel flux.

## Frontend e selezione attacchi

Riutilizzo di OnsetStrengthStream: 8 kHz, Hann 32 ms/hop 4 ms, 40 Mel HTK,
somma delle differenze positive in dB; curva media dei canali. SoXR HQ con
stato se input diverso da 8 kHz. Vedere onset_strength_protocol.md per floor,
filtri, ritardi, mancato flush e limiti. Questo frontend è PRIN adattato da Ellis.

Parametri PRIN autorizzati, da calibrare su audio annotato:

- Candidato massimo nei frame da n−8 a n+3 inclusi (32 ms prima, 12 ms dopo).
- Valore >= media dei frame da n−25 a n+3 inclusi + delta (100 ms prima, 12 ms dopo).
- delta default 10 unità della curva di flux, configurabile con --threshold.
- Distanza dal picco accettato precedente strettamente maggiore di 8 frame
  (32 ms; minimo effettivo 36 ms sulla griglia).

Si richiede valore positivo e superiore al frame precedente: si sceglie il
primo massimo di un plateau, evitando attacchi ripetuti. All'inizio si usa
solo la storia disponibile, senza padding. Queste scelte aggiuntive sono PRIN.
Nessuna normalizzazione sull'intero brano e nessuna soglia energetica arbitraria.
La curva logaritmica non misura intensità fisica: delta non è una soglia SPL.

Il picco è confermato quando arrivano tre frame successivi. Si salvano
attack_time_seconds e confirmation_time_seconds, separati da 12 ms nella
griglia di analisi. La conferma fisica include anche resampler, acquisizione,
accodamento e calcolo. Il tempo dell'attacco è il bordo destro del frame del
massimo: non è una correzione verso l'inizio fisico della nota. Nessun backtracking.
Gli ultimi candidati non confermabili alla chiusura non vengono forzati.

## Definizione del rate live

Numero di attacchi confermati con timestamp in (t−2 s,t], diviso per 2.
Prima finestra a t=2 s, poi ogni secondo; viene emessa solo quando il confine
t è raggiunto dalla griglia confermata, quindi con ritardo almeno 12 ms.
All'avvio nessun rate parziale: stato API warming_up, poi ready.
Una nota sul confine sinistro è esclusa, sul destro inclusa. Questa convenzione
causale differisce dalle finestre offline [inizio,fine) di onset_density.
Silenzio: rate zero. Memoria limitata, conservando solo flux locale e tempi
ancora necessari al prossimo intervallo. Non si produce una curva di tempo BPM.

## Input, formati e uso

Audio live mono/stereo/multicanale, anche polifonico: attacchi rilevati nel mix,
possibili fusioni, omissioni e falsi positivi. Non identifica note o parti.
MIDI/MusicXML: per questa specifica feature serve rendering audio; densità
da onset simbolici resta una misura distinta, disponibile nel modulo precedente.

```console
python -m prin_features.detected_attack_rate --out output/attack_rate_live
python -m prin_features.detected_attack_rate --device 1 --channels 2 --threshold 10 --out output/attack_rate_stereo
python -m prin_features.detected_attack_rate --input brano.wav --out output/attack_rate_replay
```

Ingresso sounddevice, default 48000 Hz; callback di sola copia e coda 128 blocchi,
calcolo nel consumatore. Errori/overflow interrompono con stato failed; Ctrl+C
chiude. Nessun audio salvato. Replay senza attese artificiali.
Dipendenze live condivise: NumPy, sounddevice, SoXR se non 8 kHz; soundfile
opzionale per replay. La consegna autonoma include onset_strength.py e rms.py
come dipendenze locali; non rinominarle.

Output: JSON progressivo del rate, detected_attack_rate_windows.csv,
detected_attacks.csv con tempi di attacco/conferma e strength,
detected_attack_rate_summary.json con conteggi e watermark confermato,
metadata.json con parametri, versioni e stato. Nessuna sovrascrittura.
Il conteggio globale include tutti i picchi confermati, anche quelli dopo
l'ultima finestra di rate emessa. Timestamp relativi, non clock hardware.
API DetectedAttackRateStream.push; last_events contiene gli eventi dell'ultimo
blocco, senza accumularli indefinitamente.

Verifica: picchi noti, plateau/refractory, conferma a 12 ms, confini del rate,
attacco audio sintetico, silenzio, indipendenza dai blocchi e CLI autonomo.
Detector da validare su musica annotata: parametri non ottimizzati empiricamente.
Acquisizione hardware e SoXR non verificati nel runtime locale, librerie assenti.
