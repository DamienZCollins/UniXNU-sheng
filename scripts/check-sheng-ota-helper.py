#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Static build/bridge checks and mocked client calls. No shell or native code runs."""
import hashlib
from pathlib import Path
import re
import shlex
import stat
import struct
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT/'tools/sheng-ota'
sys.path.insert(0, str(TOOLS))
import channel
import kernel_update as client

BUILD = (TOOLS/'build-helper.sh').read_text(encoding='utf-8')
DEPLOY = (TOOLS/'helper.md').read_text(encoding='utf-8')
CONTROL = (TOOLS/'control.c').read_text(encoding='utf-8')
DRIVER = (ROOT/'ota/kernel/ShengOtaControl.c').read_text(encoding='utf-8')
STORE = (ROOT/'ota/kernel/ShengOtaStore.inc').read_text(encoding='utf-8')
IDENTIFIER = 'org.unixnu.sheng-ota'
DESTINATION = '/Library/PrivilegedHelperTools/' + IDENTIFIER
STATUS = ('version=1 sequence=9223372036854775807 ceiling=9007199254740991 '
          'bank=1 pending=0 previous=3 attempts=2 matched=1')
REV = 'ab'*20


def request(action, mode=0, size=4096):
    system = dict(revision=REV, mode=mode, count=2**63-1)
    ticket = None
    if action == 'stage':
        # Dummy signature. The framing layer does not decide publisher trust.
        msg = channel.ticket_message(bytes(range(32)), 11, REV, 4096, hashlib.sha512(bytes(4096)).digest(), 8)
        ticket = msg[:24] + struct.pack('<Q', size) + msg[32:] + bytes(64)
    return client.message(action, system, ticket)


def valid_frame(action, header, supplied):
    """Independent, allocation-free model of the fixed-length pipe contract."""
    if len(header) != 320:
        return False
    magic, op, mode, generation, _, reserved = struct.unpack_from('<8sIIQ20s20s', header)
    if (magic != b'SHOTACT1' or {'stage':1, 'confirm':2, 'rollback':3}.get(action) != op or
            mode > 4 or not 0 < generation < 2**63 or any(reserved)):
        return False
    if action == 'stage':
        size = int.from_bytes(header[88:96], 'little')
        return (mode in (0, 3, 4) and header[64:72] == b'SHNGOTA1' and
                4096 <= size <= 192 * 1024**2 and size % 4096 == 0 and supplied == size)
    return supplied == 0 and not any(header[64:]) and (op == 3 or mode in (1, 2))


