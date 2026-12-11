# Variante live con beat tracking e D-REX sugli intervalli

Installa `requirements-live.txt` nello stesso tipo di ambiente usato per il live PRIN. Dalla cartella `prin-live-rhythm` puoi usare gli stessi comandi, per acquisizione o replay in tempo reale:

```powershell
python run_live.py --list-devices
python run_live.py --device 1 --out output/capture_rhythm_01
python run_wav_live.py --input "percorso/Bhāva 3.wav" --out output/bhava_rhythm_01
```

Con la selezione predefinita delle feature, il ritmo è attivo. Se usi `--features`, includi `onset_strength attack_rate` per abilitarlo. `--no-rhythm` lo disabilita. `--no-drex` mantiene beat e intervalli, disattivando i modelli. Per usare solo il modello ritmico passa `--drex-features attack_intervals`.

| File | Contenuto |
|---|---|
| `beat.csv` | Beat stimati, tempo locale, punteggio di periodicità e segnalazioni di perdita della pulsazione. Usa le righe `state=valid` per i beat. |
| `attack_intervals.csv` | Intervalli fra attacchi consecutivi, con durata in secondi e distanza in beat in `raw_value` quando la pulsazione è disponibile. |
| `drex_attack_intervals.csv` | Quantili predittivi in beat, sorpresa in bit e stato del modello per intervallo. Gli intervalli che attraversano una perdita della pulsazione fanno ripartire la calibrazione. |

Il tracker aggiorna la stima del periodo ogni 500 ms usando fino a 8 secondi di onset già ricevuti. Richiede almeno 4 secondi di storia al primo aggancio. I beat sono eventi stimati sulla linea temporale delle feature e vengono emessi dopo la conferma, con il ritardo ordinario di analisi e pubblicazione. La griglia può agganciarsi a un livello metrico doppio o dimezzato. Nell'interpretazione confronta i beat con la pulsazione percepita.

Il modello usa gli stessi parametri D-REX del live. Qui il warmup conta intervalli validi e l'hazard è per intervallo, mentre per i flussi originali resta per finestra temporale.

OSC pubblica le snapshot su `/prin/beat/*`, `/prin/attack_intervals/*` e `/prin/drex/attack_intervals/*`. Gli eventi `/prin/event/beat` contengono indice, timestamp stimato, timestamp di conferma, BPM e segmento. Per eseguire le due versioni in parallelo scegli porte OSC e cartelle di output distinte.
