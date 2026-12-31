#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the launcher against fake local commands. No VM, network, package install or device."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile

SCRIPT = Path(__file__).resolve().parents[1] / 'tools/sheng-linux/sheng-linux.sh'

# Each fake command records exact argv. Lima state lives entirely under a temporary HOME.
STUB = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
prog = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
env = os.environ
base = pathlib.Path(env['HOME']) / '.sheng-linux'
with open(env['LOG'], 'a') as log:
    print(json.dumps([prog, args, env.get('QEMU_SYSTEM_AARCH64')]), file=log)
if prog == 'uname':
    print(env.get('OS', 'Darwin') if args == ['-s'] else env.get('ARCH', 'arm64'))
elif prog == 'id':
    print(env.get('UID_TEST', '501'))
elif prog == 'sysctl':
    assert args == ['-n', 'kern.hv_support']
    if 'HVF' not in env: sys.exit(1)
    print(env['HVF'])
    if 'SYSCTL_FAIL' in env: sys.exit(1)
elif prog == 'codesign':
    assert args[-1] == str(pathlib.Path(sys.argv[0]).with_name('qemu-system-aarch64'))
    if args[:-1] == ['--verify']:
        if 'BAD_SIG' in env: sys.exit(1)
    else:
        assert args[:-1] == ['--display', '--entitlements', '-', '--xml']
        import plistlib
        flag = env.get('ENTITLEMENT', 'yes')
        value = {'yes': True, 'no': False, 'string': 'true'}[flag]
        sys.stdout.buffer.write(plistlib.dumps({'com.apple.security.hypervisor': value}))
elif prog == 'xmllint':
    import plistlib
    assert args[:2] == ['--nonet', '--xpath'] and args[-1] == '-'
    assert 'com.apple.security.hypervisor' in args[2] and 'self::true' in args[2]
    if 'XML_FAIL' in env: sys.exit(1)
    value = plistlib.loads(sys.stdin.buffer.read()).get('com.apple.security.hypervisor')
    print('true' if value is True else 'false')
elif prog == 'qemu-system-aarch64':
    if args == ['--version']:
        print('QEMU emulator version ' + env.get('QEMU', '11.1.0') + '\nCopyright')
    else:
        assert args == ['-M', 'none', '-accel', 'help']
        print('Accelerators:')
        if 'NO_TCG' not in env: print('tcg')
        if 'NO_HVF' not in env: print('hvf')
        if 'ACCEL_FAIL' in env: sys.exit(1)
elif prog == 'ps':
    assert args == ['-ww', '-p', '512', '-o', 'command=']
    accel = env.get('ACCEL', (base / 'active-backend').read_text())
    cpu = env.get('CPU', 'host' if accel == 'hvf' else 'max')
    print(env.get('EXE', '/opt/homebrew/bin/qemu-system-aarch64'), '-m 2048 -cpu', cpu,
          '-machine virt,accel=' + accel, env.get('EXTRA_ARGS', ''))
elif prog == 'limactl':
    assert env['LIMA_HOME'] == str(base)
    assert not any(k in env for k in ['DOCKER_HOST', 'DOCKER_CONTEXT', 'LIMA_TEMPLATES_PATH', 'DOCKER_CONFIG'])
    if args == ['--version']:
        print('limactl version ' + env.get('LIMA', '2.3.2'))
    elif args[0] == 'list':
        path = base / args[3]
        assert (path / 'lima.yaml').is_file()
        if args[2] == '{{.Status}}': print((path / 'state').read_text())
        elif args[2] == '{{.DriverPID}}': print(env.get('PID_TEST', '512'))
        else:
            assert '{{.VMType}}' in args[2] and '{{len .Config.Mounts}}' in args[2]
            assert '{{.Config.NestedVirtualization}}' in args[2] and '{{.Config.Video.Display}}' in args[2]
            assert '{{len .Config.BlockDevices}}' in args[2] and '{{.Config.SSH.ForwardX11}}' in args[2]
            assert '{{.Config.Containerd.User}}' in args[2] and '{{.Config.Containerd.System}}' in args[2]
            fields = ['qemu', 'aarch64', '2', '2147483648', '17179869184'] + ['0']*3 + ['false']*8 + ['none']*2
            if 'CHANGED' in env:
                index = int(env['CHANGED'])
                fields[index] = {'0': '1', 'none': 'default', 'false': 'true'}.get(fields[index], 'other')
            print(' '.join(fields))
    elif args[0] == 'create':
        assert not sys.stdout.isatty() and not sys.stdin.read()
        if 'FAIL_CREATE' in env: sys.exit(1)
        name = args[2].split('=')[1]
        assert args[-1] == {'linux':'template:ubuntu-24.04', 'docker':'template:docker'}[name]
        assert all(s in args for s in ('--tty=false', '--mount-none', '--vm-type=qemu', '--arch=aarch64',
            '--cpus=2', '--memory=2', '--disk=16', '--video=false', '--audio-device=none', '--containerd=none'))
        assert '.ssh.forwardAgent = false' in args[-2] and '.propagateProxyEnv = false' in args[-2]
        assert '.ssh.loadDotSSHPubKeys = false' in args[-2]
        path = base / name
        path.mkdir()
        (path / 'lima.yaml').write_text('fixture')
        (path / 'state').write_text('Stopped')
    elif args[0] in ['start','stop']:
        assert args[-1] in ('linux','docker')
        assert args[1:-1] == (['--tty=false','--timeout=60m'] if args[0]=='start' else [])
        (base / args[-1] / 'state').write_text('Running' if args[0]=='start' else 'Stopped')
        if args[0] == 'start':
            assert not sys.stdout.isatty() and not sys.stdin.read()
            if 'FAIL_START' in env: sys.exit(1)
            override = env.get('QEMU_SYSTEM_AARCH64')
            assert override in (None, 'qemu-system-aarch64 -machine virt,accel=tcg -cpu max')
            hvf = env.get('HVF') == '1' and 'SYSCTL_FAIL' not in env and override is None
            (base / 'active-backend').write_text('hvf' if hvf else 'tcg')
    elif args[0] == 'shell':
        assert args[1] in ('--workdir=/','--workdir=.') and args[2] in ('linux','docker')
        if args[3:] == ['uname','-m']: print(env.get('GUEST_ARCH','aarch64'))
        elif args[3:7] == ['docker','--context','rootless','info'] and '--format' in args:
            print(env.get('SECURITY', 'linux aarch64 ["name=rootless","name=cgroupns"]'))
        else: print('shell-ok')
    else: raise AssertionError(args)
