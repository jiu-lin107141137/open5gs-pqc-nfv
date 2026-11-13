import json

import pytest

from distributed_qkdn.clients.chat.resources import Resources, memory_bytes


def sampler(tmp_path):
    compose = tmp_path/'compose.json'
    compose.write_text(json.dumps({'name': 'qkdn-docker'}))
    return Resources(compose)


def test_memory_units():
    assert memory_bytes('1.5 MiB ') == 1572864
    assert memory_bytes('2 MB') == 2000000
    assert memory_bytes('0B') == 0
    with pytest.raises(ValueError): memory_bytes('unknown')


def test_read_only_sampling_and_observed_summary(tmp_path):
    resources = sampler(tmp_path)
    memory = iter(['10MiB', '12MiB', '11MiB'])
    calls = []
    def command(*args):
        calls.append(args)
        if args[0] == 'ps':
            assert args[-1] == 'label=com.docker.compose.project=qkdn-docker'
            return 'aaaaaaaaaaaa\n'
        assert args[0] == 'stats' and args[-1] == 'aaaaaaaaaaaa'
        return json.dumps({'ID': 'aaaaaaaaaaaa', 'Name': 'qkdn-docker-manager-1',
            'CPUPerc': '250.5%', 'PIDs': '6', 'MemUsage': next(memory)+' / 8GiB',
            'ignored_field': 'not included in report'})
    resources.command = command
    resources.sample(); resources.sample()
    report = resources.finish()
    node = report['containers']['aaaaaaaaaaaa']
    assert node['sample_count'] == 3
    assert node['memory_change_bytes'] == 1024**2
    assert node['observed_peak_memory_bytes'] == 12*1024**2
    assert node['observed_peak_cpu_percent'] == 250.5
    assert node['observed_peak_pids'] == 6
    assert report['sampling_failures'] == 0
    assert 'ignored_field' not in json.dumps(report)
    assert len(calls) == 6


def test_unrelated_container_statistics_are_rejected(tmp_path):
    resources = sampler(tmp_path)
    resources.command = lambda *args: ('aaaaaaaaaaaa' if args[0] == 'ps' else
        json.dumps({'ID': 'bbbbbbbbbbbb', 'Name': 'unrelated'}))
    resources.sample()
    assert resources.samples == [] and resources.failures == 1


def test_sampling_bounds_and_failures(tmp_path):
    resources = sampler(tmp_path)
    resources.command = lambda *args: ''
    resources.sample()
    assert resources.failures == 1
    with pytest.raises(ValueError): Resources(tmp_path/'compose.json', interval=1)
