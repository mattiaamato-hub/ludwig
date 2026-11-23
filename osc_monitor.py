"""Receive PRIN OSC on localhost; no TouchDesigner/Unreal installation needed."""
import argparse
import json
import socket
import struct
import time


def read_string(data, offset):
    end = data.index(b'\0', offset)
    value = data[offset:end].decode('ascii')
    return value, (end+4) & ~3


def decode_packet(data):
    if data.startswith(b'#bundle\0'):
        if len(data) < 16:
            raise ValueError('Truncated OSC bundle')
        offset, messages = 16, []
        while offset < len(data):
            size, = struct.unpack_from('>i', data, offset)
            offset += 4
            if size <= 0 or size % 4 or offset+size > len(data):
                raise ValueError('Invalid OSC element size')
            messages.extend(decode_packet(data[offset:offset+size]))
            offset += size
        return messages
    address, offset = read_string(data, 0)
    tags, offset = read_string(data, offset)
    if not address.startswith('/') or not tags.startswith(','):
        raise ValueError('Invalid OSC message')
    values = []
    for tag in tags[1:]:
        if tag in ('i', 'f'):
            value, = struct.unpack_from('>' + tag, data, offset)
            offset += 4
        elif tag == 's':
            value, offset = read_string(data, offset)
        else:
            raise ValueError('Unsupported OSC tag: ' + tag)
        values.append(value)
    if offset != len(data):
        raise ValueError('Unexpected OSC trailing data')
    return [(address, values)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=9000)
    args = parser.parse_args()
    received, missing, previous_seq, previous_wall = 0, 0, None, None
    gaps = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        receiver.bind((args.host, args.port))
        print(f'Listening for OSC at {args.host}:{args.port}. Ctrl+C stops.', flush=True)
        try:
            while True:
                data, _ = receiver.recvfrom(65535)
                now = time.perf_counter()
                messages = decode_packet(data)
                values = {address: payload[0] for address, payload in messages if len(payload) == 1}
                seq = values['/prin/seq']
                if previous_seq is not None and seq > previous_seq:
                    missing += max(0, seq-previous_seq-1)
                    gaps.append((now-previous_wall)*1000)
                gap = (now-previous_wall)*1000 if previous_wall is not None else 0
                previous_seq, previous_wall = seq, now
                received += 1
                model = ''
                if '/prin/drex/rms/state' in values:
                    state = values['/prin/drex/rms/state']
                    model = (f" | drex_rms={values['/prin/drex/rms/surprisal_bits']:.3f}"
                             if values.get('/prin/drex/rms/valid') else f' | drex_rms={state}')
                print(f"seq={seq:5} | audio={values['/prin/time']:7.2f}s | gap={gap:6.1f}ms | "
                      f"rms={values.get('/prin/rms/rms', 0):.3f} | "
                      f"rms_valid={values.get('/prin/rms/valid', 0)} | "
                      f"age={values.get('/prin/rms/age_ms', -1):.1f}ms | "
                      f"{values['/prin/status']}" + model, flush=True)
        except KeyboardInterrupt:
            print(json.dumps({'received': received, 'missing_sequences': missing,
                              'max_gap_ms': max(gaps) if gaps else None}))


if __name__ == '__main__':
    main()