class FutureBuild(unittest.TestCase):
    def test_operator_only_and_new_output(self):
        self.assertTrue(BUILD.startswith('#!/bin/bash -p\n'))
        mkdir = BUILD.index('/bin/mkdir -m 0700 "$destination"')
        for guard in ('set -euo pipefail', 'umask 077', '$# == 2', '$1 == --build', '$2 == /*',
                      '-t 0 && -t 1 && -t 2', '$UID != 0', '$UID == "$EUID"', '== Darwin', '== arm64',
                      'sysctl.proc_translated) == 0', '! -L "$source_file"', '! -L "$0"',
                      '! -e "$destination"', '! -L "$destination"', '-O "$parent"', '8#$mode & 0022',
                      '! "$ancestor" -ef "$repository"', '! -e "$ancestor/.git"'):
            self.assertIn(guard, BUILD[:mkdir])
        self.assertNotIn('mkdir -p', BUILD)
        self.assertNotIn('/Library/PrivilegedHelperTools', BUILD)
        self.assertNotRegex(BUILD, r'(?m)^\s*(?:/\S+/)?(?:sudo|su|install|launchctl|curl|git|ssh|xattr|spctl|eval)\b')
        self.assertNotRegex(BUILD, r'(?m)^\s*(?:\./|exec |\s*apple_tool )"?\$(?:identifier|partial)"?(?:\s|$)')

    def test_selected_xcode_and_fixed_signing(self):
        for guard in ('readonly xcode=/Applications/Xcode.app', 'DEVELOPER_DIR="$developer"',
                      '/usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin', '! -L "$xcode"',
                      'anchor apple and identifier "com.apple.dt.Xcode"', '--sdk macosx --find clang',
                      '"$compiler" == "$toolchain/clang"', '"$lipo" == "$toolchain/lipo"',
                      'Developer/SDKs/"MacOSX*.sdk', 'readonly identifier=' + IDENTIFIER):
            self.assertIn(guard, BUILD)
        lines = BUILD.replace('\\\n', ' ').splitlines()
        commands = [shlex.split(line) for line in lines if line.startswith('apple_tool ')]
        builds = [row for row in commands if row[1] == '$compiler']
        self.assertEqual(len(builds), 1)
        build = builds[0]
        for flag in ('-Werror', '-Wall', '-Wextra', '-fstack-protector-strong',
                     '-D_DARWIN_C_SOURCE', '-D__STDC_WANT_LIB_EXT1__=1'):
            self.assertIn(flag, build)
        self.assertEqual([build[i+1] for i, token in enumerate(build) if token == '-arch'], ['arm64'])
        self.assertEqual(build[-3:], ['$source_file', '-o', '$partial'])
        self.assertIn('"$lipo" -archs "$partial")" == arm64', BUILD)
        signatures = [row for row in commands if row[1] == '/usr/bin/codesign']
        self.assertEqual(len(signatures), 3)
        self.assertEqual(signatures[1][2:], ['--force', '--sign', '-', '--timestamp=none',
                                             '--identifier', '$identifier', '$partial'])
        self.assertEqual(signatures[2][2:], ['--verify', '--strict', '--all-architectures',
                                             '-R=identifier "$identifier"', '$partial'])
        self.assertLess(BUILD.index('--all-architectures'), BUILD.index('/bin/ln "$partial" "$identifier"'))
        self.assertEqual(commands[-1][1:], ['/usr/bin/shasum', '-a', '256', '$identifier'])

    def test_separate_manual_deployment(self):
        self.assertEqual(client.HELPER.as_posix(), DESTINATION)
        self.assertIn('dst=' + DESTINATION, DEPLOY)
        self.assertIn('/usr/bin/install -o root -g wheel -m 0755 "$src" "$pending"', DEPLOY)
        self.assertLess(DEPLOY.index('! -e "$dst" && ! -L "$dst"'), DEPLOY.index('/usr/bin/install'))
        order = [DEPLOY.index(token) for token in ('! -e "$pending"', '/usr/bin/install',
                                                  'verify_installed_helper "$pending"', '/bin/ln "$pending" "$dst"',
                                                  '"$dst" -ef "$pending"', '/bin/rm "$pending"',
                                                  'verify_installed_helper "$dst"')]
        self.assertEqual(order, sorted(order))
        self.assertIn('root:wheel:755:1', DEPLOY)
        self.assertEqual(DEPLOY.count('/usr/bin/shasum -a 256'), 2)
        self.assertEqual(DEPLOY.count('/usr/bin/codesign --verify --strict'), 2)
        self.assertNotRegex(DEPLOY, r'(?i)\b(?:xattr|spctl|visudo|sudoers|nopasswd|chmod\s+[46]755)\b')


class Wire(unittest.TestCase):
    def test_shared_abi_and_single_syscall(self):
        for value in ('"SHOTACT1"', '320u', '192u'):
            self.assertIn(value, CONTROL)
            self.assertIn(value, DRIVER)
        self.assertIn('#define CONTROL "kern.unixnu_ota_control"', CONTROL)
        self.assertEqual(CONTROL.count('sysctlbyname('), 2)
        self.assertEqual(CONTROL.count('sysctlbyname(CONTROL,NULL,NULL,request,n)'), 1)
        self.assertIn('sysctlbyname(CONTROL,text,&n,NULL,0)', CONTROL)
        self.assertNotRegex(CONTROL, r'\b(?:open|fopen|system|popen|exec\w*|fork|setuid|socket|ioctl)\s*\(')
        self.assertIn('#define LIMIT (192u*1024u*1024u)', CONTROL)
        self.assertEqual(channel.BANK_LIMIT, 192 * 1024**2)
        self.assertEqual(channel.TICKET.size, 192)
        self.assertLessEqual(len(STATUS.encode('ascii')) + 1, 192)
        self.assertIn('n>sizeof(text)', CONTROL)
        self.assertIn('strnlen(text,n)!=n-1', CONTROL)
        self.assertIn('return error==EAGAIN ? EBUSY : error', DRIVER)

    def test_bounded_pipe_and_cleanup(self):
        deadline = int(re.search(r'#define INPUT_MS (\d+)', CONTROL)[1])
        storage = int(re.search(r'clock_interval_to_deadline\((\d+), kMillisecondScale', STORE)[1])
        self.assertEqual(deadline, 30000)
        self.assertLess(deadline + storage, 240000)
        for check in ('getuid()!=0', 'geteuid()!=0', 'struct rlimit limit={0,0}', 'setrlimit(RLIMIT_CORE,&limit)',
                      'S_ISFIFO(input.st_mode)', 'F_SETFL,flags|O_NONBLOCK', 'CLOCK_MONOTONIC',
                      'poll(&input,1,(int)(end-now))', 'POLLIN|POLLHUP', 'errno==EINTR || errno==EAGAIN',
                      'read_all(header,HEADER,end)', 'little(header+64+24,8)', 'size>LIMIT || size%4096',
                      'i=44;i<(op==1 ? 64u:HEADER)', 'read_all(request+HEADER,(size_t)size,end)',
                      'receive(&trailing,1,end)==0'):
            self.assertIn(check, CONTROL)
        order = [CONTROL.index(token) for token in ('setrlimit(', 'read_all(header', 'malloc(n)',
                                                  'receive(&trailing', 'sysctlbyname(CONTROL,NULL',
                                                  'memset_s(request,n,0,n)', 'free(request)')]
        self.assertEqual(order, sorted(order))

    def test_real_client_headers_with_boundary_lengths(self):
        for mode in range(5):
            self.assertEqual(valid_frame('stage', request('stage', mode), 4096), mode in (0, 3, 4))
            self.assertEqual(valid_frame('confirm', request('confirm', mode), 0), mode in (1, 2))
            self.assertTrue(valid_frame('rollback', request('rollback', mode), 0))
        for value in (0, 1, 4095, 4096, 4097, channel.BANK_LIMIT, channel.BANK_LIMIT+4096, 2**64-1):
            self.assertEqual(valid_frame('stage', request('stage', size=value), value),
                             value in (4096, channel.BANK_LIMIT))
        frame = request('stage')
        for index in (0, 8, 44, 63, 64, 88):
            wrong = bytearray(frame)
            wrong[index] ^= 1
            self.assertFalse(valid_frame('stage', wrong, 4096))
        for length in (0, 4095, 4097):
            self.assertFalse(valid_frame('stage', frame, length))
        self.assertFalse(valid_frame('confirm', request('confirm', 1)[:-1]+b'!', 0))
        self.assertFalse(valid_frame('rollback', request('rollback')[:-1], 0))


