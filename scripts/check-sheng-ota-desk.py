#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Drive the Sheng update menu entirely in memory. Never start a real dialog."""
import importlib.util
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1] / 'tools/sheng-ota'
spec = importlib.util.spec_from_file_location('desk', HERE / 'desk.py')
desk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desk)
PRIVATE = 'untrusted.example.invalid/private-directory/" & return'


class NotEnrolled(ValueError):
    pass


class Client:
    def __init__(self):
        self.events = []
        self.writes = []
        self.offer = dict(sequence=9, revision='f' * 40, apps=True, apps_size=2048,
                          kernel=True, kernel_size=32 * 1024 ** 2, text=PRIVATE)
        self.installed = dict(sequence=7, revision='a' * 40, previous=6, current=PRIVATE)
        self.kernel = None

    def check(self):
        self.events.append('check')
        return dict(self.offer)

    def status(self):
        self.events.append('status')
        return dict(apps=self.installed, kernel=self.kernel)

    def rollback_info(self):
        self.events.append('rollback_info')
        return dict(self.installed)

    def install_apps(self, sequence):
        if sequence != self.offer['sequence']:
            raise ValueError(PRIVATE)
        self.writes.append(('install', sequence))
        self.installed = dict(sequence=sequence, revision=self.offer['revision'], previous=7)
        return self.installed

    def download_kernel(self, sequence):
        self.writes.append(('download', sequence))
        self.kernel = dict(sequence=sequence, revision=self.offer['revision'], state='downloaded')
        return self.kernel

    def rollback_apps(self, sequence):
        self.writes.append(('rollback', sequence))
        self.installed = dict(sequence=6, revision='b' * 40, previous=None)
        return self.installed


class Dialog:
    def __init__(self, *actions, answer=False):
        self.actions = iter(actions)
        self.answer = answer
        self.messages = []
        self.prompts = []

    def choose(self):
        return next(self.actions, 'quit')

    def notice(self, message):
        self.messages.append(message)

    def confirm(self, message, label):
        self.prompts.append((message, label))
        return self.answer() if callable(self.answer) else self.answer


class Menu(unittest.TestCase):
    def setUp(self):
        self.client = Client()
        # A regression cannot reach a system program during a menu test.
        self.command = self.enterContext(patch.object(subprocess, 'run', side_effect=AssertionError))

    def tearDown(self):
        self.command.assert_not_called()

    def drive(self, *actions, answer=False):
        dialog = Dialog(*actions, answer=answer)
        desk.run(self.client, dialog, NotEnrolled)
        self.assertNotIn(PRIVATE, repr((dialog.messages, dialog.prompts)))
        return dialog

    def test_open_exit_and_read_only(self):
        self.drive('quit', 'apps', answer=True)
        self.assertEqual(self.client.events, [])
        result = self.drive('status', 'check')
        self.assertIn('第 7 版', result.messages[0])
        self.assertIn('第 6 版', result.messages[0])
        self.assertIn('第 9 版', result.messages[1])
        self.assertIn('2.0 KiB', result.messages[1])
        self.assertIn('32.0 MiB', result.messages[1])
        self.assertEqual(self.client.events, ['status', 'check'])
        self.assertEqual(self.client.writes, [])
        self.assertFalse(result.prompts)

    def test_decline_and_unavailable(self):
        for answer in (False, None, 1, 'confirmed'):
            dialog = self.drive('apps', 'kernel', 'rollback', answer=answer)
            self.assertEqual(len(dialog.prompts), 3)
            self.assertEqual(self.client.writes, [])
        self.client.offer.update(apps=False, kernel=False)
        self.client.installed['previous'] = None
        dialog = self.drive('check', 'apps', 'kernel', 'rollback', answer=True)
        self.assertIn('已是当前版本，或此版本已回退', dialog.messages[0])
        self.assertFalse(dialog.prompts)
        self.client.offer.update(kernel=True)
        self.assertFalse(self.drive('apps', answer=True).prompts)
        self.client.offer.update(kernel=False, apps=True)
        self.assertFalse(self.drive('kernel', answer=True).prompts)
        self.assertEqual(self.client.writes, [])

    def test_approve_individual_actions(self):
        dialog = self.drive('apps', 'kernel', answer=True)
        self.assertEqual(self.client.writes, [('install', 9), ('download', 9)])
        self.assertEqual(self.client.events, ['check', 'check'])
        self.assertIn('临时签名', dialog.prompts[0][0])
        self.assertIn('不会解密', dialog.prompts[1][0])
        self.assertIn('Sheng OTA/current', dialog.messages[0])
        self.assertIn('保持不变', dialog.messages[1])

    def test_rollback_current_selection(self):
        with patch.object(self.client, 'status', side_effect=ValueError(PRIVATE)):
            dialog = self.drive('rollback', answer=True)
        self.assertEqual(self.client.writes, [('rollback', 7)])
        self.assertIn('第 7 版回滚到第 6 版', dialog.prompts[0][0])
        self.assertIn('回滚到第 6 版', dialog.messages[0])
        self.assertEqual(self.client.events, ['rollback_info'])

    def test_version_change_and_bad_readback(self):
        def changed():
            self.client.offer['sequence'] = 10
            return True

        dialog = self.drive('apps', answer=changed)
        self.assertEqual(self.client.writes, [])
        self.assertEqual(dialog.messages, [desk.FAILED['apps']])
        with patch.object(self.client, 'install_apps', return_value=dict(sequence=10, revision='f' * 39 + '0')), \
                patch.object(self.client, 'download_kernel',
                             return_value=dict(sequence=10, revision='f' * 40, state='staged')):
            dialog = self.drive('apps', 'kernel', answer=True)
        self.assertEqual(dialog.messages, [desk.FAILED['apps'], desk.FAILED['kernel']])
        with patch.object(self.client, 'rollback_apps', return_value=dict(sequence=4, revision='b' * 40)):
            self.assertEqual(self.drive('rollback', answer=True).messages, [desk.FAILED['rollback']])

    def test_untrusted_values_never_enter_dialog(self):
        for bad in (dict(sequence=True), dict(revision=PRIVATE), dict(apps_size=-1),
                    dict(kernel='yes'), dict(kernel_size=1.0)):
            with patch.dict(self.client.offer, bad):
                dialog = self.drive('apps', 'kernel', answer=True)
                self.assertFalse(dialog.prompts)
                self.assertEqual(dialog.messages, [desk.FAILED['apps'], desk.FAILED['kernel']])
        self.assertEqual(self.client.writes, [])

    def test_errors_and_enrollment(self):
        for error, message in [(ImportError(PRIVATE), desk.DEPENDENCIES), (NotEnrolled(PRIVATE), desk.ENROLL),
                               (OSError(PRIVATE), desk.FAILED['check'])]:
            with patch.object(self.client, 'check', side_effect=error):
                self.assertEqual(self.drive('check').messages, [message])
        self.assertEqual(self.client.writes, [])

    def test_kernel_states(self):
        for state, label in desk.KERNEL_STATES.items():
            self.client.kernel = dict(sequence=6, revision='f' * 40, state=state)
            self.assertIn(label, self.drive('status').messages[0])
        self.client.kernel['state'] = PRIVATE
        self.assertEqual(self.drive('status').messages, [desk.FAILED['status']])

    def test_pending_transaction_and_confirmed_version(self):
        prior = dict(sequence=3, revision='4' * 40, private=PRIVATE)
        current = dict(sequence=6, revision='5' * 40, state='downloaded')
        with patch.object(self.client, 'status', return_value=dict(
                apps=self.client.installed, kernel=current, confirmed_kernel=prior, transaction_pending=True)):
            message = self.drive('status').messages[0]
            self.assertIn('第 3 版', message)
            self.assertIn('第 6 版', message)
            self.assertIn(desk.PENDING, message)
        self.client.offer.update(kernel=False, kernel_blocked=True, apps=False)
        result = self.drive('check', 'kernel', answer=True)
        self.assertTrue(all(desk.PENDING in message for message in result.messages))
        self.assertFalse(result.prompts)
        self.assertFalse(self.client.writes)

    def test_startup_diagnostics(self):
        dialog = Dialog()
        self.enterContext(patch.object(sys, 'platform', 'darwin'))
        self.enterContext(patch.object(sys, 'path', list(sys.path)))
        self.enterContext(patch.object(desk.os, 'getuid', return_value=501, create=True))
        self.enterContext(patch.object(desk.os, 'geteuid', return_value=501, create=True))
        self.enterContext(patch.object(desk, 'Dialog', return_value=dialog))
        self.enterContext(patch.object(Path, 'is_symlink', return_value=False))
        self.enterContext(patch.object(Path, 'is_file', return_value=True))
        for error, expected in [(NotEnrolled(PRIVATE), desk.ENROLL), (ImportError(PRIVATE), desk.DEPENDENCIES)]:
            def unavailable():
                raise error
            module = SimpleNamespace(Client=unavailable, NotEnrolledError=NotEnrolled)
            with patch.dict(sys.modules, {'updater': module}):
                self.assertEqual(desk.main(), 1)
                self.assertEqual(dialog.messages[-1], expected)


