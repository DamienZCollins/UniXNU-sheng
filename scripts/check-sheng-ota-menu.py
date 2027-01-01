#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Drive the terminal menu with synthetic input. No sudo, helper or kernel CLI runs."""
import ast
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1] / 'tools/sheng-ota'
spec = importlib.util.spec_from_file_location('kernel_menu', HERE / 'kernel_menu.py')
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
REV = '6e' * 20
PRIVATE = '/local/owner path/identity.txt'
AGE = '/trusted directory/age'
SUDO = ['/usr/bin/sudo', '-v']
PREFIX = [sys.executable, '-I', '-B', str(HERE / 'kernel_update.py')]


def response(code=0, data=None):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    return SimpleNamespace(returncode=code, stdout=body, stderr=PRIVATE.encode())


def report(state, sequence=42):
    return dict(state=state, sequence=sequence, revision=REV, automatic_reboot=False)


class KernelMenu(unittest.TestCase):
    def setUp(self):
        self.run = self.enterContext(patch.object(subprocess, 'run', side_effect=AssertionError('real command')))
        self.enterContext(patch.object(subprocess, 'Popen', side_effect=AssertionError('real process')))

    def drive(self, *answers, results=()):
        answers = iter(answers)
        self.run.reset_mock()
        self.run.side_effect = results
        output = []

        def answer(prompt):
            output.append(prompt)
            return next(answers, '0')

        code = ui.menu(answer, output.append)
        text = '\n'.join(output)
        self.assertNotIn(PRIVATE, text)
        self.assertNotIn(AGE, text)
        for call in self.run.call_args_list:
            self.assertNotIn('shell', call.kwargs)
            self.assertNotIn('input', call.kwargs)
            if call.args[0] == SUDO:
                self.assertNotIn('stdin', call.kwargs)
                self.assertNotIn('stdout', call.kwargs)
            else:
                self.assertEqual(call.args[0][:4], [sys.executable, *PREFIX[1:]])
                self.assertEqual(call.kwargs['stdin'], subprocess.DEVNULL)
                self.assertEqual(call.kwargs['stderr'], subprocess.DEVNULL)
        return code, text, [call.args[0] for call in self.run.call_args_list]

    def test_contract(self):
        launcher = (HERE / 'Sheng Kernel.command').read_bytes()
        self.assertTrue(launcher.startswith(b'#!/bin/sh\n'))
        self.assertNotIn(b'\r', launcher)
        self.assertIn(b'exec "$python" -I -B ./kernel_menu.py', launcher)
        for forbidden in (b'sudo', b'osascript', b'launchctl', b'curl', b'reboot', b'sh -c', b'eval'):
            self.assertNotIn(forbidden, launcher)
        cli = ast.parse(ui.CLI.read_text(encoding='utf-8'))
        options = {}
        for node in ast.walk(cli):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and
                    node.func.attr == 'add_argument' and isinstance(node.args[0], ast.Constant)):
                options[node.args[0].value] = {k.arg: k.value for k in node.keywords}
        self.assertEqual(set(options), {'action', '--sequence', '--approve', '--age', '--identity'})
        operations = next(ast.literal_eval(node.value) for node in cli.body if isinstance(node, ast.Assign)
                          and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'ACTIONS')
        choices = set()
        for item in options['action']['choices'].elts:
            if isinstance(item, ast.Starred):
                self.assertEqual(item.value.id, 'ACTIONS')
                choices.update(operations)
            else:
                choices.add(ast.literal_eval(item))
        self.assertEqual(choices, {v[0] for v in ui.MENU.values()})
        self.assertEqual(set(operations), set(ui.RESULTS))
        source = (HERE / 'kernel_menu.py').read_text(encoding='utf-8')
        for forbidden in ('read_bytes(', 'read_text(', 'getpass', 'write_text(', 'write_bytes(', 'eval(',
                          'os.system(', 'shell=True', 'sudo -S', 'osascript', 'launchctl', '/sbin/reboot'):
            self.assertNotIn(forbidden, source)

    def test_exit_and_cancel(self):
        for answers in [('0',), ('5; reboot',), ('1', ''), ('2', 'inspect'), ('3', '42', 'stage-43'),
                        ('4', '42', ' confirm-42'), ('5', '42', 'rollback-42 ')]:
            with self.subTest(answers=answers):
                code, _, commands = self.drive(*answers)
                self.assertEqual((code, commands), (0, []))

    def test_input_limits(self):
        for invalid in ['', '0', '01', '-1', '42.0', '42;cmd', '１２', str(2**53)]:
            self.assertEqual(self.drive('4', invalid, 'confirm-' + invalid)[2], [])
        for invalid in ['', '../age', 'age', '--age', '/tmp/../age', '/age\x00', '//server/age']:
            self.assertEqual(self.drive('3', '42', 'stage-42', invalid, PRIVATE)[2], [])
        self.assertEqual(self.drive('3', '42', 'stage-42', AGE, 'paste-private-data')[2], [])

    def test_keeps_virtual_environment_interpreter(self):
        interpreter = '/trusted directory/.venv/bin/python3'
        with patch.object(sys, 'executable', interpreter):
            code, _, calls = self.drive('2', 'reconcile',
                                        results=[response(), response(data=report('confirmed'))])
        self.assertEqual(code, 0)
        self.assertEqual(calls[1][0], interpreter)
        self.assertEqual(self.run.call_args.kwargs['env'], {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LC_ALL': 'C'})

    def test_inspect_and_reconcile(self):
        data = dict(boot=REV, mode=1, journal=dict(count=5, high=42, good=3, pending=0,
                                                  previous=3, attempts=1, matched=1), extra=PRIVATE)
        code, text, calls = self.drive('1', 'inspect', '2', 'reconcile',
                                      results=[response(), response(data=data), response(),
                                               response(data=report('rolled-back'))])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [SUDO, PREFIX + ['inspect'], SUDO, PREFIX + ['reconcile']])
        self.assertIn('试用区 0', text)
        self.assertIn('已记录回退选择，实际版本请另行核对', text)

    def test_approved_actions(self):
        for choice, action in [('3', 'stage'), ('4', 'confirm'), ('5', 'rollback')]:
            phrase = action + '-42'
            answers = [choice, '42', phrase]
            args = PREFIX + [action, '--sequence', '42', '--approve', phrase]
            if action == 'stage':
                answers.extend([AGE, PRIVATE])
                args.extend(['--age', AGE, '--identity', PRIVATE])
            code, text, calls = self.drive(*answers, results=[response(), response(data=report(ui.RESULTS[action]))])
            self.assertEqual((code, calls), (0, [SUDO, args]))
            self.assertIn('没有自动重启', text)
            if action == 'stage':
                self.assertIn('写入备用区会覆盖其中更早的历史候选', text)
            if action == 'rollback':
                self.assertIn('下次正常启动才会生效', text)

    def test_no_retry_and_no_untrusted_output(self):
        denied = self.drive('1', 'inspect', results=[response(1)])
        self.assertEqual((denied[0], denied[2]), (2, [SUDO]))
        for result in (response(3), response(-9), response(data=report('staged')),
                       response(data=report('confirmed', 41)), response(data=PRIVATE.encode()),
                       response(data=dict(report('confirmed'), revision=PRIVATE)),
                       OSError(PRIVATE), KeyboardInterrupt()):
            code, text, calls = self.drive('4', '42', 'confirm-42', '1', 'inspect',
                                           results=[response(), result])
            self.assertEqual(code, 3)
            self.assertIn(ui.UNCERTAIN, text)
            self.assertEqual(len(calls), 2)

    def test_root_and_noninteractive(self):
        self.enterContext(patch.object(sys, 'platform', 'darwin'))
        self.enterContext(patch.object(ui, 'menu', side_effect=AssertionError('menu must stay closed')))
        self.enterContext(patch.object(sys, 'stderr'))
        for uid in (0, 501):
            with patch.object(ui.os, 'getuid', create=True, return_value=uid), \
                    patch.object(ui.os, 'geteuid', create=True, return_value=uid), \
                    patch.object(sys.stdin, 'isatty', return_value=False):
                self.assertEqual(ui.main(), 2)
        self.run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
