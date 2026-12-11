# PRIN · Estrazione di feature audio in tempo reale

Il motore analizza l’audio di un microfono o di un’interfaccia, oppure riproduce un WAV e lo analizza seguendo il clock di uscita. Calcola RMS, centroide e spread spettrali, onset strength, attack rate, majorness e key clarity. Salva i risultati in CSV e li invia via OSC a ricevitori come TouchDesigner e Unreal Engine.

Questa variante aggiunge beat tracking causale e D-REX sugli intervalli tra attacchi. Vedi la [guida al ritmo live](README_RITMO.md) per i comandi e le uscite OSC.

## Installazione

Apri un terminale nella cartella che contiene questo README. Usa Python 3.13 e un ambiente virtuale dedicato.

**Windows · PowerShell**

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-live.txt
```

Se il launcher `py` è assente, usa `python3.13` per il primo comando. Se PowerShell blocca l’attivazione, esegui i comandi con `.\.venv\Scripts\python.exe` al posto di `python`.

**macOS / Linux**

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-live.txt
```

Su Linux può servire PortAudio di sistema, ad esempio il pacchetto `libportaudio2` su Debian/Ubuntu. In ogni nuovo terminale riattiva lo stesso ambiente. D-REX gira in Python.

## Avvio

Elenca i dispositivi audio e prendi nota dell’indice dell’ingresso o dell’uscita che vuoi usare.

```console
python run_live.py --list-devices
```

Per acquisire da microfono o interfaccia, sostituisci `1` con l’indice scelto. I valori predefiniti sono un canale e 48 kHz. Per un ingresso stereo aggiungi `--channels 2`; usa `--sample-rate` se il dispositivo richiede un’altra frequenza. Usa `Ctrl+C` per terminare o aggiungi ad esempio `--duration 15` per fermarti dopo 15 secondi di audio.

```console
python run_live.py --device 1 --out output/live_01
```

Per riprodurre e analizzare un WAV, usa un tuo file e sostituisci il percorso nell’esempio. Il runner riproduce direttamente l’audio sull’uscita predefinita, oppure sul dispositivo selezionato con `--output-device`. Il dispositivo deve supportare i canali e la frequenza del WAV.

```console
python run_wav_live.py --input "percorso/brano.wav" --out output/wav_01
```

Scegli una cartella di output che ancora non esiste a ogni esecuzione. Per limitare le feature, ad esempio, aggiungi `--features rms centroid onset_strength`. Usa `--no-drex` o `--no-osc` per disattivare le rispettive uscite. D-REX è attivo per impostazione predefinita sulle feature selezionate fra RMS, centroide e onset strength. Le opzioni complete sono in `python run_live.py --help` e `python run_wav_live.py --help`.

## OSC e file generati

Per vedere i messaggi OSC, avvia il monitor in un secondo terminale prima di eseguire il runner.

```console
python osc_monitor.py --port 9000
```

Il destinatario predefinito è `127.0.0.1:9000` via UDP. Ferma il monitor prima di mettere in ascolto TouchDesigner o Unreal sulla stessa porta. Per inviare a un altro computer usa `--osc-host` con il suo indirizzo IP, ed eventualmente `--osc-port`. Gli indirizzi usano `/prin/<feature>/<campo>` e `/prin/drex/<feature>/<campo>`. [Guida OSC](OSC_GUIDA.md).

Per impostazione predefinita, OSC invia un pacchetto ogni 100 ms. In condizioni regolari, un valore pronto per la pubblicazione può aspettare da quasi zero a quasi 100 ms il prossimo invio. Con `--publish-ms 50` questa attesa scende a circa 0–50 ms. La latenza complessiva comprende anche acquisizione, analisi e visualizzazione.

```console
python run_live.py --device 1 --publish-ms 50 --out output/live_50ms
```

La stessa opzione vale per `run_wav_live.py`. Ogni feature mantiene la sua cadenza di calcolo. Per esempio, RMS produce un valore ogni 25 ms circa, mentre majorness e key clarity aggiornano ogni 500 ms. Se una feature non ha un nuovo valore pronto, il pacchetto ripete l’ultimo disponibile.

- I CSV contengono tutte le righe pubblicate per feature, con i tempi audio e il ritardo di consegna. `detected_attacks.csv` contiene gli eventi di attacco quando è attivo `attack_rate`. I CSV `drex_*.csv` contengono i risultati D-REX.
- `metadata.json` registra configurazione, stato e statistiche. Se condividi un output, controlla i metadati perché possono includere il percorso locale del file audio.
- Con `--write-latest` e `--write-stream` puoi salvare anche `latest.json` e `stream.jsonl`. Usa `--json` per gli snapshot a terminale e `--quiet` per disattivare la stampa periodica.

I ritardi sono riferiti ai timestamp del dispositivo audio. Per misurare la latenza acustica serve una misura separata.

## F0 e documentazione

La stima F0 è disponibile come modulo autonomo per una voce monofonica o una parte isolata. Il primo comando elabora un ingresso audio. Il secondo legge un WAV con lo stesso algoritmo a blocchi.

```console
python -m prin_features.f0_live --monophonic --device 1 --out output/f0_live
python -m prin_features.f0_live --monophonic --input "voce.wav" --out output/f0_replay
```

- [Protocolli delle feature](docs/) con definizioni, parametri e riferimenti.
- [Guida a D-REX nel motore live/WAV](LIVE_DREX_GUIDA.md) e [dettagli del modello](DREX_GUIDA.md).

