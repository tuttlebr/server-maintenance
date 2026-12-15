"""Execute production apt tasks against fake CLIs; never touch host packages."""
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
ANSIBLE = shutil.which('ansible-playbook')
pytestmark = pytest.mark.skipif(not ANSIBLE, reason='ansible-playbook is required')


@pytest.fixture
def apt_host(tmp_path):
    bin_dir = tmp_path / 'bin'; bin_dir.mkdir()
    log = tmp_path / 'calls.jsonl'
    script = '''#!PYTHON
import json, os, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
with open(LOG, 'a') as f: f.write(json.dumps([name, *sys.argv[1:]]) + '\\n')
if name == 'apt-get' and '--simulate' in sys.argv:
 if os.environ.get('FLEET_TEST_REMOVAL'):
  if '--no-remove' in sys.argv:
   print('E: Packages need to be removed but remove is disabled.', file=sys.stderr)
   sys.exit(100)
  print('Remv nvidia-firmware-580-580.178.04 [580.178.04]')
 if not os.environ.get('FLEET_TEST_REMOVAL_ONLY'):
  print('Inst curl [1.0] (2.0 Ubuntu [amd64])')
  print('Inst libssl3:amd64 [3.0] (3.1 Ubuntu [amd64])')
  print('Conf curl (2.0 Ubuntu [amd64])')
elif name == 'dpkg-query' and sys.argv[-1].startswith('nvidia-firmware'):
 print('config-files', end='')
elif name == 'dpkg-query':
 print({'curl':'2.0','libssl3:amd64':'3.1'}[sys.argv[-1]],end='')
'''.replace('PYTHON', sys.executable).replace('LOG', repr(str(log)))
    for command in ('apt-get','dpkg','dpkg-query'):
        path = bin_dir / command; path.write_text(script); path.chmod(0o755)
    tasks = tmp_path / 'tasks'; tasks.mkdir()
    for name in ('package_plan.yml','save_operation_report.yml'):
        shutil.copy(ROOT/'playbooks/tasks'/name, tasks/name)
    config = tmp_path / 'ansible.cfg'; config.write_text('[defaults]\nhost_key_checking=True\n')

    def run(name, values=None):
        document = yaml.safe_load((ROOT/'playbooks'/name).read_text())
        play = document[0]
        play.update(hosts='localhost', connection='local', become=False, gather_facts=False)
        play.setdefault('environment', {})['PATH'] = str(bin_dir) + os.pathsep + os.environ['PATH']
        job_id = str(uuid.uuid4())
        play['vars'] = {'ansible_python_interpreter':sys.executable, 'ansible_facts':{'os_family':'Debian'}, '__fleet_results_dir':str(tmp_path/'reports'), '__fleet_job_id':job_id, **(values or {})}
        fixture = tmp_path/name; fixture.write_text(yaml.safe_dump(document, sort_keys=False))
        result = subprocess.run([ANSIBLE,'-i','localhost,',str(fixture)],capture_output=True,text=True,timeout=45,env={**os.environ,'ANSIBLE_CONFIG':str(config)})
        return result, tmp_path/'reports'/job_id
    return run, log


@pytest.mark.parametrize('mode', ['unknown', 'standalone', 'kubernetes'])
def test_check_and_install_pin_versions_without_python_apt_or_cluster_access(apt_host, mode):
    run, log = apt_host
    result, directory = run('package_preview.yml')
    assert result.returncode == 0, result.stdout+result.stderr
    report = json.loads((directory/'packages_localhost.json').read_text())
    assert report['package_count'] == 2
    assert len(report['fingerprint']) == 64
    assert not any('install' in json.loads(line) for line in log.read_text().splitlines())
    result, directory = run('system_update.yml', {'fleet_approved_package_plans':{'localhost':report['fingerprint']}, 'fleet_maintenance_mode':mode, 'fleet_kubernetes_membership_expected':True, 'kubernetes_kubeconfig':'/missing-kubeconfig'})
    assert result.returncode == 0, result.stdout+result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    install = next(call for call in calls if 'install' in call and '--simulate' not in call)
    assert install[-2:] == ['curl=2.0','libssl3:amd64=3.1']
    assert '--no-remove' in install and '--no-install-recommends' in install
    assert json.loads((directory/'apt_install_localhost.json').read_text())['package_count'] == 2
    assert json.loads((directory/'execution_localhost.json').read_text())['mutation_started']


