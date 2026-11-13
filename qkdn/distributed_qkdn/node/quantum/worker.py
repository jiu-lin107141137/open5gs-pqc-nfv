"""Private RX reconstruction subprocess: stdin/stdout are local IPC only.

BB84 states are represented by preparation bit (X) and basis (H after X).
This models single-qubit BB84, not a general quantum computer.
"""
import json
import random
import sys


def measure(bits, bases, measurement_bases, channel, rng):
    outcomes = []
    for index, (bit, basis, target) in enumerate(zip(bits, bases, measurement_bases)):
        if rng.random() < channel['loss_probability']:
            continue
        # X flips Z measurements; Z flips X measurements; Y flips both.
        x, z = False, False
        if rng.random() < channel['noise_probability']:
            model = channel['noise_model']
            if model == 'bit_flip':
                x = True
            elif model == 'phase_flip':
                z = True
            elif model == 'depolarizing':
                x, z = rng.choice([(True, False), (False, True), (True, True)])
        value = (bit ^ int(z if target else x)) if basis == target else rng.getrandbits(1)
        outcomes.append([index, target, value])
    return outcomes


def main():
    rng = random.SystemRandom()
    session = None
    bases = None
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if request['op'] == 'reserve' and session is None:
                session = request['session']
                bases = [rng.getrandbits(1) for _ in range(request['count'])]
                result = {'ready': True}
            elif request['op'] == 'measure' and session == request['session'] and bases is not None:
                bits, preparations = request['bits'], request['bases']
                if len(bits) != len(bases) or len(preparations) != len(bases):
                    raise ValueError('wrong qubit count')
                if any(type(b) is not int or b not in (0, 1) for b in bits + preparations):
                    raise ValueError('invalid preparation')
                result = {'outcomes': measure(bits, preparations, bases, request['channel'], rng)}
                bases = None  # Measurement is destructive; no duplicate measurement.
            else:
                raise ValueError('invalid worker transition')
            print(json.dumps({'ok': True, 'result': result}), flush=True)
        except (ValueError, KeyError, TypeError):
            print(json.dumps({'ok': False}), flush=True)


if __name__ == '__main__':
    main()