else: raise AssertionError(prog)
'''


def run_suite(tmp):
    fake = tmp / 'bin'
    fake.mkdir()
    home = tmp / 'user'
    home.mkdir()
    root = home / '.sheng-linux'
    log = tmp / 'calls'
    for command in ['limactl', 'qemu-img', 'qemu-system-aarch64', 'uname', 'id', 'sysctl', 'ps',
                    'codesign', 'xmllint']:
        binary = fake / command
        binary.write_text(STUB)
        binary.chmod(0o700)
    cases = 0

    def invoke(*args, ok=True, **extra):
        nonlocal cases
        cases += 1
        log.write_text('')
        env = dict(PATH=str(fake) + os.pathsep + os.environ['PATH'], HOME=str(home), LOG=str(log),
                   DOCKER_CONTEXT='old', DOCKER_HOST='tcp://invalid.invalid', DOCKER_CONFIG='old-config',
                   LIMA_HOME='not-here', LIMA_TEMPLATES_PATH='not-here', QEMU_SYSTEM_AARCH64='wrong', **extra)
        result = subprocess.run(['bash', str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=20)
        if (result.returncode == 0) != ok or 'Traceback' in result.stderr:
            raise AssertionError((args, extra, result.stdout, result.stderr))
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        assert not any(p == 'codesign' and a[0] not in ('--verify', '--display') for p, a, _ in calls)
        return result.stdout, [a for p, a, _ in calls if p == 'limactl'], calls

    assert 'Usage' in invoke()[0]
    assert 'unknown' in invoke('doctor')[0]
    assert 'selected accelerator=tcg' in invoke('doctor', 'auto', HVF='0')[0]
    assert 'selected accelerator=tcg' in invoke('doctor', 'auto', HVF='1', SYSCTL_FAIL='1')[0]
    assert 'selected accelerator=tcg' in invoke('doctor', 'auto', HVF='1', ENTITLEMENT='no')[0]
    assert 'selected accelerator=hvf' in invoke('doctor', 'auto', HVF='1', NO_TCG='1')[0]
    assert 'selected accelerator=tcg' in invoke('doctor', HVF='1')[0]
    invoke('doctor', 'auto', 'extra', ok=False)
    for bad in ({}, dict(HVF='0'), dict(HVF='1', BAD_SIG='1'), dict(HVF='1', ENTITLEMENT='no'),
                dict(HVF='1', ENTITLEMENT='string'), dict(HVF='1', XML_FAIL='1'), dict(HVF='1', NO_HVF='1')):
        assert not any(a[0] != '--version' for a in invoke('start', 'docker', 'hvf', ok=False, **bad)[1])
    for backend in ('tcg', 'auto'):
        invoke('start', 'linux', backend, HVF='1', NO_HVF='1', ok=False)
    for backend in ('kvm', 'gunyah', 'krunkit', 'hvf:tcg', 'auto ', ''):
        invoke('start', 'linux', backend, ok=False)
    assert 'Absent' in invoke('status')[0]
    for bad in (dict(ARCH='x86_64'), dict(OS='Linux'), dict(UID_TEST='0'), dict(LIMA='2.3.1'),
                dict(LIMA='unparseable'), dict(QEMU='8.2.0'), dict(NO_TCG='1'), dict(ACCEL_FAIL='1')):
        invoke('start', ok=False, **bad)
    invoke('start', '../../escape', ok=False)
    invoke('start', 'linux', '--mount', ok=False)
    invoke('shell', ok=False)
    invoke('docker', 'info', ok=False)
    invoke('endpoint', ok=False)
    assert not root.exists()

    invoke('start', FAIL_CREATE='1', ok=False)
    assert not (root / 'linux').exists() and not (root / '.starting').exists()
    out, calls, all_calls = invoke('start', QEMU='8.2.1')
    assert 'ready' in out and sum(a[0] == 'create' for a in calls) == 1
    assert all(value is None for p, _, value in all_calls if p in ('limactl','qemu-system-aarch64'))
    assert not (root / '.starting').exists()
    assert invoke('shell')[1][-1] == ['shell', '--workdir=.', 'linux']
    assert not any(a[0] in ('create','start') for a in invoke('start')[1])
    assert not any(a[0] == 'stop' for a in invoke('start', ACCEL='hvf', ok=False)[1])
    assert 'accelerator=tcg' in invoke('status')[0]
    assert 'accelerator=unverified' in invoke('status', EXTRA_ARGS='-accel hvf')[0]
    for conflict in (dict(CPU='host'), dict(EXE='/tmp/fake-qemu-system-aarch64'),
                     dict(EXTRA_ARGS='-cpu host'), dict(EXTRA_ARGS='-machine virt,accel=hvf'),
                     dict(EXTRA_ARGS='-M virt'), dict(EXTRA_ARGS='--accel=hvf'), dict(ACCEL='hvf:tcg')):
        assert not any(a[0] == 'shell' for a in invoke('shell', ok=False, **conflict)[1])
    invoke('start', 'docker', ok=False)
    assert not (root / 'docker').exists()
    invoke('stop')
    assert (root / 'linux/lima.yaml').is_file()
    assert 'Stopped' in invoke('stop')[0]
    for changed in range(18):
        assert not any(a[0] == 'start' for a in invoke('start', CHANGED=str(changed), ok=False)[1])
    assert (root / 'linux/state').read_text() == 'Stopped'
    for failure in (dict(FAIL_START='1'), dict(GUEST_ARCH='x86_64'), dict(ACCEL='hvf'), dict(PID_TEST='1;false')):
        assert invoke('start', ok=False, **failure)[1][-1] == ['stop', 'linux']
    (root / '.starting').mkdir()
    invoke('start', ok=False)
    (root / '.starting').rmdir()

    assert 'ready on QEMU tcg' in invoke('start', 'linux', 'auto', HVF='1', BAD_SIG='1')[0]
    invoke('stop')
    assert invoke('start', 'linux', 'hvf', HVF='1', ACCEL='tcg', ok=False)[1][-1] == ['stop', 'linux']
    out, calls, all_calls = invoke('start', 'linux', 'auto', HVF='1')
    assert 'ready on QEMU hvf' in out and not any(a[0] == 'create' for a in calls)
    assert any(p == 'limactl' and a[0] == 'start' and value is None for p, a, value in all_calls)
    assert 'accelerator=hvf' in invoke('status')[0]
    assert 'shell-ok' in invoke('shell', CPU='max')[0]
    assert not any(a[0] in ('stop', 'start') for a in invoke('start', 'linux', 'tcg', HVF='1', ok=False)[1])
    invoke('stop')
    assert invoke('start', 'docker', SECURITY='linux aarch64 []', ok=False)[1][-1] == ['stop','docker']
    out, calls, all_calls = invoke('start', 'docker', HVF='1')
    assert 'ready' in out and not any(a[0]=='create' for a in calls)
    assert any(p == 'limactl' and a[0] == 'start' and value == 'qemu-system-aarch64 -machine virt,accel=tcg -cpu max'
               for p, a, value in all_calls)
    arguments = ['run', '--rm', 'alpine', 'printf', '%s', 'literal ; $(echo x)']
    assert invoke('docker', *arguments)[1][-1] == ['shell', '--workdir=.', 'docker', 'docker', '--context', 'rootless', *arguments]
    invoke('endpoint', ok=False)
    path = root / 'docker/sock/docker.sock'
    path.parent.mkdir()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        assert invoke('endpoint')[0].strip() == 'unix://' + str(path)
    invoke('stop', 'docker')
    assert 'ready on QEMU hvf' in invoke('start', 'docker', 'hvf', HVF='1')[0]
    assert invoke('docker', 'info')[1][-1][-3:] == ['--context', 'rootless', 'info']
    invoke('docker', 'info', SECURITY='linux aarch64 ["name=seccomp"]', ok=False)
    invoke('stop', 'docker')
    assert (root / 'docker/lima.yaml').is_file()
    assert 'Running' not in invoke('status')[0]
    print(f'PASS {cases} mocked sheng Linux lifecycle, TCG/HVF, rootless Docker, isolation and rollback cases')


if __name__ == '__main__':
    subprocess.run(['bash', '-n', SCRIPT], check=True)
    with tempfile.TemporaryDirectory(prefix='sheng-vm-', dir='/tmp') as directory:
        run_suite(Path(directory))