class DialogBoundary(unittest.TestCase):
    def test_static_script_and_cancel(self):
        dialog = desk.Dialog()
        labels = list(desk.CHOICES)
        replies = [SimpleNamespace(stdout=(label + '\n').encode()) for label in labels]
        replies += [SimpleNamespace(stdout=value) for value in (b'cancel\n', b'confirmed\n', b'confirm\n')]
        replies.append(subprocess.TimeoutExpired('stub', 300))
        with patch.object(subprocess, 'run', side_effect=replies) as command:
            self.assertEqual([dialog.choose() for _ in labels], list(desk.CHOICES.values()))
            self.assertEqual([dialog.confirm(PRIVATE, '确认回滚') for _ in range(4)],
                             [False, True, False, False])
        for call in command.call_args_list:
            args = call.args[0]
            self.assertEqual(args[:4], ['/usr/bin/osascript', '-l', 'AppleScript', '-e'])
            self.assertIn(args[4], (desk.MENU, desk.CONFIRM))
            self.assertNotIn(PRIVATE, args[4])
            self.assertNotIn('shell', call.kwargs)
            self.assertEqual(call.kwargs['stderr'], subprocess.DEVNULL)
        self.assertIn('default button "取消" cancel button "取消"', desk.CONFIRM)
        self.assertIn('giving up after 90', desk.CONFIRM)
        for script in (desk.MENU, desk.NOTICE, desk.CONFIRM):
            for phrase in ('do shell script', 'tell application', 'administrator privileges', 'default answer'):
                self.assertNotIn(phrase, script.lower())

    def test_launcher_is_manual_and_isolated(self):
        raw = (HERE / 'Sheng Update.command').read_bytes()
        self.assertTrue(raw.startswith(b'#!/bin/sh\n'))
        self.assertNotIn(b'\r', raw)
        self.assertIn(b'exec "$python" -I -B ./desk.py', raw)
        self.assertIn(b'.venv/bin/python3', raw)
        for denied in (b'/usr/bin/python3', b'sudo', b'launchctl', b'curl', b'reboot', b'osascript'):
            self.assertNotIn(denied, raw)


if __name__ == '__main__':
    unittest.main()
