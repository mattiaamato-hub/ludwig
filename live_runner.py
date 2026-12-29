"""One execution pipeline for input ADC capture and WAV DAC playback."""
import argparse
import json
import math
from pathlib import Path
import queue
import sys
import time

from live_publisher import Publisher
from osc_live import OscSender


def main(*, capture=False):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='WAV to play; omit for input capture')
    p.add_argument('--out')
    p.add_argument('--device', help='Capture device name or index')
    p.add_argument('--output-device', help='Playback device name or index')
    p.add_argument('--list-devices', action='store_true')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--block-size', type=int, default=1024)
    p.add_argument('--publish-ms', type=float, default=100)
    p.add_argument('--flush-ms', type=float, default=250)
    p.add_argument('--osc-host', default='127.0.0.1')
    p.add_argument('--osc-port', type=int, default=9000)
    p.add_argument('--no-osc', action='store_true')
    p.add_argument('--no-drex', action='store_true')
    p.add_argument('--drex-ms', type=float, default=100)
    p.add_argument('--drex-features', nargs='+', choices=['rms', 'centroid', 'onset_strength', 'attack_intervals'])
    p.add_argument('--no-rhythm', action='store_true', help='Disable beat and inter-onset interval extraction')
    p.add_argument('--drex-warmup', type=int, default=20)
    p.add_argument('--drex-memory', type=int, default=200)
    p.add_argument('--drex-hazard', type=float, default=.01)
    p.add_argument('--drex-noise', type=float, default=.1)
    p.add_argument('--drex-predscale', type=float, default=.001)
    p.add_argument('--write-latest', action='store_true')
    p.add_argument('--write-stream', action='store_true')
    p.add_argument('--json', action='store_true')
    p.add_argument('--quiet', action='store_true')
    p.add_argument('--features', nargs='+')
    p.add_argument('--package-dir', default=str(Path(__file__).resolve().parent))
    p.add_argument('--start', type=float, default=0)
    p.add_argument('--duration', type=float, help='Optional capture/playback duration in seconds')
    args = p.parse_args()
    playback = args.input is not None
    if args.list_devices:
        import sounddevice as sd
        print(sd.query_devices())
        return
    if not capture and not playback: p.error('--input is required for WAV playback')
    if not args.out: p.error('--out is required')
    for name in ('publish_ms', 'flush_ms', 'drex_ms'):
        if not math.isfinite(getattr(args, name)) or getattr(args, name) <= 0:
            p.error(name.replace('_', '-')+' must be finite and positive')
    if args.block_size <= 0 or args.sample_rate <= 0 or args.channels < 1:
        p.error('block-size, sample-rate and channels must be positive')
    if not 1 <= args.osc_port <= 65535: p.error('osc-port must be between 1 and 65535')
    if not math.isfinite(args.start) or args.start < 0:
        p.error('start must be finite and nonnegative')
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        p.error('duration must be finite and positive')
    if playback and args.device: p.error('--device applies only to input capture')
    if not playback and (args.output_device or args.start):
        p.error('--output-device and --start apply only to WAV playback')
    if not args.no_drex and (args.drex_warmup < 3 or args.drex_memory < 2
            or not math.isfinite(args.drex_hazard) or not 0 < args.drex_hazard < 1
            or not math.isfinite(args.drex_noise) or args.drex_noise < 0
            or not math.isfinite(args.drex_predscale) or args.drex_predscale <= 0):
        p.error('Invalid D-REX parameters')
    folder = Path(args.out)
    if folder.exists(): p.error('Choose a new output directory')
    sys.path.insert(0, args.package_dir)
    import numpy as np
    try:
        import sounddevice as sd
    except ImportError:
        p.error('Install sounddevice in this Python environment')
    from prin_features.rms import read_audio
    from prin_features.live_session import output_schemas
    from live_workers import AsyncFeatureSession, GROUPS
    from drex_core import SCHEMA
    from rhythm_live import BEAT_FIELDS, INTERVAL_FIELDS, LiveRhythm
    supported = [name for group in GROUPS.values() for name in group]
    selected = supported if args.features is None else list(args.features)
    if not selected or len(set(selected)) != len(selected) or any(name not in supported for name in selected):
        p.error('Select distinct supported features: '+', '.join(supported))
    available = [f for f in ('rms', 'centroid', 'onset_strength') if f in selected]
    rhythm = not args.no_rhythm and {'onset_strength', 'attack_rate'}.issubset(selected)
    if rhythm:
        available.append('attack_intervals')
    model_features = available if args.drex_features is None else args.drex_features
    if len(set(model_features)) != len(model_features) or any(f not in available for f in model_features):
        p.error('D-REX inputs must be distinct selected audio features')

    samples = None
    if playback:
        samples, sr, decoder = read_audio(args.input)
        start = int(args.start*sr)
        stop = None if args.duration is None else start+int(args.duration*sr)
        samples = np.ascontiguousarray(samples[start:stop], dtype=np.float32)
        if not len(samples) or not np.all(np.isfinite(samples)):
            p.error('WAV segment must contain finite nonempty audio')
        channels, limit = samples.shape[1], len(samples)
        source = {'path': str(Path(args.input).resolve()), 'source_start_seconds': args.start, **decoder}
        device = args.output_device
    else:
        sr, channels = args.sample_rate, args.channels
        limit = None if args.duration is None else int(args.duration*sr)
        if limit is not None and limit < 1: p.error('duration must contain at least one sample')
        source = {'mode': 'device input'}
        device = args.device
    duration = None if limit is None else limit/sr
    if device and device.isdecimal(): device = int(device)
    direction = 'output' if playback else 'input'
    check = sd.check_output_settings if playback else sd.check_input_settings
    check(device=device, samplerate=sr, channels=channels, dtype='float32')

    session = AsyncFeatureSession(sr, channels, selected, rhythm=rhythm)
    names = list(session.streams)
    if 'attack_rate' in names: names.append('detected_attacks')
    schemas = output_schemas(channels)
    if rhythm:
        names.extend(['beat', 'attack_intervals'])
        schemas.update(beat=BEAT_FIELDS, attack_intervals=SCHEMA[:6] + ['state'] + SCHEMA[11:13] + INTERVAL_FIELDS)
    bridge = relay = publisher = osc = None
    model_rows = queue.Queue(maxsize=1024)
    blocks = queue.Queue(maxsize=128)
    failures = []
    clock = {'anchor': None, 'position': 0, 'last_device_end': None}
    audio_now = 0.0
    max_dispatch = max_analysis_lag = max_publication = total_publication = 0.0
    max_lag_by_group = dict.fromkeys(session.sessions, 0.0)
    metadata = {'status': 'running', 'source': source, 'duration_seconds': duration,
                'sample_rate': sr, 'channels': channels, 'block_size': args.block_size,
                'publish_ms': args.publish_ms, 'csv_flush_ms': args.flush_ms,
                'write_latest': args.write_latest, 'write_stream': args.write_stream,
                'tonal_frame_cache': True, 'features': session.metadata(), 'max_queue_blocks': 0,
                'mode': 'WAV playback' if playback else 'live input capture',
                'clock_reference': 'outputBufferDacTime' if playback else 'inputBufferAdcTime',
                'execution': 'shared runner; independent feature-group workers; no output barrier',
                'clock_limit': 'Device timestamps; acoustic latency not measured',
                'tail_policy': 'Complete frames only; no terminal resampler flush'}
    metadata['rhythm'] = {'enabled': rhythm, 'causal': True,
                          'tempo_range_bpm': [LiveRhythm.bpm_min, LiveRhythm.bpm_max],
                          'history_seconds': LiveRhythm.window_seconds,
                          'tempo_update_seconds': LiveRhythm.update_seconds,
                          'periodicity_min': LiveRhythm.periodicity_min,
                          'interval_units': 'beat phase difference between consecutive detected attacks',
                          'drex_step': 'one per attack interval; hazard per observation'}
    meta_path = folder/'metadata.json'

    def callback(data, frames, timing, status):
        # Stesso percorso: cambia soltanto la sorgente audio e il timestamp ADC/DAC.
        if playback: data.fill(0)
        if failures: return
        if status:
            failures.append(str(status)); return
        position = clock['position']
        count = frames if limit is None else min(frames, limit-position)
        if count <= 0: return
        device_start = float(timing.outputBufferDacTime if playback else timing.inputBufferAdcTime)
        if not math.isfinite(device_start):
            failures.append('Nonfinite device timestamp'); return
        previous = clock['last_device_end']
        if previous is not None and abs(device_start-previous) > max(.002, 2/sr):
            failures.append('Device clock discontinuity; alignment lost'); return
        if clock['anchor'] is None: clock['anchor'] = device_start
        if playback:
            data[:count] = samples[position:position+count]
            block = samples[position:position+count]
        else:
            block = data[:count].copy()  # PortAudio riusa il buffer dopo la callback.
        try:
            blocks.put_nowait(block)
        except queue.Full:
            failures.append('Analysis queue overflow; alignment lost'); return
        clock['position'] += count
        clock['last_device_end'] = device_start+frames/sr

    def collect(messages, *, drain_all=False):
        # Audio rows enter the publisher first. The relay never computes here.
        publisher.add(messages)
        if relay: relay.submit(messages)
        for _ in range(1024 if drain_all else 64):
            try: message = model_rows.get_nowait()
            except queue.Empty: break
            publisher.add([message])

    def publish(now, *, force=False):
        nonlocal max_publication, total_publication
        started = time.perf_counter()
        publisher.publish(now, metadata['status'], force=force)
        elapsed = time.perf_counter()-started
        total_publication += elapsed
        max_publication = max(max_publication, elapsed)

    try:
        folder.mkdir(parents=True)
        if args.no_drex or not model_features:
            metadata['drex_status'] = 'disabled' if args.no_drex else 'no_selected_inputs'
        else:
            # Model startup precedes opening the device. Failure leaves audio usable.
            try:
                from drex_live import DrexBridge
                bridge = DrexBridge(model_features, interval=args.drex_ms/1000,
                    warmup=args.drex_warmup, memory=args.drex_memory, hazard=args.drex_hazard,
                    noise=args.drex_noise, predscale=args.drex_predscale)
                schemas.update(bridge.schemas)
                names.extend(bridge.schemas)
                metadata['drex_status'] = 'running'
            except Exception as exc:
                metadata.update(drex_status='failed; immediate features continued', drex_startup_error=str(exc))
                print(f'D-REX startup failed; audio features continue: {exc}', file=sys.stderr, flush=True)
        if not args.no_osc:
            osc = OscSender(args.osc_host, args.osc_port, args.publish_ms/1000,
                            {name: schemas[name] for name in names})
        publisher = Publisher(folder, schemas, names, args.publish_ms/1000, duration,
            args.json, args.quiet, osc.update if osc else None,
            args.write_latest, args.write_stream, args.flush_ms/1000)
        if bridge:
            from live_drex_async import AsyncDrexPipeline
            relay = AsyncDrexPipeline(bridge, model_rows.put_nowait)
        meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
        publish(0, force=True)
        stream_type = sd.OutputStream if playback else sd.InputStream
        with stream_type(samplerate=sr, channels=channels, dtype='float32', blocksize=args.block_size,
                         device=device, callback=callback) as stream:
            metadata[direction+'_device'] = sd.query_devices(device, direction)
            metadata[direction+'_latency_seconds'] = stream.latency

            def audio_clock():
                if clock['anchor'] is None: return None
                try:
                    # Never publish ahead of samples actually received/scheduled.
                    return max(0.0, min(clock['position']/sr, float(stream.time)-clock['anchor']))
                except sd.PortAudioError:
                    return audio_now

            if osc: osc.start(audio_clock)
            print(('Playback' if playback else 'Live input')+' started; shared workers and OSC. Ctrl+C stops.',
                  file=sys.stderr, flush=True)
            while True:
                if osc: osc.raise_if_failed()
                if failures: raise RuntimeError(failures[0])
                if not stream.active: raise RuntimeError(direction.title()+' stream stopped unexpectedly')
                metadata['max_queue_blocks'] = max(metadata['max_queue_blocks'], blocks.qsize())
                try: block = blocks.get(timeout=min(.005, args.publish_ms/1000))
                except queue.Empty: pass
                else:
                    started = time.perf_counter()
                    collect(session.push(block))
                    max_dispatch = max(max_dispatch, time.perf_counter()-started)
                # Poll all completed groups even between audio callbacks.
                collect(session.poll())
                now = audio_clock()
                if now is not None:
                    audio_now = max(audio_now, now)
                    publish(audio_now)
                    max_analysis_lag = max(max_analysis_lag, audio_now-session.total_samples/sr)
                    for group, processed in session.processed.items():
                        max_lag_by_group[group] = max(max_lag_by_group[group], max(0, audio_now-processed/sr)*1000)
                if limit is not None and session.total_samples == limit and audio_now >= duration-1e-9:
                    metadata['status'] = 'complete'
                    break
    except KeyboardInterrupt:
        metadata['status'] = 'stopped_by_user'
    except BaseException as exc:
        metadata.update(status='failed', error=str(exc))
        raise
    finally:
        # The device is closed before waiting a bounded time for workers/model.
        try:
            if publisher: collect(session.close())
            else: session.close()
            if relay:
                relay.close(audio_now)
                metadata['drex'] = relay.metadata()
                metadata['drex_status'] = 'failed; immediate features continued' if relay.error or bridge.error else 'complete'
            elif bridge:
                bridge.close(audio_now)
                metadata['drex'] = bridge.metadata()
            if publisher:
                collect([], drain_all=True)
                publish(audio_now, force=True)
        finally:
            if osc:
                osc.close(audio_now, metadata['status'])
                metadata['osc'] = osc.summary()
                if osc.error:
                    metadata.update(status='failed', error=f'OSC transmission failed: {osc.error}')
            if publisher:
                publisher.close()
                metadata.update(output_counts=publisher.counts,
                    max_delivery_lag_ms=publisher.max_delivery_lag_ms,
                    max_publish_gap_ms=publisher.max_publish_gap_ms,
                    latest_json_write_failures=publisher.snapshot_write_failures,
                    latest_json_consecutive_failures=publisher.snapshot_consecutive_failures,
                    latest_json_up_to_date=publisher.snapshot_up_to_date,
                    latest_json_last_error=publisher.snapshot_last_error,
                    unpublished_rows=len(publisher.pending))
            metadata.update(processed_samples=session.total_samples, captured_or_scheduled_samples=clock['position'],
                duration_seconds=clock['position']/sr, last_audio_seconds=audio_now,
                queued_capture_blocks_at_stop=blocks.qsize(), workers=session.worker_metadata(),
                timing_by_feature=session.timings, features=session.metadata(),
                max_analysis_block_ms=max(session.max_compute_ms.values()),
                max_analysis_lag_ms=max_analysis_lag*1000, max_analysis_lag_ms_by_group=max_lag_by_group,
                max_dispatch_ms=max_dispatch*1000, max_publication_ms=max_publication*1000,
                total_publication_seconds=total_publication)
            if folder.exists(): meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    if osc: osc.raise_if_failed()
    print(f'Finished: {metadata["status"]}; output: {folder.resolve()}', file=sys.stderr)
