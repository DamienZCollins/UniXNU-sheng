#!/usr/bin/env python3
"""Exercise the production stream methods with a deterministic DMA and APM peer."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'package'
source = (PACKAGE / 'AudioProbe.cpp').read_text()

def function(signature):
    start = source.index(signature)
    opening = source.index('{', start)
    depth, end = 1, opening + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]

signatures = ('uint32_t nextToken(', 'uint32_t captureMapHandle(', 'bool mapCaptureBuffer(',
              'void pumpStockPlayback() {', 'bool shutdownStockAmps(', 'bool prepareStockAmps(',
              'bool setupAmps(', 'bool playStockAmps(', 'bool outputStockAmps(', 'bool muteStockAmps(',
              'bool unmuteStockAmps(', 'bool pauseStockAmps(', 'bool checkStockAmps(',
              'bool submit(', 'bool graphs(', 'bool powerUpAmps(', 'void startOutput(', 'void stopOutput() {',
              'void syncOutputMute(', 'int64_t driftLimit(', 'uint64_t settlePeriods(', 'void syncCapture(',
              'bool askCapture(', 'void startInput(', 'void stopInput() {', 'void captured(',
              'void handle(const ArAnswer &a) {', 'void observeStockDspState(', 'bool openGraphs(', 'bool stockDapPolicy(',
              'bool stageStockGraph(', 'bool resetStockAmps(', 'bool recoverStockOutput() {',
              'bool closeMicGraphs(', 'bool openMicGraphs(', 'bool recoverStockInput() {')
with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp)
    body = '\n\n'.join(function(s) for s in signatures)
    mac = '#if XNU_TARGET_OS_OSX\n' + function('bool micRequested(') + '\n' + function('bool setMicTxMute(') + '\n#endif\n'
    body = body.replace('bool askCapture(', mac + 'bool askCapture(')
    body += '\n#if XNU_TARGET_OS_OSX\n' + function('bool micStream(') + '\n#endif\n'
    (out / 'audio-lifecycle-production.inc').write_text(body)
    common = ['-Wall', '-Wextra', '-Werror', '-O1', '-g', '-fsanitize=address,undefined', '-I', str(PACKAGE)]
    objects = []
    for name in ('ShengGpr', 'ShengAudioReach', 'ShengCs35l43'):
        obj = out / (name + '.o')
        subprocess.run(['cc', '-std=c11', *common, '-c', str(PACKAGE / (name + '.c')), '-o', str(obj)], check=True)
        objects.append(str(obj))
    exe = out / 'audio-lifecycle-host'
    for macos in (0, 1):
        subprocess.run(['c++', '-std=c++17', *common, f'-DXNU_TARGET_OS_OSX={macos}', '-I', str(out),
                        str(PACKAGE / 'tests/audio_lifecycle_host.cpp'), *objects, '-o', str(exe)], check=True)
        result = subprocess.run([str(exe)], capture_output=True, text=True,
                                env={**os.environ, 'ASAN_OPTIONS': 'detect_leaks=0', 'UBSAN_OPTIONS': 'halt_on_error=1'})
        print(result.stdout.strip(), 'macOS' if macos else 'legacy')
        if result.stderr:
            print(result.stderr, end='')
        if result.returncode or not result.stdout.startswith('PASS'):
            raise SystemExit(1)
