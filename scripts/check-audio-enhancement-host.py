#!/usr/bin/env python3
"""Test the board volume mapping, DSP and actual HAL property contract without audio I/O."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

DEVICE = Path(__file__).resolve().parents[1]


def check_settings_links():
    script = DEVICE / 'tools/sheng-audio/settings.sh'
    subprocess.run(['sh', '-n', str(script)], check=True)
    for pane, suffix in (
        ('voice-control', 'Accessibility-Settings.extension?VoiceControl'),
        ('siri', 'Siri-Settings.extension'),
        ('privacy', 'settings.PrivacySecurity.extension?Privacy_Microphone'),
        ('speech-privacy', 'settings.PrivacySecurity.extension?Privacy_SpeechRecognition'),
    ):
        result = subprocess.run(['sh', str(script), '--dry-run', pane], capture_output=True, text=True, check=True)
        if result.stdout.strip() != 'x-apple.systempreferences:com.apple.' + suffix:
            raise SystemExit(f'Unexpected settings link for {pane}')
    for args in (['enable'], ['record'], ['siri', 'extra'], ['https://example.com/']):
        result = subprocess.run(['sh', str(script), '--dry-run', *args], capture_output=True)
        if result.returncode != 64:
            raise SystemExit(f'Invalid settings input accepted: {args}')


def model_hal(directory):
    """Compile production HAL callbacks against host-only kernel and CF peers."""
    source = (DEVICE / 'hal/ShengAudioPlugIn.c').read_text()

    def span(first, last):
        start = source.index(first)
        return source[start:source.index(last, start)]

    body = '\n'.join((
        span('enum {kPlugIn =', 'static atomic_uint gRefs'),
        span('static ShengAudioControl *gControl', 'static int mapType('),
        span('static uint64_t currentFrame(', "// CoreAudio's host clock frequency"),
        span('static AudioStreamBasicDescription format(', '// ---- IUnknown'),
        span('static OSStatus Initialize(', 'static OSStatus CreateDevice('),
        span('static Boolean HasProperty(', "// ---- The audio server's view"),
        span('static OSStatus StartIO(', 'static OSStatus BeginIOOperation('),
        span('static OSStatus DoIOOperation(', 'static OSStatus EndIOOperation('),
    ))
    # Selectors are opaque identities in the model. Darwin additionally
    # checks the real SDK types and selectors in audio_hal_host.c.
    names = sorted(set(re.findall(r'\bkAudio\w+', body)) -
                   {'kAudioObjectPlugInObject', 'kAudioObjectUnknown', 'kAudioObjectPropertyElementMain'})
    constants = 'enum {kAudioObjectUnknown=0, kAudioObjectPropertyElementMain=0, kAudioObjectPlugInObject=1,\n'
    (directory / 'audio-hal-production.inc').write_text(constants + ',\n'.join(names) + '};\n' + body)


check_settings_links()
results = [dict(name='settings-links', exit=0, opened=False)]
with tempfile.TemporaryDirectory(prefix='sheng-audio-host-') as tmp:
    model_hal(Path(tmp))
    fixtures = ['audio_enhancement', 'audio_hal_model']
    if sys.platform == 'darwin':
        fixtures.append('audio_hal')
    for name in fixtures:
        compiler = ['xcrun', 'clang'] if sys.platform == 'darwin' else ['clang']
        command = [*compiler, '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                   '-fsanitize=address,undefined', '-I', str(DEVICE / 'package'),
                   str(DEVICE / 'package/tests' / (name.removesuffix('_model') + '_host.c')),
                   '-o', str(Path(tmp) / name)]
        if name == 'audio_hal':
            command += ['-framework', 'CoreFoundation', '-framework', 'IOKit']
        elif name == 'audio_hal_model':
            command += ['-DSHENG_AUDIO_MODEL=1', '-I', tmp, '-pthread', '-lm']
        elif sys.platform != 'darwin':
            command += ['-lm']
        subprocess.run(command, check=True)
        result = subprocess.run([str(Path(tmp) / name)], capture_output=True, text=True)
        results.append(dict(name=name, exit=result.returncode, stdout=result.stdout, stderr=result.stderr))
        if result.returncode:
            print(json.dumps(results, indent=2))
            raise SystemExit(result.returncode)
print(json.dumps(dict(results=results, audio_device_opened=False), indent=2))