def test_drift_fails_before_mutation_marker_or_install(apt_host):
    run, log = apt_host
    result, directory = run('system_update.yml', {'fleet_approved_package_plans':{'localhost':'a'*64}})
    assert result.returncode != 0
    assert 'No packages were installed' in result.stdout
    assert not (directory/'execution_localhost.json').exists()
    assert not any('install' in json.loads(line) for line in log.read_text().splitlines())


def test_removal_plan_is_visible_but_install_stops_before_mutation(apt_host, monkeypatch):
    run, log = apt_host
    result, directory = run('package_preview.yml')
    assert result.returncode == 0, result.stdout + result.stderr
    original = json.loads((directory/'packages_localhost.json').read_text())
    monkeypatch.setenv('FLEET_TEST_REMOVAL', '1')
    # Reproduce the reported apt failure with the former preview flags.
    apt = log.parent/'bin'/'apt-get'
    old = subprocess.run([str(apt), '--simulate', '--no-remove', '--no-install-recommends', 'dist-upgrade'], capture_output=True, text=True)
    assert old.returncode == 100
    assert 'Packages need to be removed' in old.stderr
    result, directory = run('package_preview.yml')
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((directory/'packages_localhost.json').read_text())
    assert report['removals'] == ['nvidia-firmware-580-580.178.04']
    assert report['removal_count'] == 1
    assert 'Remv nvidia-firmware-580-580.178.04 [580.178.04]' in report['changes']
    assert report['plan']
    assert report['fingerprint'] != original['fingerprint']
    for fingerprint in (original['fingerprint'], report['fingerprint']):
        result, directory = run('system_update.yml', {'fleet_approved_package_plans': {'localhost': fingerprint}})
        assert result.returncode != 0
        assert 'Installation blocked' in result.stdout
        assert not (directory/'execution_localhost.json').exists()
    assert not any('install' in json.loads(line) for line in log.read_text().splitlines())


def test_real_apt_failure_still_fails_preview(apt_host):
    run, log = apt_host
    apt = log.parent/'bin'/'apt-get'
    apt.write_text('#!/bin/sh\nif [ "$1" = "--simulate" ]; then exit 100; fi\n')
    result, directory = run('package_preview.yml')
    assert result.returncode != 0
    assert not (directory/'packages_localhost.json').exists()


@pytest.mark.parametrize('removal_only', [False, True])
def test_explicit_removal_approval_applies_exact_transaction(apt_host, monkeypatch, removal_only):
    run, log = apt_host
    monkeypatch.setenv('FLEET_TEST_REMOVAL', '1')
    if removal_only:
        monkeypatch.setenv('FLEET_TEST_REMOVAL_ONLY', '1')
    result, directory = run('package_preview.yml')
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((directory/'packages_localhost.json').read_text())
    result, directory = run('system_update.yml', {
        'fleet_approved_package_plans': {'localhost': report['fingerprint']},
        'fleet_allow_package_removals': True,
    })
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    install = next(call for call in calls if 'install' in call and '--simulate' not in call)
    expected = ([] if removal_only else ['curl=2.0', 'libssl3:amd64=3.1']) + ['nvidia-firmware-580-580.178.04-']
    assert install[-len(expected):] == expected
    assert '--no-remove' not in install
    simulation = next(call for call in calls if 'install' in call and '--simulate' in call)
    assert simulation[-len(expected):] == expected
    outcome = json.loads((directory/'apt_install_localhost.json').read_text())
    assert outcome['removals'] == report['removals']
    assert outcome['removal_count'] == 1


def test_exact_transaction_drift_fails_before_mutation(apt_host):
    run, log = apt_host
    result, directory = run('package_preview.yml')
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((directory/'packages_localhost.json').read_text())
    apt = log.parent/'bin'/'apt-get'
    apt.write_text(apt.read_text().replace("if name == 'apt-get' and '--simulate' in sys.argv:",
        "if name == 'apt-get' and '--simulate' in sys.argv:\n if 'install' in sys.argv: print('Remv unexpected [1.0]')"))
    result, directory = run('system_update.yml', {'fleet_approved_package_plans': {'localhost': report['fingerprint']}})
    assert result.returncode != 0
    assert 'exact transaction differs' in result.stdout
    assert not (directory/'execution_localhost.json').exists()
    assert not any('install' in (call := json.loads(line)) and '--simulate' not in call for line in log.read_text().splitlines())