class Client(unittest.TestCase):
    def setUp(self):
        # Intercept both metadata and subprocess calls. Never inspect the
        # host's /Library or try to authorize a command.
        self.info = {p: dict(st_uid=0, st_gid=0, st_nlink=1,
                             st_mode=(stat.S_IFREG if p == client.HELPER else stat.S_IFDIR) | 0o755)
                     for p in (client.HELPER, client.HELPER.parent, client.HELPER.parent.parent)}
        self.enterContext(patch.object(Path, 'lstat', lambda path: SimpleNamespace(**self.info[path])))
        self.run = self.enterContext(patch.object(subprocess, 'run',
            return_value=SimpleNamespace(returncode=0, stdout=b'', stderr=b'')))
        self.enterContext(patch.object(subprocess, 'Popen', side_effect=AssertionError('unexpected external call')))

    def test_trust_checks_precede_authorization(self):
        self.assertEqual(client.trusted_helper(), str(client.HELPER))
        for path, entry in self.info.items():
            for change in ({'st_uid':501}, {'st_mode':entry['st_mode']|0o020},
                           {'st_mode':stat.S_IFLNK|0o755}, {'st_mode':stat.S_IFIFO|0o755}):
                with patch.dict(entry, change), self.assertRaises(ValueError):
                    client.privileged('status')
        for change in ({'st_nlink':2}, {'st_gid':20}, {'st_mode':stat.S_IFREG|0o600},
                       {'st_mode':stat.S_IFREG|0o700}, {'st_mode':stat.S_IFREG|0o4755}):
            with patch.dict(self.info[client.HELPER], change), self.assertRaises(ValueError):
                client.privileged('status')
        with self.assertRaises(ValueError):
            client.privileged('other')
        self.run.assert_not_called()

    def test_only_single_noninteractive_call_per_action(self):
        for action, data in (('status', b''), ('stage', request('stage') + bytes(4096)),
                             ('confirm', request('confirm', 1)), ('rollback', request('rollback'))):
            self.run.reset_mock()
            if action == 'status':
                self.run.return_value.stdout = (STATUS + '\n').encode('ascii')
                self.assertEqual(client.status()['count'], 2**63-1)
            else:
                self.run.return_value.stdout = b''
                client.privileged(action, data)
            self.run.assert_called_once_with(['/usr/bin/sudo', '-n', '--', str(client.HELPER), action],
                                             input=data, capture_output=True, env=client.ENV, timeout=240)
            self.assertEqual(set(client.ENV), {'PATH', 'LC_ALL'})

    def test_timeout_or_failure_is_never_retried(self):
        for response in (2, 3, -9):
            self.run.return_value = SimpleNamespace(returncode=response, stdout=b'PRIVATE', stderr=b'PRIVATE')
            self.run.reset_mock()
            with self.assertRaises(ValueError) as error:
                client.privileged('rollback', request('rollback'))
            self.assertNotIn('PRIVATE', str(error.exception))
            self.run.assert_called_once()
        self.run.reset_mock()
        self.run.side_effect = subprocess.TimeoutExpired('fixture', 240)
        with self.assertRaises(subprocess.TimeoutExpired):
            client.privileged('rollback', request('rollback'))
        self.run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
